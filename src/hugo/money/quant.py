"""Portfolio math: daily values, time-weighted returns, and QuantStats metrics.

The only module that uses pandas or QuantStats. QuantStats is only ever handed pandas Series
that code built from stored closes (`_qs` refuses anything else), never a ticker, so it never
downloads anything; a test blocks the network around every call.

Returns are time-weighted: a day's return is what the holdings of the day before earned, with
adjusted closes (which count dividends), so a buy or a sale is never counted as a gain. Cash
counts in the value at a return of zero. Values use plain closes, as a statement does.
QuantStats 0.0.86 has no historical value at risk (its `value_at_risk` is parametric), so the
historical VaR is the 5% quantile of daily returns, from pandas; the CVaR is QuantStats'
historical one, the mean of the returns at or below that.
"""

import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

os.environ.setdefault("MPLBACKEND", "Agg")  # QuantStats imports matplotlib; never a window

import pandas as pd
import quantstats as qs

from hugo.money.holdings import Account, Apy, Cash, Lot, cash_on
from hugo.money.net import Close

MIN_RETURNS = 20  # fewer daily returns than this give no metrics
MIX_DAYS = 365  # today's mix is replayed over this many calendar days of closes
MIX_SHORT_DAYS = 14  # a window shorter than MIX_DAYS by more than this names the newest ticker
MIX_PREFIX = "mix_"
YEAR_DAYS = 252
CONFIDENCE = 0.95
TOTAL = "total"

METRIC_NAMES = (
    "value",
    "cash",
    "cost",
    "gain",
    "gain_pct",
    "day_change",
    "day_return",
    "cagr",
    "volatility",
    "sharpe",
    "sortino",
    "max_drawdown",
    "var_95",
    "cvar_95",
    "beta",
    "alpha",
)


@dataclass(frozen=True)
class Point:
    day: date
    value: float
    cost: float
    drawdown: float


@dataclass
class Results:
    last_day: date | None
    values: dict[str, list[Point]] = field(default_factory=dict)  # scope: one point per day
    metrics: dict[str, dict[str, float]] = field(default_factory=dict)  # scope: name: value
    pairs: dict[tuple[str, str], float] = field(default_factory=dict)  # 1-year correlation
    weights: dict[str, float] = field(default_factory=dict)  # ticker: share of the total
    missing: list[str] = field(default_factory=list)  # held tickers with no stored close
    returns: Any = None  # the total's daily returns, a pandas Series, for the screen


def _qs(fn: Callable[..., Any], *series: Any, **kwargs: Any) -> Any:
    """Call a QuantStats function on Series only: a ticker string would make it download."""
    for item in series:
        if not isinstance(item, pd.Series):
            raise TypeError(f"QuantStats takes pandas Series here, not {type(item).__name__}")
    return fn(*series, **kwargs)


def _series(rows: Sequence[Close], *, adjusted: bool) -> Any:
    index = pd.DatetimeIndex([pd.Timestamp(c.day) for c in rows])
    values = [c.adj_close if adjusted else c.close for c in rows]
    return pd.Series(values, index=index, dtype="float64").sort_index()


def _frames(prices: Mapping[str, Sequence[Close]]) -> tuple[Any, Any]:
    close = pd.DataFrame({t: _series(rows, adjusted=False) for t, rows in prices.items()})
    adjusted = pd.DataFrame({t: _series(rows, adjusted=True) for t, rows in prices.items()})
    return close.sort_index(), adjusted.sort_index()


def _returns(prices: Any) -> Any:
    return prices.pct_change(fill_method=None).dropna()


