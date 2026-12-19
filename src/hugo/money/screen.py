"""Starter screening rules, as data the owner can edit, matched by code.

The rules live in `data/money-rules.toml` when the owner made that file, else in the committed
`money/rules.example.toml`; the universe is `money/universe.toml`. Code computes every match
and every fact. The model may only write a one-line reason from those facts (`money-reason`):
every number in its line must appear in a fact, written the same way, and the line may not
advise; a line that fails is retried with its error and then dropped. A match is never advice,
and Hugo cannot trade.
"""

import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from hugo.money import quant
from hugo.money.net import TICKER, Close, Quote

RULES = ("cheap_fund", "diversifier", "quality_on_sale", "steady_dividend", "concentration")
OVERLAP = "overlap"
RULE_TITLES = {
    "cheap_fund": "A low-cost fund in an asset class not held yet",
    "diversifier": "Moves differently from the portfolio",
    "quality_on_sale": "A large company on sale",
    "steady_dividend": "A steady dividend",
    "concentration": "A single stock above your single-stock max",
    OVERLAP: "Two holdings overlap heavily",
}
MAX_PER_RULE = 5
REASON_LIMIT = 160
MIN_HISTORY = 200  # closes needed for a 1-year figure

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_ADVICE = re.compile(
    r"\b(buy|buying|sell|selling|purchase|invest|investing|add|trim|should|recommend\w*|"
    r"guarantee\w*|must)\b",
    re.I,
)


class RulesError(ValueError):
    """The rules or universe file is not usable. The message names the setting."""


@dataclass(frozen=True)
class Rules:
    cheap_fund: Mapping[str, Any]
    diversifier: Mapping[str, Any]
    quality_on_sale: Mapping[str, Any]
    steady_dividend: Mapping[str, Any]
    concentration: Mapping[str, Any]
    source: str  # "yours" or "default"

    def on(self, rule: str) -> bool:
        return bool(getattr(self, rule).get("enabled", True))


@dataclass(frozen=True)
class Universe:
    classes: Mapping[str, str]  # class: its name
    funds: Mapping[str, str]  # ticker: class
    stocks: tuple[str, ...]
    bond_classes: frozenset[str] = frozenset()

    @property
    def tickers(self) -> list[str]:
        return sorted(set(self.funds) | set(self.stocks))


@dataclass(frozen=True)
class Match:
    rule: str
    ticker: str  # a ticker, or "A+B" for an overlap
    facts: dict[str, str] = field(default_factory=dict)  # every value written by code


_LIMITS: Mapping[str, Mapping[str, tuple[float, float]]] = {
    "cheap_fund": {"max_expense_ratio": (0, 5)},
    "diversifier": {"max_correlation": (-1, 1), "max_matches": (1, 20)},
    "quality_on_sale": {
        "min_market_cap": (0, 1e13),
        "min_below_high": (0, 100),
        "min_pe": (-1000, 1000),
        "max_pe": (0, 1000),
    },
    "steady_dividend": {"min_yield": (0, 100), "max_yield": (0, 100)},
    "concentration": {},
}
_FLAGS = {"enabled", "below_benchmark_volatility", "overlap"}


def load_rules(path: Path, example: Path) -> Rules:
    source = "yours" if path.exists() else "default"
    raw = _toml(path if path.exists() else example)
    unknown = set(raw) - set(RULES)
    if unknown:
        raise RulesError(f"unknown rule(s): {', '.join(sorted(unknown))}")
    sections: dict[str, Mapping[str, Any]] = {}
    for rule in RULES:
        section = raw.get(rule, {"enabled": False})
        if not isinstance(section, dict):
            raise RulesError(f"[{rule}] must be a table")
        for key, value in section.items():
            if key in _FLAGS:
                if not isinstance(value, bool):
                    raise RulesError(f"{rule}.{key} must be true or false")
                continue
            low, high = _LIMITS[rule].get(key, (None, None))
            if low is None or high is None:
                raise RulesError(f"{rule}.{key} is not a setting")
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise RulesError(f"{rule}.{key} must be a number")
            if not low <= value <= high:
                raise RulesError(f"{rule}.{key} must be {low:g} to {high:g}")
        sections[rule] = section
    return Rules(source=source, **sections)


def load_universe(path: Path) -> Universe:
    raw = _toml(path)
    classes = raw.get("classes", {})
    funds = raw.get("funds", {})
    stocks = raw.get("stocks", {}).get("tickers", [])
    bonds = raw.get("bonds", {}).get("classes", [])
    if not isinstance(bonds, list) or any(b not in classes for b in bonds):
        raise RulesError("[bonds] classes must name classes from [classes]")
    if not all(isinstance(v, str) for v in classes.values()):
        raise RulesError("each [classes] entry is a name")
    for ticker, kind in funds.items():
        if TICKER.fullmatch(ticker) is None or kind not in classes:
            raise RulesError(f"[funds] {ticker} needs a ticker and a class from [classes]")
    for ticker in stocks:
        if not isinstance(ticker, str) or TICKER.fullmatch(ticker) is None:
            raise RulesError(f"[stocks] {ticker!r} is not a ticker")
    return Universe(
        classes=dict(classes),
        funds=dict(funds),
        stocks=tuple(stocks),
        bond_classes=frozenset(bonds),
    )


