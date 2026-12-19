"""The owner's holdings, entered by the owner: accounts, lots, sales, and cash balances.

Nothing here comes from a model or a bank. An account has a name and a kind, never a number:
no column can hold one, and a name with four digits in a row is refused, here and by the schema.
Every change is one owner run with a `memory_change` entry in `raw_log`, which holds ids and
tickers only, never an amount.
"""

import math
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso

MONEY_SKILL = "money"
MAX_SHARES = 1e9
MAX_PRICE = 1e7
MAX_CASH = 1e10
MAX_APY_PERCENT = 25.0
MAX_CONTRIBUTION = 100_000.0
EPSILON = 1e-9
_TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,9}")
_ACCOUNT_NUMBER = re.compile(r"\d{4}")
_ACCOUNT_NAME = re.compile(r"[A-Za-z0-9 .,'&()/+-]{1,40}")


class AccountKind(StrEnum):
    BROKERAGE = "brokerage"
    ROTH_IRA = "roth_ira"
    CASH = "cash"


KIND_NAMES = {
    AccountKind.BROKERAGE: "Brokerage",
    AccountKind.ROTH_IRA: "Roth IRA",
    AccountKind.CASH: "Cash",
}


class HoldingsError(ValueError):
    """An entry was refused. The message says why, in words for the owner."""


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    kind: AccountKind

    @property
    def scope(self) -> str:
        return f"account:{self.id}"


@dataclass(frozen=True)
class Lot:
    id: int
    account_id: int
    ticker: str
    shares: float  # as bought
    cost_per_share: float
    bought_on: date
    sold: tuple[tuple[date, float], ...]  # (day, shares) of each sale from this lot

    def held_on(self, day: date) -> float:
        if day < self.bought_on:
            return 0.0
        left = self.shares - sum(n for sold_on, n in self.sold if sold_on <= day)
        return max(left, 0.0)

    @property
    def open_shares(self) -> float:
        left = self.shares - sum(n for _, n in self.sold)
        return left if left > EPSILON else 0.0


@dataclass(frozen=True)
class Apy:
    account_id: int
    apy: float  # a fraction: 0.035 is 3.5% a year
    as_of: date


@dataclass(frozen=True)
class Contribution:
    account_id: int
    amount: float
    made_on: date
    tax_year: int


@dataclass(frozen=True)
class Cash:
    account_id: int
    amount: float
    as_of: date


# --- checks ----------------------------------------------------------------------------------


def check_account_name(name: str) -> str:
    text = " ".join(name.split())
    if _ACCOUNT_NUMBER.search(text):
        raise HoldingsError(
            "an account name may not hold four digits in a row: Hugo never stores an "
            "account number, so name the account in words, such as 'Brokerage'"
        )
    if _ACCOUNT_NAME.fullmatch(text) is None:
        raise HoldingsError(
            "an account name is 1 to 40 letters, digits, spaces, and simple punctuation"
        )
    return text


def check_ticker(ticker: str) -> str:
    text = ticker.strip().upper()
    if _TICKER.fullmatch(text) is None:
        raise HoldingsError(f"{ticker!r} is not a ticker, such as VTI or BRK-B")
    return text


def check_amount(text: str | float, what: str, *, limit: float, zero_ok: bool = False) -> float:
    try:
        value = float(str(text).replace(",", "").removeprefix("$"))
    except ValueError:
        raise HoldingsError(f"{what} must be a number") from None
    if not math.isfinite(value) or value < 0 or (value == 0 and not zero_ok) or value > limit:
        low = "0 or more" if zero_ok else "more than 0"
        raise HoldingsError(f"{what} must be {low} and at most {limit:,.0f}")
    return value


def check_day(text: str | date, what: str, *, today: date) -> date:
    if isinstance(text, date):
        day = text
    else:
        try:
            day = date.fromisoformat(text.strip())
        except ValueError:
            raise HoldingsError(f"{what} must be a date as YYYY-MM-DD") from None
    if day > today:
        raise HoldingsError(f"{what} cannot be in the future")
    if day.year < 1970:
        raise HoldingsError(f"{what} must be in 1970 or later")
    return day


# --- reading ---------------------------------------------------------------------------------


def accounts(brain: Brain) -> list[Account]:
    return [
        Account(row["id"], row["name"], AccountKind(row["kind"]))
        for row in brain.conn.execute("SELECT id, name, kind FROM money_accounts ORDER BY id")
    ]


def account_named(brain: Brain, name: str) -> Account:
    wanted = " ".join(name.split()).casefold()
    for account in accounts(brain):
        if account.name.casefold() == wanted or str(account.id) == wanted:
            return account
    known = ", ".join(a.name for a in accounts(brain)) or "none yet"
    raise HoldingsError(f"no account named {name!r} (accounts: {known})")


