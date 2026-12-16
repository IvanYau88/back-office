"""The only code that fetches market data and news: daily closes and quotes from Yahoo Finance
through yfinance, and public RSS headlines.

Every request goes through `GuardedSession`, which runs `check_request` first: GET only, over
HTTPS, to a host on `ALLOWED_HOSTS`, on a known path, with only known query keys, and with no
body. The only values that come from Hugo are ticker symbols, and each one must be a ticker the
caller named; everything else is a fixed parameter of Yahoo's API or Yahoo's own cookie token.
No share count, cost, account, or name ever leaves this machine. Redirects are never followed,
so a server cannot send a request on to another host.

yfinance is used for what it is good at, getting and refreshing Yahoo's cookie and token, and
its JSON is parsed here into plain values; nothing else in Hugo imports yfinance or curl_cffi.
A failed fetch raises `FetchError`; the caller never guesses a price.
"""

import math
import re
import threading
import urllib.parse
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from curl_cffi import requests as curl_requests

YAHOO_COOKIE_HOST = "fc.yahoo.com"
YAHOO_API_HOSTS = frozenset({"query1.finance.yahoo.com", "query2.finance.yahoo.com"})
YAHOO_FEED_HOST = "feeds.finance.yahoo.com"

# Market-wide headline feeds: a name shown on the board, and the feed's fixed address.
MARKET_FEEDS: Mapping[str, str] = {
    "CNBC": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
}
_MARKET_FEED_PATHS = {
    (urllib.parse.urlsplit(url).hostname or "", urllib.parse.urlsplit(url).path)
    for url in MARKET_FEEDS.values()
}

ALLOWED_HOSTS = frozenset(
    {YAHOO_COOKIE_HOST, *YAHOO_API_HOSTS, YAHOO_FEED_HOST}
    | {host for host, _ in _MARKET_FEED_PATHS}
)

TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,9}")
_TICKER_PATHS = (
    re.compile(r"/v8/finance/chart/(?P<ticker>[^/]+)"),
    re.compile(r"/v7/finance/quote"),
    re.compile(r"/v1/test/getcrumb"),
)
# Query keys yfinance and Hugo send, and what each may hold. `symbols` and `s` carry tickers.
_FIXED_VALUES: Mapping[str, re.Pattern[str]] = {
    "interval": re.compile(r"1d"),
    "range": re.compile(r"(1|5)d|(1|3|6)mo|(1|2|5|10)y|max"),
    "period1": re.compile(r"-?\d{1,12}"),
    "period2": re.compile(r"\d{1,12}"),
    "events": re.compile(r"[a-zA-Z,|]{0,40}"),
    "includePrePost": re.compile(r"(?i)false|true"),
    "includeAdjustedClose": re.compile(r"(?i)false|true"),
    "formatted": re.compile(r"(?i)false|true"),
    "lang": re.compile(r"en-US"),
    "region": re.compile(r"US"),
    "corsDomain": re.compile(r"finance\.yahoo\.com"),
    "crumb": re.compile(r"[A-Za-z0-9./_\-]{1,40}"),  # Yahoo's own token, from getcrumb
}
_TICKER_KEYS = frozenset({"symbols", "s"})

MAX_BODY = 4 * 1024 * 1024
TIMEOUT_S = 20.0
QUOTE_BATCH = 40


class FetchPolicyError(Exception):
    """A request was refused by Hugo's fetch policy before anything was sent."""


class FetchError(Exception):
    """A fetch did not give usable data. The message is short and holds no owner data."""


def check_request(
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None,
    body: object,
    tickers: frozenset[str],
) -> None:
    """Refuse anything but a GET to an allowed host and path that sends only `tickers`."""
    if method.upper() != "GET":
        raise FetchPolicyError(f"only GET is allowed, not {method}")
    if body not in (None, b"", ""):
        raise FetchPolicyError("a request may not carry a body")
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or parts.username or parts.password or parts.fragment:
        raise FetchPolicyError("only plain https addresses are allowed")
    if parts.port not in (None, 443):
        raise FetchPolicyError("only port 443 is allowed")
    if host not in ALLOWED_HOSTS:
        raise FetchPolicyError(f"{host!r} is not on the fetch allow-list")
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True) + _pairs(params)
    _check_path(host, parts.path, query, tickers)


