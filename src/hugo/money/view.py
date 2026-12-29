"""What the Money tab, the morning brief card, and `hugo money list` show, read from
`state.db` only: every number here was entered by the owner, fetched, or computed by code.
Nothing here fetches, computes metrics, or calls a model.
"""

import dataclasses
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from hugo.brain.store import Brain
from hugo.config import MoneyConfig
from hugo.money import holdings
from hugo.money.holdings import KIND_NAMES, AccountKind
from hugo.money.screen import RULE_TITLES, Match, RulesError, load_universe, reason_problems

HEADLINES_SHOWN = 12
BRIEF_HEADLINES = 3
CHART_DAYS = 92  # the value chart shows about three months
ALL = "all"
# Common guidance: a broad US stock fund has swung about 15 to 20% a year.
MARKET_SWING = (0.15, 0.20)


def dollars(value: float, *, sign: bool = False) -> str:
    text = f"${abs(value):,.2f}"
    if round(value, 2) < 0:
        return f"-{text}"
    return f"+{text}" if sign and round(value, 2) > 0 else text


def percent(value: float, *, places: int = 1, sign: bool = False) -> str:
    """A share as a percent. A value that rounds to zero is shown as zero, never "-0.0%"."""
    shown = round(value * 100, places)
    text = f"{abs(shown):.{places}f}%"
    if shown < 0:
        return f"-{text}"
    return f"+{text}" if sign and shown > 0 else text


def rate(value: float) -> str:
    """A rate as a bank quotes it: 0.035 is "3.5%", 0.0425 is "4.25%"."""
    return f"{value * 100:.2f}".rstrip("0").rstrip(".") + "%"


def whole(value: float, *, sign: bool = False) -> str:
    """Dollars without cents, as the Money tab's summaries show them."""
    text = f"${abs(value):,.0f}"
    if round(value) < 0:
        return f"-{text}"
    return f"+{text}" if sign and round(value) > 0 else text


def cash_label(accounts: Sequence[AccountRow]) -> str:
    """The name of all accounts' cash: a brokerage's own cash is not in a bank."""
    in_bank = all(a.kind == AccountKind.CASH.value or not a.cash for a in accounts)
    return "Cash in bank accounts" if in_bank else "Cash"


def account_label(account: AccountRow | holdings.Account) -> str:
    """An account's name, with its kind only when the name does not already say it."""
    kind = account.kind_name if isinstance(account, AccountRow) else KIND_NAMES[account.kind]
    if kind.casefold() in account.name.casefold():
        return account.name
    return f"{account.name} ({kind})"


@dataclass(frozen=True)
class LotRow:
    id: int
    ticker: str
    shares: float
    cost_per_share: float
    bought_on: str
    value: float | None  # the open shares at the newest stored close, or None without one


@dataclass(frozen=True)
class AccountRow:
    id: int
    name: str
    kind: str
    kind_name: str
    lots: list[LotRow]
    cash: float | None
    cash_as_of: str | None
    value: float | None
    gain: float | None
    gain_pct: float | None = None
    apy: float | None = None  # a cash account's newest APY, a fraction
    apy_as_of: str | None = None


@dataclass(frozen=True)
class Tile:
    key: str
    label: str
    text: str
    hint: str
    tone: str = ""  # "good", "bad", or ""


@dataclass(frozen=True)
class Share:
    name: str
    value: float
    share: float  # 0 to 1


@dataclass(frozen=True)
class MatchRow:
    rule: str
    title: str
    ticker: str
    name: str
    facts: dict[str, str]
    reason: str | None
    new: bool


@dataclass(frozen=True)
class HeadlineRow:
    title: str
    link: str
    source: str
    feed: str
    about: str | None
    matters: bool | None
    published_at: str | None


@dataclass(frozen=True)
class Brief:
    day: str
    day_change: float | None
    day_return: float | None
    value: float | None
    headlines: list[HeadlineRow]
    new_matches: list[MatchRow]


