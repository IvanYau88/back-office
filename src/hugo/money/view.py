"""What the Money tab, the morning brief card, and `hugo money list` show, read from
`state.db` only: every number here was entered by the owner, fetched, or computed by code.
Nothing here fetches, computes metrics, or calls a model.
"""

import dataclasses
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from hugo.brain.store import Brain
from hugo.money import holdings
from hugo.money.holdings import KIND_NAMES
from hugo.money.screen import RULE_TITLES

HEADLINES_SHOWN = 12
BRIEF_HEADLINES = 3


def dollars(value: float, *, sign: bool = False) -> str:
    text = f"${abs(value):,.2f}"
    if value < 0:
        return f"-{text}"
    return f"+{text}" if sign else text


def percent(value: float, *, places: int = 1, sign: bool = False) -> str:
    text = f"{value * 100:.{places}f}%"
    return f"+{text}" if sign and value > 0 else text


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

    @property
    def empty(self) -> bool:
        return not self.accounts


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


def money(brain: Brain, *, zone: ZoneInfo, now: datetime) -> MoneyPage:
    page = MoneyPage()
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
                value=named.get("value"),
                gain=named.get("gain") if named.get("cost") else None,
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
    return page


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
    return [
        MatchRow(
            rule=row["rule"],
            title=RULE_TITLES.get(row["rule"], row["rule"]),
            ticker=row["ticker"],
            name=row["name"],
            facts=json.loads(row["facts"]),
            reason=row["reason"],
            new=len(days) > 1 and (row["rule"], row["ticker"]) not in before,
        )
        for row in rows
    ]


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