def _check_path(
    host: str, path: str, query: list[tuple[str, str]], tickers: frozenset[str]
) -> None:
    if host == YAHOO_COOKIE_HOST:
        if path not in ("", "/") or query:
            raise FetchPolicyError("the cookie request takes no path or query")
        return
    if (host, path) in _MARKET_FEED_PATHS:
        if query:
            raise FetchPolicyError("a market feed takes no query")
        return
    if host == YAHOO_FEED_HOST:
        if path != "/rss/2.0/headline":
            raise FetchPolicyError("not a known feed path")
        _check_query(query, tickers, required=("s",))
        return
    for pattern in _TICKER_PATHS:
        match = pattern.fullmatch(path)
        if match is None:
            continue
        if "ticker" in match.groupdict():
            _check_ticker(urllib.parse.unquote(match.group("ticker")), tickers)
        _check_query(query, tickers)
        return
    raise FetchPolicyError("not a known Yahoo Finance path")


def _pairs(params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None) -> list[tuple[str, str]]:
    if not params:
        return []
    items = params.items() if isinstance(params, Mapping) else params
    return [(str(key), str(value)) for key, value in items]


def _check_query(
    query: Iterable[tuple[str, str]], tickers: frozenset[str], *, required: Sequence[str] = ()
) -> None:
    keys = set()
    for key, value in query:
        keys.add(key)
        if key in _TICKER_KEYS:
            for symbol in value.split(","):
                _check_ticker(symbol, tickers)
            continue
        allowed = _FIXED_VALUES.get(key)
        if allowed is None:
            raise FetchPolicyError(f"the query key {key!r} is not allowed")
        if allowed.fullmatch(value) is None:
            raise FetchPolicyError(f"the query value for {key!r} is not allowed")
    missing = [key for key in required if key not in keys]
    if missing:
        raise FetchPolicyError(f"the request needs {', '.join(missing)}")


def _check_ticker(symbol: str, tickers: frozenset[str]) -> None:
    if TICKER.fullmatch(symbol) is None or symbol not in tickers:
        raise FetchPolicyError("a request may send only the tickers it was asked for")


class GuardedSession(curl_requests.Session):
    """A curl_cffi session that checks every request with `check_request` and never follows a
    redirect. `tickers` are the only symbols it may send."""

    def __init__(self, tickers: Iterable[str]) -> None:
        super().__init__(impersonate="chrome", timeout=TIMEOUT_S)
        self.tickers = frozenset(tickers)
        for symbol in self.tickers:
            if TICKER.fullmatch(symbol) is None:
                raise FetchPolicyError(f"{symbol!r} is not a ticker")

    def request(self, method: Any, url: str, **kwargs: Any) -> Any:  # type: ignore[override]
        check_request(
            str(method),
            url,
            params=kwargs.get("params"),
            body=kwargs.get("data") or kwargs.get("json") or kwargs.get("files"),
            tickers=self.tickers,
        )
        kwargs["allow_redirects"] = False
        return super().request(method, url, **kwargs)


# --- Yahoo Finance through yfinance ------------------------------------------------------------

_YF_LOCK = threading.Lock()  # yfinance keeps one shared session and cookie for the process


@contextmanager
def _yahoo(tickers: Iterable[str], cache_dir: Path) -> Iterator[Any]:
    """yfinance's data client on a guarded session, with its caches under `cache_dir`."""
    import yfinance  # noqa: PLC0415 - imported only where a fetch happens
    from yfinance.data import YfData  # noqa: PLC0415

    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _YF_LOCK:
        yfinance.set_tz_cache_location(str(cache_dir))
        session = GuardedSession(tickers)
        try:
            yield YfData(session=session)
        finally:
            session.close()


@dataclass(frozen=True)
class Close:
    day: date
    close: float
    adj_close: float


@dataclass(frozen=True)
class Quote:
    """What the screen reads from a Yahoo quote. Percentages are in percent (0.05 is 0.05%)."""

    ticker: str
    quote_type: str
    name: str
    market_cap: float | None
    pe: float | None
    dividend_yield: float | None
    expense_ratio: float | None
    high_52w: float | None


def fetch_closes(ticker: str, start: date, *, cache_dir: Path, today: date) -> list[Close]:
    """Daily closes for `ticker` from `start` to `today`, oldest first."""
    period1 = int(datetime(start.year, start.month, start.day, tzinfo=UTC).timestamp())
    period2 = int(datetime(today.year, today.month, today.day, tzinfo=UTC).timestamp()) + 86_400
    params = {
        "period1": str(period1),
        "period2": str(period2),
        "interval": "1d",
        "events": "div,splits",
        "includeAdjustedClose": "true",
    }
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
    with _yahoo([ticker], cache_dir) as data:
        try:
            raw = data.get_raw_json(url, params=params, timeout=TIMEOUT_S)
        except Exception as exc:
            raise FetchError(f"{ticker}: {type(exc).__name__}") from exc
    return parse_chart(ticker, raw)


