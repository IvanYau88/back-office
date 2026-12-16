"""Daily closes and quotes: fetched through `hugo.money.net`, stored in `state.db` with their
history, and read back for the metrics and the screen.

A fetch that fails is retried with its error, at most `max_retries` times, and is then recorded
as failed; the board then says "prices not updated" and shows only closes that were fetched.
Nothing here ever fills in, estimates, or guesses a price.
"""

import functools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso
from hugo.money import net
from hugo.money.net import Close, FetchError, FetchPolicyError, Quote

BENCHMARK = "VTI"
REFETCH_DAYS = 10  # the newest closes are fetched again, so a late correction replaces them
HISTORY_DAYS = 400  # a year and a bit of closes for every ticker, for 1-year screens
QUOTE_MAX_AGE_DAYS = 7


class Market(Protocol):
    """Where closes, quotes and feeds come from: `YahooMarket`, or a fake in tests."""

    def closes(self, ticker: str, start: date, today: date) -> list[Close]: ...

    def quotes(self, tickers: Sequence[str]) -> dict[str, Quote]: ...

    def ticker_feed(self, ticker: str) -> bytes: ...

    def market_feed(self, name: str) -> bytes: ...


class YahooMarket:
    def __init__(self, cache_dir: Path) -> None:
        self._cache = cache_dir

    def closes(self, ticker: str, start: date, today: date) -> list[Close]:
        return net.fetch_closes(ticker, start, cache_dir=self._cache, today=today)

    def quotes(self, tickers: Sequence[str]) -> dict[str, Quote]:
        return net.fetch_quotes(tickers, cache_dir=self._cache)

    def ticker_feed(self, ticker: str) -> bytes:
        return net.fetch_ticker_feed(ticker)

    def market_feed(self, name: str) -> bytes:
        return net.fetch_market_feed(name)


@dataclass
class PriceUpdate:
    fetched: dict[str, int] = field(default_factory=dict)  # ticker: closes stored
    failed: dict[str, str] = field(default_factory=dict)  # ticker: the last error
    last_day: date | None = None

    @property
    def ok(self) -> bool:
        return not self.failed


def with_retries[T](attempt: Callable[[], T], *, max_retries: int) -> T:
    """`attempt()`, tried again after a `FetchError` at most `max_retries` times. A policy
    refusal is never retried: asking again cannot make it allowed."""
    for tries in range(max_retries + 1):
        try:
            return attempt()
        except FetchPolicyError:
            raise
        except FetchError:
            if tries == max_retries:
                raise
    raise AssertionError("unreachable")


def update_prices(
    brain: Brain,
    run: Run,
    market: Market,
    tickers: Iterable[str],
    *,
    starts: dict[str, date],
    today: date,
    max_retries: int,
) -> PriceUpdate:
    """Fetch and store new closes for each ticker. `starts` gives the oldest day each one
    needs; a ticker whose stored history already reaches back that far gets only its newest
    closes again."""
    report = PriceUpdate()
    for ticker in sorted(set(tickers)):
        need = starts.get(ticker, today - timedelta(days=HISTORY_DAYS))
        first, last = stored_range(brain, ticker)
        start = (
            need
            if first is None or first > need + timedelta(days=7) or last is None
            else (max(need, last - timedelta(days=REFETCH_DAYS)))
        )
        try:
            closes = with_retries(
                functools.partial(market.closes, ticker, start, today), max_retries=max_retries
            )
        except (FetchError, FetchPolicyError) as exc:
            report.failed[ticker] = net.describe(exc)
            continue
        if not closes:
            report.failed[ticker] = f"{ticker}: no closes in the answer"
            continue
        store_closes(brain, ticker, closes)
        report.fetched[ticker] = len(closes)
        newest = closes[-1].day
        report.last_day = newest if report.last_day is None else max(report.last_day, newest)
    brain.log(
        run,
        LogKind.OUTCOME,
        Actor.CODE,
        item_ref="money:prices",
        data={
            "fetched": len(report.fetched),
            "failed": sorted(report.failed)[:20],
            "last_day": report.last_day.isoformat() if report.last_day else None,
        },
    )
    return report


