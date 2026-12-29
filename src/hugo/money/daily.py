"""The finance jobs on the Stage 6 runtime, and `hugo money update` by hand.

The daily job, after the US market closes:
1. fetch closes for every ticker the owner holds or held, and the benchmark (VTI); a failure is
   retried with its error, then recorded, and the job fails so the runtime retries it and
   finally marks it `needs_owner`; the board then says "prices not updated";
2. compute and store the values and metrics (`quant`), which commit before any model call;
3. fetch the universe's closes and week-old quotes, and run the screen (`screen`);
4. read the headline feeds (`news`);
5. ask the model, last, for the screen's one-line reasons and the headlines' sort. A model that
   is down never undoes steps 1 to 4: matches show without a reason and headlines unsorted.

The morning brief job reads the feeds again, sorts new headlines, writes the day's brief for Home
(`hugo.brief`: the night's important mail, what waits, and the newest close), and reports it once
a day; the worker turns that into the fixed sentence "Your morning brief is
ready, check Hugo." Nothing in either job writes an amount anywhere but `state.db`.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso
from hugo.brief.write import write_brief
from hugo.config import AppConfig
from hugo.model.client import DecisionStatus, ModelClient
from hugo.money import holdings, market, news, quant, screen
from hugo.money.market import BENCHMARK, Market
from hugo.money.net import FetchError, FetchPolicyError, describe
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import system_clock
from hugo.runtime.store import Event
from hugo.skills.loader import load_skill

DAILY_SKILL = "money-daily"
BRIEF_SKILL = "money-brief"
REASON_SKILL = "money-reason"
MONEY_BRIEF = "money_brief"
REASON_LIMIT = 25  # model reasons asked for in one run


@dataclass
class DailyReport:
    prices: market.PriceUpdate = field(default_factory=market.PriceUpdate)
    day: date | None = None
    matches: int = 0
    reasons: int = 0
    headlines: int = 0
    sorted: int = 0
    notes: list[str] = field(default_factory=list)


def price_starts(
    lots: Sequence[holdings.Lot], cash: Sequence[holdings.Cash], today: date
) -> dict[str, date]:
    """The oldest close each ticker needs: a week before its first lot, and at least a year."""
    year = today - timedelta(days=market.HISTORY_DAYS)
    starts: dict[str, date] = {}
    for lot in lots:
        first = lot.bought_on - timedelta(days=7)
        starts[lot.ticker] = min(starts.get(lot.ticker, year), first)
    earliest = min([*starts.values(), *(c.as_of for c in cash), year])
    starts[BENCHMARK] = min(starts.get(BENCHMARK, year), earliest)
    return starts


def run_daily(
    brain: Brain,
    run: Run,
    config: AppConfig,
    market_data: Market,
    model: ModelClient | None,
    *,
    now: datetime,
) -> DailyReport:
    report = DailyReport()
    today = now.astimezone(config.runtime.zone).date()
    retries = config.limits.max_retries
    lots = holdings.lots(brain)
    cash = holdings.cash_history(brain)
    accounts = holdings.accounts(brain)
    starts = price_starts(lots, cash, today)
    needed = sorted(starts)

    report.prices = market.update_prices(
        brain, run, market_data, needed, starts=starts, today=today, max_retries=retries
    )
    with brain.transaction():
        market.record_fetch(
            brain,
            run,
            "prices",
            ok=report.prices.ok,
            tickers=len(report.prices.fetched),
            last_day=report.prices.last_day,
            error="; ".join(report.prices.failed.values()) or None,
        )
    if not report.prices.ok:
        raise JobFailedError(f"prices not updated for {', '.join(sorted(report.prices.failed))}")

    prices = market.stored_closes(brain, needed)
    results = quant.compute(accounts, lots, cash, prices, benchmark=BENCHMARK)
    report.day = results.last_day
    if results.last_day is not None:
        mix = quant.mix_risk(
            accounts,
            lots,
            cash,
            holdings.apys(brain),
            prices,
            benchmark=BENCHMARK,
            end=results.last_day,
        )
        for scope, named in mix.items():
            results.metrics.setdefault(scope, {}).update(named)
        store_results(brain, run, results)

    universe = screen.load_universe(config.money.universe)
    rules = screen.load_rules(config.paths.money_rules, config.money.example_rules)
    others = [t for t in universe.tickers if t not in starts]
    year = {t: today - timedelta(days=market.HISTORY_DAYS) for t in others}
    extra = market.update_prices(
        brain, run, market_data, others, starts=year, today=today, max_retries=0
    )
    if extra.failed:
        report.notes.append(f"{len(extra.failed)} universe ticker(s) not updated")
    held = holdings.held_tickers(brain)
    try:
        market.update_quotes(
            brain,
            run,
            market_data,
            sorted({*universe.tickers, *held}),
            today=today,
            max_retries=retries,
        )
        quotes_ok, quotes_error = True, None
    except (FetchError, FetchPolicyError) as exc:
        quotes_ok, quotes_error = False, describe(exc)
        report.notes.append("quotes not updated")
    with brain.transaction():
        market.record_fetch(brain, run, "quotes", ok=quotes_ok, error=quotes_error)

    if results.last_day is not None or held:
        day = results.last_day or report.prices.last_day or today
        found = screen.screen(
            screen.ScreenInput(
                universe=universe,
                rules=rules,
                held=held,
                weights=results.weights,
                closes=market.stored_closes(brain, sorted({*universe.tickers, *held})),
                quotes=market.stored_quotes(brain),
                portfolio=results.returns,
                benchmark=BENCHMARK,
                today=day,
                single_stock_max=config.money.single_stock_max,
            )
        )
        store_matches(brain, run, day, found)
        report.matches = len(found)

    feeds = news.fetch_news(
        brain,
        run,
        tickers=held,
        ticker_feed=market_data.ticker_feed,
        market_feed=market_data.market_feed,
        now=now,
    )
    report.headlines = feeds.stored
    with brain.transaction():
        market.record_fetch(
            brain,
            run,
            "news",
            ok=not feeds.failed,
            error="; ".join(feeds.failed.values())[:200] or None,
        )

    if model is not None:
        report.reasons = _model_step(brain, run, lambda: write_reasons(brain, run, config, model))
        report.sorted = _model_step(
            brain, run, lambda: sort_headlines(brain, run, config, model, now=now)
        )
    if report.day is not None:
        brain.conn.execute(
            "INSERT INTO money_briefs (day, run_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (day) DO NOTHING",
            (report.day.isoformat(), run.id, now_iso()),
        )
    return report


# --- storing results -------------------------------------------------------------------------


def store_results(brain: Brain, run: Run, results: quant.Results) -> None:
    """The whole value series, replaced, and this day's metrics, kept with every earlier day's."""
    day = results.last_day
    if day is None:
        return
    with brain.transaction():
        brain.conn.execute("DELETE FROM money_values")
        brain.conn.executemany(
            "INSERT INTO money_values (day, scope, value, cost, drawdown, run_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (p.day.isoformat(), scope, max(p.value, 0.0), max(p.cost, 0.0), p.drawdown, run.id)
                for scope, points in results.values.items()
                for p in points
            ],
        )
        brain.conn.execute("DELETE FROM money_metrics WHERE day = ?", (day.isoformat(),))
        rows = [
            (day.isoformat(), scope, name, value, run.id)
            for scope, named in results.metrics.items()
            for name, value in named.items()
        ]
        rows += [
            (day.isoformat(), f"pair:{a}:{b}", "correlation", value, run.id)
            for (a, b), value in results.pairs.items()
        ]
        rows += [
            (day.isoformat(), quant.TOTAL, f"weight:{t}"[:40], w, run.id)
            for t, w in results.weights.items()
        ]
        brain.conn.executemany(
            "INSERT INTO money_metrics (day, scope, name, value, run_id) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref="money:metrics",
            data={
                "day": day.isoformat(),
                "scopes": len(results.metrics),
                "missing": results.missing,
            },
        )


def store_matches(brain: Brain, run: Run, day: date, found: Sequence[screen.Match]) -> None:
    """This day's matches. A match already stored keeps its reason."""
    with brain.transaction():
        keep = {(m.rule, m.ticker) for m in found}
        for row in brain.conn.execute(
            "SELECT rule, ticker FROM money_matches WHERE day = ?", (day.isoformat(),)
        ).fetchall():
            if (row["rule"], row["ticker"]) not in keep:
                brain.conn.execute(
                    "DELETE FROM money_matches WHERE day = ? AND rule = ? AND ticker = ?",
                    (day.isoformat(), row["rule"], row["ticker"]),
                )
        for match in found:
            brain.conn.execute(
                "INSERT INTO money_matches (day, rule, ticker, facts, run_id) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT (day, rule, ticker) DO UPDATE SET "
                "facts = excluded.facts, reason = CASE WHEN facts IS excluded.facts "
                "THEN reason END",
                (
                    day.isoformat(),
                    match.rule,
                    match.ticker,
                    json.dumps(match.facts, sort_keys=True),
                    run.id,
                ),
            )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref="money:screen",
            data={"day": day.isoformat(), "matches": len(found)},
        )