def lots(brain: Brain) -> list[Lot]:
    sales: dict[int, list[tuple[date, float]]] = {}
    for row in brain.conn.execute("SELECT lot_id, shares, sold_on FROM money_sales ORDER BY id"):
        sales.setdefault(row["lot_id"], []).append(
            (date.fromisoformat(row["sold_on"]), row["shares"])
        )
    return [
        Lot(
            id=row["id"],
            account_id=row["account_id"],
            ticker=row["ticker"],
            shares=row["shares"],
            cost_per_share=row["cost_per_share"],
            bought_on=date.fromisoformat(row["bought_on"]),
            sold=tuple(sales.get(row["id"], ())),
        )
        for row in brain.conn.execute(
            "SELECT id, account_id, ticker, shares, cost_per_share, bought_on FROM money_lots "
            "ORDER BY bought_on, id"
        )
    ]


def cash_history(brain: Brain) -> list[Cash]:
    """Every cash balance the owner entered, oldest first; a later entry on the same day wins."""
    return [
        Cash(row["account_id"], row["amount"], date.fromisoformat(row["as_of"]))
        for row in brain.conn.execute(
            "SELECT account_id, amount, as_of FROM money_cash ORDER BY as_of, id"
        )
    ]


def cash_on(history: Sequence[Cash], account_id: int, day: date) -> float:
    amount = 0.0
    for entry in history:
        if entry.account_id == account_id and entry.as_of <= day:
            amount = entry.amount
    return amount


def apys(brain: Brain) -> dict[int, Apy]:
    """Each cash account's newest APY entry: by its day, then the later entry."""
    found: dict[int, Apy] = {}
    for row in brain.conn.execute(
        "SELECT account_id, apy, as_of FROM money_apy ORDER BY as_of, id"
    ):
        found[row["account_id"]] = Apy(
            row["account_id"], row["apy"], date.fromisoformat(row["as_of"])
        )
    return found


def contributions(brain: Brain, tax_year: int) -> list[Contribution]:
    return [
        Contribution(
            row["account_id"], row["amount"], date.fromisoformat(row["made_on"]), row["tax_year"]
        )
        for row in brain.conn.execute(
            "SELECT account_id, amount, made_on, tax_year FROM money_contributions "
            "WHERE tax_year = ? ORDER BY made_on, id",
            (tax_year,),
        )
    ]


def held_tickers(brain: Brain) -> list[str]:
    """Tickers with shares still open, in any account."""
    return sorted({lot.ticker for lot in lots(brain) if lot.open_shares > 0})


def ever_held(brain: Brain) -> list[str]:
    return sorted({lot.ticker for lot in lots(brain)})


# --- changes ---------------------------------------------------------------------------------


def add_account(brain: Brain, run: Run, name: str, kind: str) -> Account:
    clean = check_account_name(name)
    try:
        account_kind = AccountKind(kind)
    except ValueError:
        choices = ", ".join(k.value for k in AccountKind)
        raise HoldingsError(f"an account kind is one of {choices}") from None
    with brain.transaction():
        try:
            cursor = brain.conn.execute(
                "INSERT INTO money_accounts (name, kind, run_id, created_at) VALUES (?, ?, ?, ?)",
                (clean, account_kind, run.id, now_iso()),
            )
        except sqlite3.IntegrityError as exc:
            raise HoldingsError(f"there is already an account named {clean!r}") from exc
        account_id = int(cursor.lastrowid or 0)
        _log(brain, run, "account_added", account=account_id, kind=account_kind.value)
    return Account(account_id, clean, account_kind)


def buy(
    brain: Brain,
    run: Run,
    account: Account,
    *,
    ticker: str,
    shares: str | float,
    cost_per_share: str | float,
    bought_on: str | date,
    today: date,
) -> int:
    if account.kind is AccountKind.CASH:
        raise HoldingsError(
            f"{account.name} is a cash account: set its balance with 'hugo money cash set'"
        )
    symbol = check_ticker(ticker)
    count = check_amount(shares, "shares", limit=MAX_SHARES)
    price = check_amount(cost_per_share, "the cost per share", limit=MAX_PRICE, zero_ok=True)
    day = check_day(bought_on, "the date bought", today=today)
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO money_lots (account_id, ticker, shares, cost_per_share, bought_on, "
            "run_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (account.id, symbol, count, price, day.isoformat(), run.id, now_iso()),
        )
        lot_id = int(cursor.lastrowid or 0)
        _log(brain, run, "lot_added", account=account.id, lot=lot_id, ticker=symbol)
    return lot_id