@dataclass(frozen=True)
class RiskTile:
    key: str
    label: str
    text: str
    say: str  # what it means, in plain words, built from the numbers
    source: str  # "computed" or "common guidance"
    name: str  # the term a reader can look up
    tone: str = ""


@dataclass(frozen=True)
class TargetRow:
    name: str
    share: float  # 0 to 1 of invested value
    target: float  # the target, or the most one stock may be
    limit: bool  # True: `target` is a most, not a target
    flag: str  # "+12", "-12", "over", or ""
    hot: bool  # drifted past the band, or over the most


@dataclass
class Targets:
    rows: list[TargetRow]
    next_step: str
    scope_note: str  # whose holdings the shares are of


@dataclass(frozen=True)
class HoldingRow:
    ticker: str
    shares: float
    lots: int
    cost: float  # what the open shares cost, in total
    value: float | None
    gain: float | None
    gain_pct: float | None


@dataclass(frozen=True)
class Meter:
    """A value against a goal: an emergency fund against the owner's setting, or a year's Roth
    contributions against the IRS limit (`goal` None when no limit is stored for the year)."""

    label: str
    value: float
    goal: float | None
    source: str
    year: int | None = None


@dataclass
class Scope:
    """What the Money tab shows for All accounts or for one account."""

    key: str  # "all", or an account id
    name: str
    kind: str | None  # None for All accounts
    lead: str
    value: float | None
    gain: float | None
    gain_pct: float | None
    day_return: float | None
    day: str | None
    series: list[tuple[str, float, float]]  # day, value, paid in (cost plus cash)
    holdings: list[HoldingRow]
    risk: list[RiskTile]
    risk_note: str
    targets: Targets | None
    apy: float | None = None
    cash: float = 0.0  # cash held in the scope at the newest close
    cash_as_of: str | None = None  # a cash account's: the day its typed-in balance is from


@dataclass
class MoneyPage:
    accounts: list[AccountRow] = field(default_factory=list)
    tiles: list[Tile] = field(default_factory=list)
    series: list[tuple[str, float, float]] = field(default_factory=list)  # day, value, cost
    drawdown: list[tuple[str, float]] = field(default_factory=list)
    by_account: list[Share] = field(default_factory=list)
    by_holding: list[Share] = field(default_factory=list)
    pairs: list[tuple[str, str, float]] = field(default_factory=list)
    matches: list[MatchRow] = field(default_factory=list)
    headlines: list[HeadlineRow] = field(default_factory=list)
    prices_day: str | None = None
    stale: bool = False  # the newest price fetch failed
    stale_error: str | None = None
    missing: list[str] = field(default_factory=list)  # held tickers with no stored close
    brief: Brief | None = None
    metrics_day: str | None = None
    value: float | None = None
    scopes: dict[str, Scope] = field(default_factory=dict)
    fund: Meter | None = None  # cash accounts against the emergency-fund setting
    roth: Meter | None = None  # this year's Roth contributions against the IRS limit
    profile: str = ""
    band: int = 0

    @property
    def empty(self) -> bool:
        return not self.accounts

    def scope(self, key: str | None) -> Scope | None:
        """The chosen scope, or All accounts for a key that names none."""
        return self.scopes.get(key or ALL) or self.scopes.get(ALL)


_TILES = (
    ("value", "Value", "holdings and cash at the newest close"),
    ("gain", "Gain against cost", "what the open lots are worth less what they cost"),
    ("cagr", "CAGR", "compound yearly growth, time-weighted"),
    ("volatility", "Volatility", "yearly, from daily returns"),
    ("sharpe", "Sharpe", "return per unit of volatility, no risk-free rate"),
    ("sortino", "Sortino", "like Sharpe, counting only falls"),
    ("max_drawdown", "Max drawdown", "the deepest fall from a high"),
    ("var_95", "VaR 95%", "a bad day: 1 day in 20 was this or worse"),
    ("cvar_95", "CVaR 95%", "the average of those worst days"),
    ("beta", "Beta vs VTI", "how much it moved with VTI"),
    ("alpha", "Alpha vs VTI", "yearly return beyond what beta explains"),
)