def write_reasons(brain: Brain, run: Run, config: AppConfig, model: ModelClient) -> int:
    """One line per new match, from the model, kept only if `screen.reason_problems` finds
    nothing wrong with it after the retries."""
    skill = load_skill(config.paths.skills_dir, REASON_SKILL, owner=brain.owner().display_name)
    rows = brain.conn.execute(
        "SELECT m.day, m.rule, m.ticker, m.facts, coalesce(q.name, '') AS name "
        "FROM money_matches m LEFT JOIN money_quotes q ON q.ticker = m.ticker "
        "WHERE m.reason IS NULL AND m.day = (SELECT max(day) FROM money_matches) "
        "ORDER BY m.rule, m.ticker LIMIT ?",
        (REASON_LIMIT,),
    ).fetchall()
    written = 0
    for row in rows:
        match = screen.Match(row["rule"], row["ticker"], json.loads(row["facts"]))
        decision = model.decide(
            run,
            skill,
            screen.reason_input(match, row["name"]),
            checks=[screen.reason_check(match)],
            item_ref=f"money:match:{match.rule}:{match.ticker}"[:200],
        )
        if decision.status is DecisionStatus.MODEL_ERROR:
            break
        if decision.status is not DecisionStatus.OK or decision.output is None:
            continue  # the line failed its checks every time: the match shows without one
        reason = str(decision.output["reason"]).strip()
        if screen.reason_problems(match, reason):
            continue
        brain.conn.execute(
            "UPDATE money_matches SET reason = ? WHERE day = ? AND rule = ? AND ticker = ?",
            (reason, row["day"], row["rule"], row["ticker"]),
        )
        written += 1
    return written


