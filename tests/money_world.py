"""A made-up market and portfolio, offline: seeded random-walk closes, a few quotes, and feeds.

`tests/test_money.py` tests against it, and `seed_money` adds it to the made-up world of
`tests/board_world.py` for The Hub's screenshots and the screen-plan eval. Never real data.
"""

import json
import random
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from hugo.brain.store import Brain, RunStatus
from hugo.config import AppConfig
from hugo.money import holdings, news
from hugo.money.daily import run_daily
from hugo.money.net import Close, FetchError, Quote


def trading_days(end: date, count: int) -> list[date]:
    days: list[date] = []
    day = end
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return sorted(days)


MARKET_SEED = 20261216  # fixed, so every run draws the same made-up market


def market_moves(count: int) -> list[float]:
    """The made-up market's daily moves, shared by every ticker: a seeded random walk with
    calm and rough stretches, so drawdowns and bad days come out of the walk and differ."""
    rng = random.Random(MARKET_SEED)
    moves, rough = [], 1.0
    for _ in range(count):
        if rng.random() < 0.02:  # now and then the market turns calm or rough for a while
            rough = rng.choice((0.7, 1.0, 1.0, 1.6))
        moves.append(rng.gauss(0.0, 0.009 * rough))
    return moves


def walk(
    ticker: str,
    days: list[date],
    *,
    start: float,
    drift: float,
    beta: float = 1.0,
    spread: float = 0.006,
    market: Sequence[float] | None = None,
) -> list[Close]:
    """Deterministic closes: a seeded random walk that follows the shared market by `beta`,
    plus moves of its own (`spread`, daily), seeded by the ticker's letters, never `hash()`."""
    shared = market if market is not None else market_moves(len(days))
    rng = random.Random(zlib.crc32(ticker.encode()))
    closes, price = [], start
    for day, move in zip(days, shared, strict=False):
        price *= 1 + drift + beta * move + rng.gauss(0.0, spread)
        closes.append(Close(day, round(price, 4), round(price, 4)))
    return closes


@dataclass
class FakeMarket:
    closes_by: dict[str, list[Close]] = field(default_factory=dict)
    quotes_by: dict[str, Quote] = field(default_factory=dict)
    feeds: dict[str, bytes] = field(default_factory=dict)
    failing: set[str] = field(default_factory=set)
    asked: list[str] = field(default_factory=list)

    def closes(self, ticker: str, start: date, today: date) -> list[Close]:
        self.asked.append(ticker)
        if ticker in self.failing:
            raise FetchError(f"{ticker}: http 500")
        return [c for c in self.closes_by.get(ticker, []) if start <= c.day <= today]

    def quotes(self, tickers: Sequence[str]) -> dict[str, Quote]:
        return {t: q for t, q in self.quotes_by.items() if t in tickers}

    def ticker_feed(self, ticker: str) -> bytes:
        return self.feeds.get(ticker, rss())

    def market_feed(self, name: str) -> bytes:
        return self.feeds.get(name, rss())


def rss(*items: tuple[str, str], when: str = "Wed, 16 Dec 2026 14:00:00 +0000") -> bytes:
    body = "".join(
        f"<item><title>{t}</title><link>{link}</link><pubDate>{when}</pubDate></item>"
        for t, link in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{body}</channel></rss>'.encode()


def made_up_market(today: date) -> FakeMarket:
    days = trading_days(today, 420)
    fake = FakeMarket()
    market = market_moves(len(days))
    for ticker, start, drift, beta, spread in (
        ("VTI", 200.0, 0.0003, 1.0, 0.002),
        ("VXUS", 55.0, 0.0002, 0.85, 0.005),
        ("BND", 72.0, 0.00005, 0.05, 0.003),
        ("XOM", 100.0, 0.0005, 0.6, 0.009),
    ):
        fake.closes_by[ticker] = walk(
            ticker, days, start=start, drift=drift, beta=beta, spread=spread, market=market
        )
    fake.quotes_by = {
        "BND": Quote("BND", "ETF", "Total Bond", None, None, 3.7, 0.03, None),
        "XOM": Quote("XOM", "EQUITY", "Exxon", 4e11, 14.0, 3.4, None, None),
    }
    fake.feeds["CNBC"] = rss(("Stocks rise as inflation cools", "https://news.example/a"))
    return fake


def seed_money(brain: Brain, config: AppConfig, *, now: datetime) -> None:
    """A made-up portfolio in three accounts, a year of closes, the daily job's metrics and
    screen, and a few sorted headlines. No model and no network."""
    today = now.astimezone(config.runtime.zone).date()
    year_ago = today - timedelta(days=380)
    run = brain.start_run(holdings.MONEY_SKILL, dry_run=False)
    broker = holdings.add_account(brain, run, "Brokerage", "brokerage")
    roth = holdings.add_account(brain, run, "Roth IRA", "roth_ira")
    cash = holdings.add_account(brain, run, "Cash Plus", "cash")
    for account, ticker, shares, cost in (
        (broker, "VTI", "40", "205"),
        (broker, "XOM", "25", "98"),
        (roth, "VXUS", "120", "54.5"),
        (roth, "BND", "60", "71.8"),
    ):
        holdings.buy(
            brain,
            run,
            account,
            ticker=ticker,
            shares=shares,
            cost_per_share=cost,
            bought_on=year_ago.isoformat(),
            today=today,
        )
    holdings.set_cash(brain, run, cash, amount="6,250", as_of=year_ago.isoformat(), today=today)
    holdings.set_apy(brain, run, cash, apy="3.5", as_of=year_ago.isoformat(), today=today)
    holdings.add_contribution(
        brain, run, roth, amount="2,050", made_on=today.replace(month=1, day=1), today=today
    )
    brain.finish_run(run, RunStatus.DONE)
    market = made_up_market(today)
    stamp = now.strftime("%a, %d %b %Y %H:%M:%S +0000")
    market.feeds["VTI"] = rss(
        ("Total market funds draw record inflows", "https://news.example/vti"), when=stamp
    )
    market.feeds["XOM"] = rss(
        ("Oil major raises its dividend", "https://news.example/xom"), when=stamp
    )
    market.feeds["MarketWatch"] = rss(
        ("Treasury yields slip ahead of the Fed", "https://news.example/fed"), when=stamp
    )
    with brain.run("money-daily", dry_run=False) as daily:
        run_daily(brain, daily, config, market, None, now=now)
        news.fetch_news(
            brain,
            daily,
            tickers=["VTI", "XOM", "VXUS", "BND"],
            ticker_feed=market.ticker_feed,
            market_feed=market.market_feed,
            now=now,
        )
    # What the headline skill would have said; the world has no model.
    for feed, about in (("VTI", "VTI"), ("XOM", "XOM"), ("MarketWatch", "market")):
        brain.conn.execute(
            "UPDATE money_headlines SET about = ?, matters = 1 WHERE feed = ?", (about, feed)
        )
    brain.conn.execute(
        "UPDATE money_headlines SET about = 'market', matters = 0 WHERE about IS NULL"
    )
    # What the reason skill would have written for the screen's matches, from their facts.
    for row in brain.conn.execute(
        "SELECT rule, ticker, facts FROM money_matches WHERE rule = 'concentration'"
    ).fetchall():
        facts = json.loads(row["facts"])
        brain.conn.execute(
            "UPDATE money_matches SET reason = ? WHERE rule = ? AND ticker = ?",
            (
                f"{row['ticker']} is {facts['share of invested value']} of invested value, "
                f"above the {facts['single-stock max']} single-stock max in your settings.",
                row["rule"],
                row["ticker"],
            ),
        )