def compute(
    accounts: Sequence[Account],
    lots: Sequence[Lot],
    cash: Sequence[Cash],
    prices: Mapping[str, Sequence[Close]],
    *,
    benchmark: str,
) -> Results:
    """Values and metrics per account and in total, from stored closes only."""
    held = sorted({lot.ticker for lot in lots})
    known = {t: rows for t, rows in prices.items() if rows}
    missing = [t for t in held if t not in known]
    calendar_source = [t for t in (*held, benchmark) if t in known]
    if not lots and not cash:
        return Results(last_day=None, missing=missing)
    if not calendar_source:
        return Results(last_day=None, missing=missing)
    close, adjusted = _frames({t: known[t] for t in calendar_source})
    start = pd.Timestamp(min([lot.bought_on for lot in lots] + [c.as_of for c in cash]))
    close = close[close.index >= start].ffill()
    adjusted = adjusted[adjusted.index >= start].ffill()
    if close.empty:
        return Results(last_day=None, missing=missing)
    last = close.index[-1].date()
    results = Results(last_day=last, missing=missing)

    scopes: list[tuple[str, list[Lot], list[int]]] = [
        (TOTAL, [lot for lot in lots if lot.ticker in known], [a.id for a in accounts])
    ]
    for account in accounts:
        scopes.append(
            (
                account.scope,
                [lot for lot in lots if lot.account_id == account.id and lot.ticker in known],
                [account.id],
            )
        )
    bench = _returns(adjusted[benchmark]) if benchmark in adjusted.columns else None
    for scope, scope_lots, account_ids in scopes:
        has_cash = any(c.account_id in account_ids for c in cash)
        if not scope_lots and not has_cash:
            continue
        series = _scope_series(scope_lots, cash, account_ids, close, adjusted)
        if series is None:
            continue
        value, securities, cost, returns = series
        drawdown = (
            _qs(qs.stats.to_drawdown_series, returns).clip(upper=0.0)
            if len(returns)
            else pd.Series(0.0, index=value.index)
        )
        drawdown = drawdown.reindex(value.index).fillna(0.0)
        results.values[scope] = [
            Point(d.date(), float(value[d]), float(cost[d]), float(min(drawdown[d], 0.0)))
            for d in value.index
            if math.isfinite(value[d])
        ]
        results.metrics[scope] = _metrics(value, securities, cost, returns, bench)
        if scope == TOTAL:
            results.returns = returns
    total = results.metrics.get(TOTAL, {}).get("value", 0.0)
    if total > 0:
        for ticker in held:
            if ticker not in known:
                continue
            shares = sum(lot.held_on(last) for lot in lots if lot.ticker == ticker)
            if shares > 0:
                results.weights[ticker] = shares * float(close[ticker].iloc[-1]) / total
    results.pairs = correlations({t: known[t] for t in held if results.weights.get(t)}, end=last)
    return results


def _scope_series(
    lots: Sequence[Lot],
    cash: Sequence[Cash],
    account_ids: Sequence[int],
    close: Any,
    adjusted: Any,
) -> tuple[Any, Any, Any, Any] | None:
    tickers = sorted({lot.ticker for lot in lots})
    days = [d.date() for d in close.index]
    shares = pd.DataFrame(0.0, index=close.index, columns=tickers)
    cost = pd.Series(0.0, index=close.index)
    for lot in lots:
        held = pd.Series([lot.held_on(d) for d in days], index=close.index)
        shares[lot.ticker] += held
        cost += held * lot.cost_per_share
    cash_value = pd.Series(
        [sum(cash_on(cash, a, d) for a in account_ids) for d in days], index=close.index
    )
    securities = (shares * close[tickers]).sum(axis=1, min_count=1).fillna(0.0)
    # A day with shares held but no close yet for them has no value: it is left out.
    priced = ~((shares > 0) & close[tickers].isna()).any(axis=1)
    value = (securities + cash_value)[priced]
    if value.empty:
        return None
    growth = adjusted[tickers].pct_change(fill_method=None)
    earned = (shares.shift(1) * close[tickers].shift(1) * growth).sum(axis=1, min_count=1)
    before = (securities + cash_value).shift(1)
    returns = (earned / before)[priced].iloc[1:]
    # Only days after the first with any value count; a zero day before has no return.
    returns = returns[before[priced].iloc[1:] > 0].dropna()
    returns.name = "returns"
    return value, securities[priced], cost[priced], returns