def sort_headlines(
    brain: Brain, run: Run, config: AppConfig, model: ModelClient, *, now: datetime
) -> int:
    held = holdings.held_tickers(brain)
    names = {t: q.name for t, q in market.stored_quotes(brain).items() if t in held}
    skill = load_skill(
        config.paths.skills_dir, news.HEADLINE_SKILL, owner=brain.owner().display_name
    )
    return news.classify(
        brain, run, model, skill, holdings={t: names.get(t, "") for t in held}, now=now
    )


# --- runtime jobs ------------------------------------------------------------------------------


class MoneyDailyJob:
    skill = DAILY_SKILL
    dry_run = False  # it reads public data and writes only state.db; it never touches mail

    def __init__(
        self,
        config: AppConfig,
        *,
        open_market: Callable[[], Market],
        open_model: Callable[[Brain], ModelClient],
        clock: Callable[[], datetime] = system_clock,
    ) -> None:
        self._config = config
        self._open_market = open_market
        self._open_model = open_model
        self._clock = clock

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        model = _model_or_none(self._open_model, brain, run)
        report = run_daily(brain, run, self._config, self._open_market(), model, now=self._clock())
        return JobResult(counts=_counts(report))


class MoneyBriefJob:
    skill = BRIEF_SKILL
    dry_run = False

    def __init__(
        self,
        config: AppConfig,
        *,
        open_market: Callable[[], Market],
        open_model: Callable[[Brain], ModelClient],
        clock: Callable[[], datetime] = system_clock,
    ) -> None:
        self._config = config
        self._open_market = open_market
        self._open_model = open_model
        self._clock = clock

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        now = self._clock()
        # Written before the feeds are read, so nothing on the network can cost the owner the
        # brief, and again after them, with the morning's headlines.
        model = _model_or_none(self._open_model, brain, run)
        write_brief(brain, run, self._config, None, now=now)
        source = self._open_market()
        feeds = news.fetch_news(
            brain,
            run,
            tickers=holdings.held_tickers(brain),
            ticker_feed=source.ticker_feed,
            market_feed=source.market_feed,
            now=now,
        )
        sorted_n = (
            _model_step(
                brain, run, lambda: sort_headlines(brain, run, self._config, model, now=now)
            )
            if model
            else 0
        )
        brief = write_brief(brain, run, self._config, model, now=now)
        return JobResult(
            briefs=[f"brief:{brief.day}"],
            counts={"headlines": feeds.stored, "sorted": sorted_n, "important": brief.important},
        )


def _model_or_none(
    open_model: Callable[[Brain], ModelClient], brain: Brain, run: Run
) -> ModelClient | None:
    """The model, or None when it cannot be opened: the finance jobs work without it."""
    try:
        return open_model(brain)
    except Exception as exc:
        brain.log(
            run,
            LogKind.CHECK_FAILED,
            Actor.CODE,
            item_ref="money:model",
            data={"model": "unavailable", "error": type(exc).__name__},
        )
        return None


def _model_step(brain: Brain, run: Run, step: Callable[[], int]) -> int:
    """A model step that may fail without undoing anything: its error is logged, and what it
    did not finish is tried again on the next run."""
    try:
        return step()
    except Exception as exc:
        brain.log(
            run,
            LogKind.CHECK_FAILED,
            Actor.CODE,
            item_ref="money:model",
            data={"model": "failed", "error": type(exc).__name__},
        )
        return 0


def _counts(report: DailyReport) -> dict[str, int]:
    return {
        "prices": len(report.prices.fetched),
        "matches": report.matches,
        "reasons": report.reasons,
        "headlines": report.headlines,
        "sorted": report.sorted,
    }


__all__ = ["MONEY_BRIEF", "MoneyBriefJob", "MoneyDailyJob", "run_daily"]