def parse_chart(ticker: str, raw: object) -> list[Close]:
    """The closes in one chart answer. Rows with a missing or non-positive close are left out,
    never filled in."""
    try:
        result = raw["chart"]["result"][0]  # type: ignore[index]
        stamps = result.get("timestamp") or []
        close = result["indicators"]["quote"][0]["close"]
        adjusted = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose") or close
        zone_name = str(result.get("meta", {}).get("exchangeTimezoneName") or "America/New_York")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise FetchError(f"{ticker}: no chart in the answer") from exc
    try:
        zone = ZoneInfo(zone_name)
    except ZoneInfoNotFoundError, ValueError:
        zone = ZoneInfo("America/New_York")
    closes: dict[date, Close] = {}
    for stamp, value, adj in zip(stamps, close, adjusted, strict=False):
        if not _positive(value) or not _positive(adj) or not isinstance(stamp, int):
            continue
        day = datetime.fromtimestamp(stamp, zone).date()
        closes[day] = Close(day, float(value), float(adj))
    return [closes[day] for day in sorted(closes)]


def fetch_quotes(tickers: Sequence[str], *, cache_dir: Path) -> dict[str, Quote]:
    """Quotes for `tickers`, in batches. A ticker Yahoo does not know is left out."""
    quotes: dict[str, Quote] = {}
    with _yahoo(tickers, cache_dir) as data:
        for start in range(0, len(tickers), QUOTE_BATCH):
            batch = tickers[start : start + QUOTE_BATCH]
            params = {"symbols": ",".join(batch), "formatted": "false", "lang": "en-US"}
            try:
                raw = data.get_raw_json(
                    "https://query1.finance.yahoo.com/v7/finance/quote",
                    params={**params, "region": "US"},
                    timeout=TIMEOUT_S,
                )
            except Exception as exc:
                raise FetchError(f"quotes: {type(exc).__name__}") from exc
            quotes.update(parse_quotes(raw, frozenset(batch)))
    return quotes


def parse_quotes(raw: object, asked: frozenset[str]) -> dict[str, Quote]:
    try:
        rows = raw["quoteResponse"]["result"]  # type: ignore[index]
    except (KeyError, TypeError) as exc:
        raise FetchError("quotes: no quotes in the answer") from exc
    quotes = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("symbol") not in asked:
            continue
        ticker = str(row["symbol"])
        quotes[ticker] = Quote(
            ticker=ticker,
            quote_type=str(row.get("quoteType") or "")[:20],
            name=_name(row.get("longName") or row.get("shortName")),
            market_cap=_number(row.get("marketCap")),
            pe=_number(row.get("trailingPE")),
            dividend_yield=_number(row.get("dividendYield")),
            expense_ratio=_number(row.get("netExpenseRatio")),
            high_52w=_number(row.get("fiftyTwoWeekHigh")),
        )
    return quotes


def _name(value: object) -> str:
    text = " ".join(str(value or "").split())
    return text[:120]


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _positive(value: object) -> bool:
    number = _number(value)
    return number is not None and number > 0


# --- RSS headlines ---------------------------------------------------------------------------


def fetch_ticker_feed(ticker: str) -> bytes:
    """Yahoo Finance's public headline feed for one ticker."""
    params = {"s": ticker, "region": "US", "lang": "en-US"}
    return _fetch_feed(f"https://{YAHOO_FEED_HOST}/rss/2.0/headline", params, [ticker])


def fetch_market_feed(name: str) -> bytes:
    """One of the fixed market-wide feeds in `MARKET_FEEDS`."""
    return _fetch_feed(MARKET_FEEDS[name], None, [])


def _fetch_feed(url: str, params: Mapping[str, str] | None, tickers: Sequence[str]) -> bytes:
    session = GuardedSession(tickers)
    try:
        response = session.get(url, params=dict(params) if params else None)
    except FetchPolicyError:
        raise
    except Exception as exc:
        raise FetchError(f"feed: {type(exc).__name__}") from exc
    finally:
        session.close()
    status = int(getattr(response, "status_code", 0))
    if status != 200:
        raise FetchError(f"feed: http {status}")
    content = bytes(response.content)
    if len(content) > MAX_BODY:
        raise FetchError("feed: the answer is too large")
    return content


def describe(exc: BaseException) -> str:
    """A short reason for a failed fetch, for the log and the board."""
    text = str(exc) if isinstance(exc, FetchError | FetchPolicyError) else type(exc).__name__
    return text[:200]


__all__ = [
    "ALLOWED_HOSTS",
    "MARKET_FEEDS",
    "Close",
    "FetchError",
    "FetchPolicyError",
    "GuardedSession",
    "Quote",
    "check_request",
    "describe",
    "fetch_closes",
    "fetch_market_feed",
    "fetch_quotes",
    "fetch_ticker_feed",
]