def _metrics(value: Any, securities: Any, cost: Any, returns: Any, bench: Any) -> dict[str, float]:
    """`gain` is the holdings' value against what they cost; cash has no cost and no gain."""
    paid = float(cost.iloc[-1])
    out: dict[str, float] = {
        "value": float(value.iloc[-1]),
        "cash": float(value.iloc[-1] - securities.iloc[-1]),
        "cost": paid,
        "gain": float(securities.iloc[-1]) - paid,
    }
    if paid > 0:
        out["gain_pct"] = out["gain"] / paid
    if len(returns) and len(value) > 1 and returns.index[-1] == value.index[-1]:
        out["day_return"] = float(returns.iloc[-1])
        out["day_change"] = float(returns.iloc[-1] * value.iloc[-2])
    if len(returns) < MIN_RETURNS or float(returns.std()) == 0.0:
        return out
    out["cagr"] = float(_qs(qs.stats.cagr, returns, periods=YEAR_DAYS))
    out["volatility"] = float(_qs(qs.stats.volatility, returns, periods=YEAR_DAYS))
    out["sharpe"] = float(_qs(qs.stats.sharpe, returns, periods=YEAR_DAYS))
    out["sortino"] = float(_qs(qs.stats.sortino, returns, periods=YEAR_DAYS))
    out["max_drawdown"] = float(_qs(qs.stats.max_drawdown, returns))
    out["var_95"] = float(returns.quantile(1 - CONFIDENCE))
    out["cvar_95"] = float(
        _qs(
            qs.stats.conditional_value_at_risk,
            returns,
            confidence=CONFIDENCE,
            method="historical",
        )
    )
    if bench is not None:
        joined = pd.concat([returns, bench.rename("bench")], axis=1, join="inner").dropna()
        if len(joined) >= MIN_RETURNS:
            greeks = _qs(
                qs.stats.greeks, joined["returns"], joined["bench"], periods=float(YEAR_DAYS)
            )
            out["beta"] = float(greeks["beta"])
            out["alpha"] = float(greeks["alpha"])
    return {k: v for k, v in out.items() if math.isfinite(v)}


def mix_risk(
    accounts: Sequence[Account],
    lots: Sequence[Lot],
    cash: Sequence[Cash],
    apys: Mapping[int, Apy],
    prices: Mapping[str, Sequence[Close]],
    *,
    benchmark: str,
    end: date,
) -> dict[str, dict[str, float]]:
    """Risk of today's mix: the shares held at `end`, held fixed, replayed over the past year
    of each ticker's daily closes, with cash as a steady part growing at its stored APY.

    So a new account has risk numbers from its first day. The window is the longest one every
    held ticker has closes for, never padded: when a ticker's closes start later than a year
    ago, the window starts there and `mix_new:TICKER` names it. Each scope gets `mix_days`
    (calendar days in the window), and with enough returns `mix_volatility`,
    `mix_max_drawdown`, `mix_beta`, `mix_var_95` and `mix_var_95_usd`. A scope of cash alone
    does not swing and gets nothing.
    """
    found: dict[str, dict[str, float]] = {}
    scopes = [(TOTAL, [a.id for a in accounts])] + [(a.scope, [a.id]) for a in accounts]
    bench_rows = [c for c in prices.get(benchmark, []) if c.day <= end]
    bench = _returns(_series(bench_rows, adjusted=True)) if bench_rows else None
    for scope, account_ids in scopes:
        shares: dict[str, float] = {}
        for lot in lots:
            if lot.account_id in account_ids:
                held = lot.held_on(end)
                if held > 0:
                    shares[lot.ticker] = shares.get(lot.ticker, 0.0) + held
        if not shares or any(not prices.get(t) for t in shares):
            continue
        metrics = _mix_metrics(
            shares,
            {a: cash_on(cash, a, end) for a in account_ids},
            {a: apys[a].apy for a in account_ids if a in apys},
            prices,
            bench,
            end,
        )
        if metrics:
            found[scope] = metrics
    return found