def sell(
    brain: Brain,
    run: Run,
    account: Account,
    *,
    ticker: str,
    shares: str | float,
    price: str | float,
    sold_on: str | date,
    today: date,
) -> list[int]:
    """Sell from the oldest lots first, as Vanguard does by default. Returns the lots sold from."""
    symbol = check_ticker(ticker)
    count = check_amount(shares, "shares", limit=MAX_SHARES)
    proceeds = check_amount(price, "the sale price per share", limit=MAX_PRICE, zero_ok=True)
    day = check_day(sold_on, "the date sold", today=today)
    open_lots = [
        lot
        for lot in lots(brain)
        if lot.account_id == account.id and lot.ticker == symbol and lot.held_on(day) > EPSILON
    ]
    held = sum(lot.held_on(day) for lot in open_lots)
    later = sum(lot.open_shares for lot in open_lots)
    if count > min(held, later) + EPSILON:
        raise HoldingsError(
            f"{account.name} holds {min(held, later):g} shares of {symbol} on {day}, "
            f"fewer than {count:g}"
        )
    left, used = count, []
    with brain.transaction():
        for lot in open_lots:
            take = min(left, lot.held_on(day), lot.open_shares)
            if take <= EPSILON:
                continue
            brain.conn.execute(
                "INSERT INTO money_sales (lot_id, shares, price, sold_on, run_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (lot.id, take, proceeds, day.isoformat(), run.id, now_iso()),
            )
            used.append(lot.id)
            left -= take
            if left <= EPSILON:
                break
        _log(brain, run, "lots_sold", account=account.id, lots=used, ticker=symbol)
    return used


def set_cash(
    brain: Brain, run: Run, account: Account, *, amount: str | float, as_of: str | date, today: date
) -> None:
    value = check_amount(amount, "the cash balance", limit=MAX_CASH, zero_ok=True)
    day = check_day(as_of, "the date", today=today)
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO money_cash (account_id, amount, as_of, run_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (account.id, value, day.isoformat(), run.id, now_iso()),
        )
        _log(brain, run, "cash_set", account=account.id)


def set_apy(
    brain: Brain, run: Run, account: Account, *, apy: str | float, as_of: str | date, today: date
) -> float:
    """A cash account's yearly rate as the bank quotes it, in percent: "3.5" or "3.5%"."""
    if account.kind != AccountKind.CASH:
        raise HoldingsError(f"{account.name} is not a cash account: only cash accounts have an APY")
    text = str(apy).strip().removesuffix("%")
    rate = check_amount(text, "the APY", limit=MAX_APY_PERCENT, zero_ok=True) / 100
    day = check_day(as_of, "the date", today=today)
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO money_apy (account_id, apy, as_of, run_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (account.id, rate, day.isoformat(), run.id, now_iso()),
        )
        _log(brain, run, "apy_set", account=account.id)
    return rate


def add_contribution(
    brain: Brain,
    run: Run,
    account: Account,
    *,
    amount: str | float,
    made_on: str | date,
    today: date,
    tax_year: int | None = None,
) -> Contribution:
    """One Roth IRA contribution. It counts for the year it was made unless the owner names
    the year before (a contribution made by mid-April may count for the year before)."""
    if account.kind != AccountKind.ROTH_IRA:
        raise HoldingsError(
            f"{account.name} is not a Roth IRA: only a Roth IRA takes contributions"
        )
    value = check_amount(amount, "the contribution", limit=MAX_CONTRIBUTION)
    day = check_day(made_on, "the date", today=today)
    year = day.year if tax_year is None else tax_year
    if year not in (day.year, day.year - 1):
        raise HoldingsError("a contribution counts for the year it was made or the year before")
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO money_contributions (account_id, amount, made_on, tax_year, run_id, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (account.id, value, day.isoformat(), year, run.id, now_iso()),
        )
        _log(brain, run, "contribution_added", account=account.id, tax_year=year)
    return Contribution(account.id, value, day, year)


def lot_numbered(brain: Brain, lot_id: int) -> Lot:
    for lot in lots(brain):
        if lot.id == lot_id:
            return lot
    raise HoldingsError(f"there is no lot {lot_id}: 'hugo money list' shows the lot numbers")


def remove_lot(brain: Brain, run: Run, lot_id: int) -> Lot:
    """Delete one lot entered by mistake, with the sales recorded against it.

    Only the owner calls this, after confirming; the next daily job recomputes every value."""
    lot = lot_numbered(brain, lot_id)
    with brain.transaction():
        brain.conn.execute("DELETE FROM money_sales WHERE lot_id = ?", (lot.id,))
        brain.conn.execute("DELETE FROM money_lots WHERE id = ?", (lot.id,))
        _log(
            brain,
            run,
            "lot_removed",
            account=lot.account_id,
            lot=lot.id,
            ticker=lot.ticker,
            sales=len(lot.sold),
        )
    return lot


def _log(brain: Brain, run: Run, change: str, **data: object) -> None:
    brain.log(
        run,
        LogKind.MEMORY_CHANGE,
        Actor.OWNER,
        item_ref=f"money:{change}",
        data={"money": change, **data},
    )


__all__ = [
    "KIND_NAMES",
    "MONEY_SKILL",
    "Account",
    "AccountKind",
    "Apy",
    "Cash",
    "Contribution",
    "HoldingsError",
    "Lot",
    "accounts",
    "add_account",
    "add_contribution",
    "apys",
    "buy",
    "cash_history",
    "contributions",
    "held_tickers",
    "lot_numbered",
    "lots",
    "remove_lot",
    "sell",
    "set_apy",
    "set_cash",
]