def _tile(key: str, metrics: dict[str, float]) -> str | None:
    value = metrics.get(key)
    if value is None:
        return None
    if key == "value":
        return dollars(value)
    if key == "gain":
        rate = metrics.get("gain_pct")
        return dollars(value, sign=True) + (f" ({percent(rate, sign=True)})" if rate else "")
    if key in ("sharpe", "sortino", "beta"):
        return f"{value:.2f}"
    places = 2 if key in ("var_95", "cvar_95") else 1
    return percent(value, places=places, sign=key in ("cagr", "alpha"))


def _tone(key: str, value: float | None) -> str:
    if value is None or key not in ("gain", "cagr", "alpha"):
        return ""
    return "good" if value > 0 else "bad" if value < 0 else ""


def money(
    brain: Brain, *, zone: ZoneInfo, now: datetime, settings: MoneyConfig | None = None
) -> MoneyPage:
    settings = settings or MoneyConfig(dir=Path("money"))
    page = MoneyPage(profile=settings.profile, band=settings.rebalance_band)
    apys = holdings.apys(brain)
    accounts = holdings.accounts(brain)
    lots = holdings.lots(brain)
    cash = holdings.cash_history(brain)
    latest = _latest_closes(brain)
    fetch = brain.conn.execute(
        "SELECT status, error FROM money_fetches WHERE what = 'prices' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    page.stale = fetch is not None and fetch["status"] == "failed"
    page.stale_error = fetch["error"] if page.stale else None
    days = [d for d, _ in latest.values()]
    page.prices_day = max(days) if days else None
    metrics_day = brain.conn.execute("SELECT max(day) FROM money_metrics").fetchone()[0]
    page.metrics_day = metrics_day
    metrics = _metrics(brain, metrics_day)
    total = metrics.get("total", {})
    page.value = total.get("value")
    for account in accounts:
        rows = [
            LotRow(
                id=lot.id,
                ticker=lot.ticker,
                shares=lot.open_shares,
                cost_per_share=lot.cost_per_share,
                bought_on=lot.bought_on.isoformat(),
                value=lot.open_shares * latest[lot.ticker][1] if lot.ticker in latest else None,
            )
            for lot in lots
            if lot.account_id == account.id and lot.open_shares > 0
        ]
        entries = [c for c in cash if c.account_id == account.id]
        named = metrics.get(account.scope, {})
        page.accounts.append(
            AccountRow(
                id=account.id,
                name=account.name,
                kind=account.kind.value,
                kind_name=KIND_NAMES[account.kind],
                lots=rows,
                cash=entries[-1].amount if entries else None,
                cash_as_of=entries[-1].as_of.isoformat() if entries else None,
                # A cash account is worth what the owner last typed in, before the next close too.
                value=entries[-1].amount
                if entries and account.kind is AccountKind.CASH
                else named.get("value"),
                gain=named.get("gain") if named.get("cost") else None,
                gain_pct=named.get("gain_pct"),
                apy=apys[account.id].apy if account.id in apys else None,
                apy_as_of=apys[account.id].as_of.isoformat() if account.id in apys else None,
            )
        )
    page.missing = sorted({lot.ticker for lot in lots if lot.open_shares > 0} - set(latest))
    for key, label, hint in _TILES:
        text = _tile(key, total)
        if text is not None:
            page.tiles.append(Tile(key, label, text, hint, _tone(key, total.get(key))))
    page.series = [
        (row["day"], row["value"], row["cost"])
        for row in brain.conn.execute(
            "SELECT day, value, cost FROM money_values WHERE scope = 'total' ORDER BY day"
        )
    ]
    page.drawdown = [
        (row["day"], row["drawdown"])
        for row in brain.conn.execute(
            "SELECT day, drawdown FROM money_values WHERE scope = 'total' ORDER BY day"
        )
    ]
    if page.value:
        page.by_account = sorted(
            (
                Share(a.name, a.value, a.value / page.value)
                for a in page.accounts
                if a.value is not None and a.value > 0
            ),
            key=lambda s: -s.value,
        )
        page.by_holding = _holdings_shares(page, total)
    page.pairs = [
        (*row["scope"].split(":")[1:3], row["value"])
        for row in brain.conn.execute(
            "SELECT scope, value FROM money_metrics WHERE day = ? AND scope GLOB 'pair:*' "
            "ORDER BY scope",
            (metrics_day,),
        )
    ]
    page.matches = matches(brain)
    page.headlines = headlines(brain, limit=HEADLINES_SHOWN)
    page.brief = brief(brain, total, page.matches, page.headlines)
    today = now.astimezone(zone).date()
    page.fund, page.roth = _meters(brain, page, settings, today)
    _scopes(brain, page, metrics, latest, lots, cash, settings, _funds(settings))
    return page


# --- the Money tab's scopes ------------------------------------------------------------------


# The IRS limit on Roth IRA contributions, under age 50, by tax year: a dated constant from
# the IRS's yearly announcement, never carried into a year it does not name.
ROTH_LIMITS: dict[int, float] = {2025: 7000.0, 2026: 7500.0}


def _funds(settings: MoneyConfig) -> frozenset[str]:
    """Tickers the universe file lists as funds: the core funds of the targets."""
    try:
        return frozenset(load_universe(settings.universe).funds)
    except RulesError:
        return frozenset()


def _meters(
    brain: Brain, page: MoneyPage, settings: MoneyConfig, today: date
) -> tuple[Meter | None, Meter | None]:
    cash_accounts = [a for a in page.accounts if a.kind == AccountKind.CASH.value]
    fund = None
    if cash_accounts:
        held = sum(a.cash or 0.0 for a in cash_accounts)
        fund = Meter("Emergency fund", held, settings.emergency_fund, "your setting")
    roth = None
    if any(a.kind == AccountKind.ROTH_IRA.value for a in page.accounts):
        made = sum(c.amount for c in holdings.contributions(brain, today.year))
        limit = ROTH_LIMITS.get(today.year)
        roth = Meter(f"Roth contributions {today.year}", made, limit, "IRS limit", year=today.year)
    return fund, roth


def _scopes(  # noqa: PLR0917 - what money() already read, passed on rather than read twice
    brain: Brain,
    page: MoneyPage,
    metrics: Mapping[str, Mapping[str, float]],
    latest: Mapping[str, tuple[str, float]],
    lots: Sequence[holdings.Lot],
    cash: Sequence[holdings.Cash],
    settings: MoneyConfig,
    funds: Collection[str],
) -> None:
    every = [a.id for a in page.accounts]
    entries: list[tuple[str, str, str | None, list[int]]] = [(ALL, "All accounts", None, every)]
    entries += [(str(a.id), a.name, a.kind, [a.id]) for a in page.accounts]
    for key, name, kind, ids in entries:
        scope_name = "total" if key == ALL else f"account:{key}"
        named = metrics.get(scope_name, {})
        rows = _holding_rows([lot for lot in lots if lot.account_id in ids], latest)
        page.scopes[key] = Scope(
            key=key,
            name=name,
            kind=kind,
            lead="",
            value=named.get("value"),
            gain=named.get("gain") if named.get("cost") else None,
            gain_pct=named.get("gain_pct"),
            day_return=named.get("day_return"),
            day=page.metrics_day,
            series=_series(brain, scope_name, cash, ids),
            holdings=rows,
            risk=_risk_tiles(named),
            risk_note=_risk_note(named, has_shares=bool(rows), has_metrics=bool(named)),
            targets=_targets(rows, settings, funds),
            cash=named.get("cash", 0.0),
        )
    whole_targets = page.scopes[ALL].targets
    for key, scope in page.scopes.items():
        if scope.targets is None and key != ALL and whole_targets is not None:
            scope.targets = dataclasses.replace(whole_targets, scope_note="all accounts")
        scope.lead = _lead(page, scope, lots)
        if key != ALL:
            account = next(a for a in page.accounts if str(a.id) == key)
            scope.apy = account.apy
            if account.kind == AccountKind.CASH.value:
                scope.value, scope.cash_as_of = account.value, account.cash_as_of


def _series(
    brain: Brain, scope: str, cash: Sequence[holdings.Cash], ids: Sequence[int]
) -> list[tuple[str, float, float]]:
    """About three months of value against what was paid in: the lots' cost plus cash, which
    counts at face value, so the gap between the lines is the gain."""
    rows = brain.conn.execute(
        "SELECT day, value, cost FROM money_values WHERE scope = ? ORDER BY day", (scope,)
    ).fetchall()
    if not rows:
        return []
    start = (date.fromisoformat(rows[-1]["day"]) - timedelta(days=CHART_DAYS)).isoformat()
    return [
        (
            row["day"],
            row["value"],
            row["cost"]
            + sum(holdings.cash_on(cash, a, date.fromisoformat(row["day"])) for a in ids),
        )
        for row in rows
        if row["day"] >= start
    ]


def _holding_rows(
    lots: Sequence[holdings.Lot], latest: Mapping[str, tuple[str, float]]
) -> list[HoldingRow]:
    by: dict[str, list[holdings.Lot]] = {}
    for lot in lots:
        if lot.open_shares > 0:
            by.setdefault(lot.ticker, []).append(lot)
    rows = []
    for ticker, group in by.items():
        shares = sum(lot.open_shares for lot in group)
        cost = sum(lot.open_shares * lot.cost_per_share for lot in group)
        value = shares * latest[ticker][1] if ticker in latest else None
        gain = value - cost if value is not None else None
        rows.append(
            HoldingRow(
                ticker=ticker,
                shares=shares,
                lots=len(group),
                cost=cost,
                value=value,
                gain=gain,
                gain_pct=gain / cost if gain is not None and cost > 0 else None,
            )
        )
    return sorted(rows, key=lambda r: (-(r.value or 0.0), r.ticker))


def swing_words(volatility: float) -> str:
    """The yearly swing against common guidance for the stock market, in words."""
    low, high = MARKET_SWING
    usual = f"the market's usual {low * 100:.0f} to {high * 100:.0f}%"
    if volatility < low * 2 / 3:
        return f"calmer than {usual}"
    if volatility < low:
        return f"a little calmer than {usual}"
    if volatility <= high:
        return f"about {usual}"
    ratio = round(volatility / ((low + high) / 2) * 2) / 2
    if ratio <= 1:
        return f"a little more than {usual}"
    times = "twice" if ratio == 2 else f"{ratio:g} times"
    return f"about {times} {usual}"


def _risk_tiles(named: Mapping[str, float]) -> list[RiskTile]:
    vol = named.get("mix_volatility")
    if vol is None:
        return []
    tiles = [
        RiskTile(
            "swing",
            "Yearly swing",
            percent(vol, places=0),
            swing_words(vol),
            "common guidance",
            "volatility",
        )
    ]
    drop = named.get("mix_max_drawdown")
    if drop is not None:
        tiles.append(
            RiskTile(
                "fall",
                "Worst fall",
                percent(drop),
                "from a high to the next low",
                "computed",
                "max drawdown",
                "bad" if drop < 0 else "",
            )
        )
    beta = named.get("mix_beta")
    if beta is not None:
        tiles.append(
            RiskTile(
                "beta",
                "Moves with the market",
                f"{beta:.2f}\N{MULTIPLICATION SIGN}",
                f"a 10% market drop has meant about {abs(beta) * 10:.0f}% here",
                "computed",
                "beta vs VTI",
            )
        )
    var = named.get("mix_var_95")
    usd = named.get("mix_var_95_usd")
    if var is not None:
        dollars_said = f", about {whole(abs(usd))}" if usd is not None else ""
        tiles.append(
            RiskTile(
                "var",
                "A bad day",
                percent(var),
                f"1 day in 20 is this bad or worse{dollars_said}",
                "computed",
                "VaR 95%",
            )
        )
    return tiles


def _span(days: float) -> str:
    if days >= 335:
        return "the past year"
    if days >= 56:
        return f"{round(days / 30.44)} months"
    weeks = round(days / 7)
    return f"{weeks} week{'s' if weeks != 1 else ''}" if weeks >= 2 else f"{days:.0f} days"


def _risk_note(named: Mapping[str, float], *, has_shares: bool, has_metrics: bool) -> str:
    if not has_shares:
        return "cash does not swing, so there are no risk numbers"
    days = named.get("mix_days")
    if days is None:
        return "risk appears after the next daily update, or run hugo money update"
    newest = sorted(k.split(":", 1)[1] for k in named if k.startswith("mix_new:"))
    span = _span(days)
    note = f"today's mix over {span}" + (f", {newest[0]} is new" if newest else "")
    if "mix_volatility" not in named:
        note += ": too few closes yet for risk numbers"
    return note


def _targets(
    rows: Sequence[HoldingRow], settings: MoneyConfig, funds: Collection[str]
) -> Targets | None:
    invested = sum(r.value for r in rows if r.value is not None)
    if invested <= 0:
        return None
    core = sum(r.value for r in rows if r.value is not None and r.ticker in funds) / invested
    single = 1.0 - core
    band = settings.rebalance_band / 100
    core_target = settings.core_target / 100
    most = settings.single_stock_max / 100

    def bucket(name: str, share: float, target: float) -> TargetRow:
        points = round((share - target) * 100)
        return TargetRow(
            name,
            share,
            target,
            False,
            f"{points:+d}" if points else "0",
            abs(share - target) > band,
        )

    out = [
        bucket("Core funds", core, core_target),
        bucket("Single stocks", single, 1 - core_target),
    ]
    for row in rows:
        if row.value is None or row.ticker in funds:
            continue
        share = row.value / invested
        out.append(
            TargetRow(row.ticker, share, most, True, "over" if share > most else "", share > most)
        )
    gaps = {"a core fund": core_target - core, "a single stock": (1 - core_target) - single}
    under, gap = max(gaps.items(), key=lambda item: item[1])
    if round(gap * 100) <= 0:
        step = "Next contribution: both kinds are on target"
    else:
        step = (
            f"Next contribution: putting it into {under} closes the biggest gap, "
            f"{round(gap * 100)} points under target"
        )
    return Targets(out, step, "")


def _lead(page: MoneyPage, scope: Scope, lots: Sequence[holdings.Lot]) -> str:
    if scope.key == ALL:
        count = len(page.accounts)
        return f"{count} account{'s' if count != 1 else ''} · you enter holdings, Hugo never trades"
    account = next(a for a in page.accounts if str(a.id) == scope.key)
    parts = [account.name]
    if account.kind != AccountKind.CASH.value and account.kind_name.casefold() not in (
        account.name.casefold()
    ):
        parts.append(account.kind_name)
    if account.kind == AccountKind.CASH.value:
        parts.append("your emergency fund")
        if account.apy is not None:
            parts.append(f"{rate(account.apy)} APY")
    elif account.kind == AccountKind.ROTH_IRA.value:
        parts.append("long-term, tax-free growth")
    else:
        opened = [lot.bought_on for lot in lots if lot.account_id == account.id]
        if opened:
            parts.append(f"first lot {min(opened).strftime('%b %-d, %Y')}")
    return " · ".join(parts)


def _holdings_shares(page: MoneyPage, total: dict[str, float]) -> list[Share]:
    value = page.value or 0.0
    by_ticker: dict[str, float] = {}
    for account in page.accounts:
        for lot in account.lots:
            if lot.value is not None:
                by_ticker[lot.ticker] = by_ticker.get(lot.ticker, 0.0) + lot.value
    cash = total.get("cash", 0.0)
    if cash > 0:
        by_ticker["Cash"] = cash
    return sorted(
        (Share(name, amount, amount / value) for name, amount in by_ticker.items() if value),
        key=lambda s: -s.value,
    )


def _latest_closes(brain: Brain) -> dict[str, tuple[str, float]]:
    return {
        row["ticker"]: (row["day"], row["close"])
        for row in brain.conn.execute(
            "SELECT p.ticker, p.day, p.close FROM money_prices p JOIN ("
            "SELECT ticker, max(day) AS day FROM money_prices GROUP BY ticker) m "
            "ON m.ticker = p.ticker AND m.day = p.day"
        )
    }


def _metrics(brain: Brain, day: str | None) -> dict[str, dict[str, float]]:
    found: dict[str, dict[str, float]] = {}
    if day is None:
        return found
    for row in brain.conn.execute(
        "SELECT scope, name, value FROM money_metrics WHERE day = ? AND scope NOT GLOB 'pair:*'",
        (day,),
    ):
        found.setdefault(row["scope"], {})[row["name"]] = row["value"]
    return found


def matches(brain: Brain) -> list[MatchRow]:
    days = [
        row["day"]
        for row in brain.conn.execute(
            "SELECT DISTINCT day FROM money_matches ORDER BY day DESC LIMIT 2"
        )
    ]
    if not days:
        return []
    before = (
        {
            (row["rule"], row["ticker"])
            for row in brain.conn.execute(
                "SELECT rule, ticker FROM money_matches WHERE day = ?", (days[1],)
            )
        }
        if len(days) > 1
        else set()
    )
    rows = brain.conn.execute(
        "SELECT m.rule, m.ticker, m.facts, m.reason, coalesce(q.name, '') AS name "
        "FROM money_matches m LEFT JOIN money_quotes q ON q.ticker = m.ticker "
        "WHERE m.day = ? ORDER BY m.rule, m.ticker",
        (days[0],),
    ).fetchall()
    out = []
    for row in rows:
        facts = json.loads(row["facts"])
        out.append(
            MatchRow(
                rule=row["rule"],
                title=RULE_TITLES.get(row["rule"], row["rule"]),
                ticker=row["ticker"],
                name=row["name"],
                facts=facts,
                reason=_checked_reason(row["rule"], row["ticker"], facts, row["reason"]),
                new=len(days) > 1 and (row["rule"], row["ticker"]) not in before,
            )
        )
    return out


def _checked_reason(
    rule: str, ticker: str, facts: dict[str, str], reason: str | None
) -> str | None:
    """The model's stored line, only if it still passes the checks it was stored under."""
    if not reason or rule not in RULE_TITLES:
        return None
    return None if reason_problems(Match(rule, ticker, facts), reason) else reason


def headlines(brain: Brain, *, limit: int) -> list[HeadlineRow]:
    """The newest headlines, those that matter first. Unsorted ones show too: the model only
    orders them, it never hides news."""
    rows = brain.conn.execute(
        "SELECT title, link, source, feed, about, matters, published_at FROM money_headlines "
        "WHERE about IS NULL OR about IS NOT 'other' "
        "ORDER BY coalesce(matters, 0) DESC, coalesce(published_at, fetched_at) DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        HeadlineRow(
            title=row["title"],
            link=row["link"],
            source=row["source"],
            feed=row["feed"],
            about=row["about"],
            matters=None if row["matters"] is None else bool(row["matters"]),
            published_at=row["published_at"],
        )
        for row in rows
    ]


def brief(
    brain: Brain,
    total: dict[str, float],
    found: Sequence[MatchRow],
    news: Sequence[HeadlineRow],
) -> Brief | None:
    row = brain.conn.execute("SELECT max(day) AS day FROM money_briefs").fetchone()
    if row is None or row["day"] is None:
        return None
    return Brief(
        day=row["day"],
        day_change=total.get("day_change"),
        day_return=total.get("day_return"),
        value=total.get("value"),
        headlines=[h for h in news if h.matters][:BRIEF_HEADLINES],
        new_matches=[m for m in found if m.new],
    )


def as_json(page: MoneyPage) -> dict[str, Any]:
    return dataclasses.asdict(page)


def day_words(text: str) -> str:
    return date.fromisoformat(text[:10]).strftime("%a %b %-d")


__all__ = ["Brief", "MoneyPage", "as_json", "dollars", "money", "percent"]