def _mix_metrics(  # noqa: PLR0917 - one replay's inputs, each a different kind
    shares: Mapping[str, float],
    cash_now: Mapping[int, float],
    apy: Mapping[int, float],
    prices: Mapping[str, Sequence[Close]],
    bench: Any,
    end: date,
) -> dict[str, float]:
    cutoff = pd.Timestamp(date.fromordinal(end.toordinal() - MIX_DAYS))
    adjusted: dict[str, Any] = {}
    scale: dict[str, float] = {}
    for ticker in shares:
        rows = [c for c in prices[ticker] if c.day <= end]
        if not rows:
            return {}
        series = _series(rows, adjusted=True)
        adjusted[ticker] = series[series.index >= cutoff]
        # Adjusted closes carry dividends; scaled so the last day is today's real value.
        last = max(rows, key=lambda c: c.day)
        scale[ticker] = last.close / last.adj_close
    firsts = {t: s.index[0] for t, s in adjusted.items() if len(s)}
    if len(firsts) < len(adjusted):
        return {}
    start = max(firsts.values())
    frame = pd.DataFrame(adjusted)
    frame = frame[frame.index >= start].ffill().dropna()
    if frame.empty:
        return {}
    end_ts = pd.Timestamp(end)
    securities = sum(frame[t] * shares[t] * scale[t] for t in shares)
    years_back = pd.Series([(end_ts - d).days / 365.0 for d in frame.index], index=frame.index)
    steady = pd.Series(0.0, index=frame.index)
    for account, amount in cash_now.items():
        if amount > 0:
            steady += amount * (1 + apy.get(account, 0.0)) ** (-years_back)
    value = securities + steady
    out: dict[str, float] = {"mix_days": float((frame.index[-1] - frame.index[0]).days)}
    if (start - cutoff).days > MIX_SHORT_DAYS:
        newest = max(firsts, key=lambda t: (firsts[t], t))
        out[f"mix_new:{newest}"[:40]] = float(out["mix_days"])
    returns = _returns(value)
    returns.name = "returns"
    if len(returns) < MIN_RETURNS or float(returns.std()) == 0.0:
        return out
    now_value = float(value.iloc[-1])
    out["mix_value"] = now_value
    out["mix_volatility"] = float(_qs(qs.stats.volatility, returns, periods=YEAR_DAYS))
    out["mix_max_drawdown"] = float(_qs(qs.stats.max_drawdown, returns))
    out["mix_var_95"] = float(returns.quantile(1 - CONFIDENCE))
    out["mix_var_95_usd"] = out["mix_var_95"] * now_value
    if bench is not None:
        joined = pd.concat([returns, bench.rename("bench")], axis=1, join="inner").dropna()
        if len(joined) >= MIN_RETURNS:
            greeks = _qs(
                qs.stats.greeks, joined["returns"], joined["bench"], periods=float(YEAR_DAYS)
            )
            out["mix_beta"] = float(greeks["beta"])
    return {k: v for k, v in out.items() if math.isfinite(v)}


def daily_returns(rows: Sequence[Close], *, end: date, days: int = 365) -> Any:
    """One ticker's daily returns, from adjusted closes, over the year to `end`."""
    series = _series([c for c in rows if c.day <= end], adjusted=True)
    cutoff = pd.Timestamp(date.fromordinal(end.toordinal() - days))
    return _returns(series[series.index >= cutoff])


def correlations(
    prices: Mapping[str, Sequence[Close]], *, end: date
) -> dict[tuple[str, str], float]:
    """1-year correlation of daily returns between each pair of tickers, from pandas."""
    if len(prices) < 2:
        return {}
    frame = pd.DataFrame({t: daily_returns(rows, end=end) for t, rows in prices.items()})
    matrix = frame.corr(min_periods=MIN_RETURNS)
    pairs = {}
    names = sorted(prices)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            value = matrix.loc[a, b]
            if pd.notna(value):
                pairs[(a, b)] = float(value)
    return pairs


def correlation_with(portfolio: Any, rows: Sequence[Close], *, end: date) -> float | None:
    """1-year correlation between the portfolio's daily returns and one ticker's."""
    if portfolio is None or len(portfolio) < MIN_RETURNS:
        return None
    mine = portfolio[portfolio.index >= pd.Timestamp(date.fromordinal(end.toordinal() - 365))]
    joined = pd.concat([mine, daily_returns(rows, end=end).rename("other")], axis=1).dropna()
    if len(joined) < MIN_RETURNS:
        return None
    value = joined.iloc[:, 0].corr(joined.iloc[:, 1])
    return float(value) if pd.notna(value) else None


def volatility(rows: Sequence[Close], *, end: date) -> float | None:
    """1-year annualized volatility of one ticker's daily returns, from QuantStats."""
    returns = daily_returns(rows, end=end)
    if len(returns) < MIN_RETURNS:
        return None
    value = float(_qs(qs.stats.volatility, returns, periods=YEAR_DAYS))
    return value if math.isfinite(value) else None


def high_52w(rows: Sequence[Close], *, end: date) -> float | None:
    """The highest stored close in the year to `end`."""
    window = [c.close for c in rows if 0 <= (end - c.day).days <= 365]
    return max(window) if window else None


__all__ = [
    "METRIC_NAMES",
    "TOTAL",
    "Point",
    "Results",
    "compute",
    "correlation_with",
    "correlations",
    "high_52w",
    "mix_risk",
    "volatility",
]