def _toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as exc:
        raise RulesError(f"cannot read {path.name}: {exc.strerror}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RulesError(f"{path.name} is not valid TOML: {exc}") from exc


# --- matching --------------------------------------------------------------------------------


def pct(value: float, places: int = 1) -> str:
    return f"{value:.{places}f}%"


def money_short(value: float) -> str:
    if value >= 1e12:
        return f"${value / 1e12:.1f} trillion"
    return f"${value / 1e9:.0f} billion"


@dataclass(frozen=True)
class ScreenInput:
    universe: Universe
    rules: Rules
    held: Sequence[str]  # tickers held now
    weights: Mapping[str, float]  # ticker: share of the portfolio, cash included, 0 to 1
    closes: Mapping[str, Sequence[Close]]
    quotes: Mapping[str, Quote]
    portfolio: Any  # the total's daily returns, a pandas Series, or None
    benchmark: str
    today: date
    single_stock_max: float  # percent of invested value, the owner's [money] setting


def screen(data: ScreenInput) -> list[Match]:
    """Every match, at most `MAX_PER_RULE` per rule, strongest first."""
    rules, held = data.rules, set(data.held)
    vols = {
        t: quant.volatility(rows, end=data.today)
        for t, rows in data.closes.items()
        if len(rows) >= MIN_HISTORY
    }
    bench_vol = vols.get(data.benchmark)
    candidates = [t for t in data.universe.tickers if t not in held]
    found: list[Match] = []
    if rules.on("cheap_fund"):
        found += _cheap_funds(data, candidates)
    if rules.on("diversifier"):
        found += _diversifiers(data, candidates)
    if rules.on("quality_on_sale"):
        found += _on_sale(data, candidates, vols, bench_vol)
    if rules.on("steady_dividend"):
        found += _dividends(data, candidates, vols, bench_vol)
    if rules.on("concentration"):
        found += _concentration(data)
    return found


def _cheap_funds(data: ScreenInput, candidates: Sequence[str]) -> list[Match]:
    limit = float(data.rules.cheap_fund.get("max_expense_ratio", 0.10))
    funds = data.universe.funds
    held_classes = {funds[t] for t in data.held if t in funds}
    best: dict[str, tuple[float, str]] = {}  # the cheapest fund in each class not held
    for ticker in candidates:
        kind = funds.get(ticker)
        quote = data.quotes.get(ticker)
        if kind is None or kind in held_classes or quote is None:
            continue
        ratio = quote.expense_ratio
        if ratio is None or ratio > limit:
            continue
        if kind not in best or (ratio, ticker) < best[kind]:
            best[kind] = (ratio, ticker)
    ranked = sorted(best.items(), key=lambda item: (item[1][0], item[1][1]))
    return [
        Match(
            "cheap_fund",
            ticker,
            {
                "expense ratio": pct(ratio, 2),
                "asset class": data.universe.classes[kind],
                "limit": pct(limit, 2),
            },
        )
        for kind, (ratio, ticker) in ranked[:MAX_PER_RULE]
    ]


def _diversifiers(data: ScreenInput, candidates: Sequence[str]) -> list[Match]:
    limit = float(data.rules.diversifier.get("max_correlation", 0.5))
    count = int(data.rules.diversifier.get("max_matches", MAX_PER_RULE))
    scored = []
    for ticker in candidates:
        rows = data.closes.get(ticker, ())
        if len(rows) < MIN_HISTORY:
            continue
        value = quant.correlation_with(data.portfolio, rows, end=data.today)
        if value is not None and value < limit:
            scored.append((value, ticker))
    scored.sort()
    return [
        Match(
            "diversifier",
            ticker,
            {
                "correlation with the portfolio": f"{value:.2f}",
                "limit": f"{limit:.2f}",
                "window": "1 year of daily returns",
            },
        )
        for value, ticker in scored[: min(count, MAX_PER_RULE)]
    ]


def _on_sale(
    data: ScreenInput,
    candidates: Sequence[str],
    vols: Mapping[str, float | None],
    bench_vol: float | None,
) -> list[Match]:
    rule = data.rules.quality_on_sale
    steady = bool(rule.get("below_benchmark_volatility", True))
    if steady and bench_vol is None:
        return []
    stocks = set(data.universe.stocks)
    found = []
    for ticker in candidates:
        quote, rows = data.quotes.get(ticker), data.closes.get(ticker, ())
        if ticker not in stocks or quote is None or len(rows) < MIN_HISTORY:
            continue
        cap, pe, vol = quote.market_cap, quote.pe, vols.get(ticker)
        high = quant.high_52w(rows, end=data.today)
        if cap is None or pe is None or high is None or vol is None:
            continue
        below = (1 - rows[-1].close / high) * 100
        if not (
            cap > float(rule.get("min_market_cap", 1e10))
            and below >= float(rule.get("min_below_high", 20))
            and float(rule.get("min_pe", 0)) < pe <= float(rule.get("max_pe", 30))
            and (not steady or (bench_vol is not None and vol < bench_vol))
        ):
            continue
        facts = {
            "market cap": money_short(cap),
            "below the 52-week high": pct(below),
            "P/E": f"{pe:.1f}",
            "1-year volatility": pct(vol * 100),
        }
        if bench_vol is not None:
            facts[f"{data.benchmark} 1-year volatility"] = pct(bench_vol * 100)
        found.append((below, ticker, facts))
    found.sort(key=lambda item: (-item[0], item[1]))
    return [Match("quality_on_sale", t, f) for _, t, f in found[:MAX_PER_RULE]]


def _dividends(
    data: ScreenInput,
    candidates: Sequence[str],
    vols: Mapping[str, float | None],
    bench_vol: float | None,
) -> list[Match]:
    rule = data.rules.steady_dividend
    steady = bool(rule.get("below_benchmark_volatility", True))
    if steady and bench_vol is None:
        return []
    low, high = float(rule.get("min_yield", 2)), float(rule.get("max_yield", 6))
    found = []
    bonds = data.universe.bond_classes
    for ticker in candidates:
        quote, vol = data.quotes.get(ticker), vols.get(ticker)
        if data.universe.funds.get(ticker) in bonds:
            continue
        if quote is None or quote.dividend_yield is None or vol is None:
            continue
        if not low <= quote.dividend_yield <= high:
            continue
        if steady and bench_vol is not None and vol >= bench_vol:
            continue
        facts = {
            "dividend yield": pct(quote.dividend_yield, 2),
            "1-year volatility": pct(vol * 100),
        }
        if bench_vol is not None:
            facts[f"{data.benchmark} 1-year volatility"] = pct(bench_vol * 100)
        found.append((vol, ticker, facts))
    found.sort(key=lambda item: (item[0], item[1]))
    return [Match("steady_dividend", t, f) for _, t, f in found[:MAX_PER_RULE]]


def _concentration(data: ScreenInput) -> list[Match]:
    """A single stock over the owner's single-stock max, as a share of invested value (the
    base of the Money tab's targets), and funds of one overlap group held twice. A fund the
    universe lists is a core fund and is never flagged for its size."""
    rule = data.rules.concentration
    limit = float(data.single_stock_max)
    invested = sum(data.weights.values())
    shares = (
        {t: w / invested for t, w in data.weights.items() if t not in data.universe.funds}
        if invested > 0
        else {}
    )
    found = [
        Match(
            "concentration",
            ticker,
            {"share of invested value": pct(share * 100), "single-stock max": pct(limit, 0)},
        )
        for ticker, share in sorted(shares.items(), key=lambda item: (-item[1], item[0]))
        if share * 100 > limit
    ]
    if bool(rule.get("overlap", True)):
        funds = data.universe.funds
        by_class: dict[str, list[str]] = {}
        for ticker in sorted(data.held):
            if ticker in funds:
                by_class.setdefault(funds[ticker], []).append(ticker)
        for kind, tickers in sorted(by_class.items()):
            if len(tickers) > 1:
                found.append(
                    Match(
                        OVERLAP,
                        "+".join(tickers[:4]),
                        {"overlap group": data.universe.classes[kind]},
                    )
                )
    return found[: MAX_PER_RULE * 2]


# --- the model's one line ------------------------------------------------------------------


def reason_input(match: Match, name: str) -> dict[str, Any]:
    return {
        "rule": RULE_TITLES[match.rule],
        "ticker": match.ticker,
        "name": name,
        "facts": dict(match.facts),
    }


def reason_problems(match: Match, reason: str) -> list[str]:
    """Why a reason line may not be shown: a number not in the facts, advice, or its shape."""
    problems = []
    allowed = {n for pair in match.facts.items() for text in pair for n in _NUMBER.findall(text)}
    allowed |= set(_NUMBER.findall(match.ticker))
    stray = [n for n in _NUMBER.findall(reason) if n not in allowed]
    if stray:
        problems.append(
            f"the numbers {', '.join(stray)} are not in the facts; use only the facts' numbers, "
            "written exactly as they are, or none"
        )
    advice = _ADVICE.findall(reason)
    if advice:
        problems.append(f"do not advise (found: {', '.join(sorted(set(advice)))}); describe")
    if "\n" in reason or len(reason) > REASON_LIMIT:
        problems.append(f"write one line under {REASON_LIMIT} characters")
    return problems


def reason_check(match: Match) -> Any:
    def check(output: Mapping[str, Any]) -> list[str]:
        return reason_problems(match, str(output.get("reason", "")))

    return check


__all__ = [
    "OVERLAP",
    "RULES",
    "RULE_TITLES",
    "Match",
    "Rules",
    "RulesError",
    "ScreenInput",
    "Universe",
    "load_rules",
    "load_universe",
    "reason_check",
    "reason_input",
    "reason_problems",
    "screen",
]