def store_closes(brain: Brain, ticker: str, closes: Sequence[Close]) -> None:
    at = now_iso()
    with brain.transaction():
        brain.conn.executemany(
            "INSERT INTO money_prices (ticker, day, close, adj_close, fetched_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT (ticker, day) DO UPDATE SET "
            "close = excluded.close, adj_close = excluded.adj_close, "
            "fetched_at = excluded.fetched_at",
            [(ticker, c.day.isoformat(), c.close, c.adj_close, at) for c in closes],
        )


def stored_range(brain: Brain, ticker: str) -> tuple[date | None, date | None]:
    row = brain.conn.execute(
        "SELECT min(day) AS first, max(day) AS last FROM money_prices WHERE ticker = ?", (ticker,)
    ).fetchone()
    if row is None or row["first"] is None:
        return None, None
    return date.fromisoformat(row["first"]), date.fromisoformat(row["last"])


def stored_closes(brain: Brain, tickers: Iterable[str]) -> dict[str, list[Close]]:
    wanted = sorted(set(tickers))
    found: dict[str, list[Close]] = {t: [] for t in wanted}
    if not wanted:
        return found
    rows = brain.conn.execute(
        f"SELECT ticker, day, close, adj_close FROM money_prices WHERE ticker IN "
        f"({','.join('?' * len(wanted))}) ORDER BY ticker, day",
        wanted,
    )
    for row in rows:
        found[row["ticker"]].append(
            Close(date.fromisoformat(row["day"]), row["close"], row["adj_close"])
        )
    return found


def record_fetch(
    brain: Brain,
    run: Run,
    what: str,
    *,
    ok: bool,
    tickers: int = 0,
    last_day: date | None = None,
    error: str | None = None,
) -> None:
    brain.conn.execute(
        "INSERT INTO money_fetches (run_id, what, status, tickers, last_day, error, at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            run.id,
            what,
            "ok" if ok else "failed",
            tickers,
            last_day.isoformat() if last_day else None,
            (error or None) and str(error)[:200],
            now_iso(),
        ),
    )


def update_quotes(
    brain: Brain, run: Run, market: Market, tickers: Iterable[str], *, today: date, max_retries: int
) -> int:
    """Refresh quotes older than a week, in one batched fetch. Returns how many were stored."""
    cutoff = (today - timedelta(days=QUOTE_MAX_AGE_DAYS)).isoformat()
    fresh = {
        row["ticker"]
        for row in brain.conn.execute(
            "SELECT ticker FROM money_quotes WHERE fetched_at >= ?", (cutoff,)
        )
    }
    stale = sorted(set(tickers) - fresh)
    if not stale:
        return 0
    quotes = with_retries(lambda: market.quotes(stale), max_retries=max_retries)
    at = now_iso()
    with brain.transaction():
        brain.conn.executemany(
            "INSERT INTO money_quotes (ticker, quote_type, name, market_cap, pe, dividend_yield, "
            "expense_ratio, high_52w, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (ticker) DO UPDATE SET quote_type = excluded.quote_type, "
            "name = excluded.name, market_cap = excluded.market_cap, pe = excluded.pe, "
            "dividend_yield = excluded.dividend_yield, expense_ratio = excluded.expense_ratio, "
            "high_52w = excluded.high_52w, fetched_at = excluded.fetched_at",
            [
                (
                    q.ticker,
                    q.quote_type,
                    q.name,
                    q.market_cap,
                    q.pe,
                    q.dividend_yield,
                    q.expense_ratio,
                    q.high_52w,
                    at,
                )
                for q in quotes.values()
            ],
        )
    brain.log(
        run,
        LogKind.OUTCOME,
        Actor.CODE,
        item_ref="money:quotes",
        data={"asked": len(stale), "stored": len(quotes)},
    )
    return len(quotes)


def stored_quotes(brain: Brain) -> dict[str, Quote]:
    return {
        row["ticker"]: Quote(
            ticker=row["ticker"],
            quote_type=row["quote_type"],
            name=row["name"],
            market_cap=row["market_cap"],
            pe=row["pe"],
            dividend_yield=row["dividend_yield"],
            expense_ratio=row["expense_ratio"],
            high_52w=row["high_52w"],
        )
        for row in brain.conn.execute("SELECT * FROM money_quotes")
    }


__all__ = [
    "BENCHMARK",
    "Market",
    "PriceUpdate",
    "YahooMarket",
    "record_fetch",
    "stored_closes",
    "update_prices",
    "update_quotes",
]
