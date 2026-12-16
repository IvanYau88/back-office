"""Headlines from free RSS feeds: Yahoo Finance's feed for each held ticker, and a few fixed
market feeds, all fetched through `hugo.money.net`.

A headline is stored and shown exactly as published: its title, its link, and the feed's name.
A link that is not http or https, and a feed with a DOCTYPE or an entity, are refused. The model
only sorts a headline (`money-headline`): which holding it is about, or the market, or other,
and whether it matters, from an enum code builds of the held tickers. The headline is untrusted
data inside the model's data boundary, and nothing the model says is shown as text.
"""

import dataclasses
import functools
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso
from hugo.model.client import DecisionStatus, ModelClient
from hugo.money.net import MARKET_FEEDS, FetchError, FetchPolicyError, describe
from hugo.skills.loader import Skill

HEADLINE_SKILL = "money-headline"
MARKET = "market"
OTHER = "other"
YAHOO = "Yahoo Finance"
MAX_TITLE = 300
MAX_LINK = 500
KEEP_DAYS = 3  # a headline older than this is not stored
CLASSIFY_LIMIT = 30  # headlines sorted by the model in one run
_SPACE = re.compile(r"\s+")
_FORBIDDEN = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.I)


@dataclass(frozen=True)
class Headline:
    title: str
    link: str
    source: str
    feed: str  # a ticker, or "market"
    published_at: datetime | None


def parse_feed(raw: bytes, *, source: str, feed: str) -> list[Headline]:
    """The items of one RSS feed. A feed with a DOCTYPE or an entity is refused whole."""
    if _FORBIDDEN.search(raw):
        raise FetchError(f"{source}: the feed declares a DOCTYPE or an entity")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise FetchError(f"{source}: the feed is not valid XML") from exc
    found = []
    for item in root.iter("item"):
        title = _SPACE.sub(" ", (item.findtext("title") or "")).strip()
        link = (item.findtext("link") or "").strip()
        if not title or len(title) > MAX_TITLE or not _link_ok(link):
            continue
        found.append(
            Headline(
                title=title,
                link=link,
                source=source,
                feed=feed,
                published_at=_when(item.findtext("pubDate")),
            )
        )
    return found


def _link_ok(link: str) -> bool:
    return (
        8 <= len(link) <= MAX_LINK
        and link.startswith(("https://", "http://"))
        and not any(c.isspace() or ord(c) < 32 for c in link)
    )


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        when = parsedate_to_datetime(text.strip())
    except TypeError, ValueError, IndexError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


@dataclass
class NewsReport:
    stored: int = 0
    failed: dict[str, str] = dataclasses.field(default_factory=dict)


def fetch_news(
    brain: Brain,
    run: Run,
    *,
    tickers: Sequence[str],
    ticker_feed: Callable[[str], bytes],
    market_feed: Callable[[str], bytes],
    now: datetime,
) -> NewsReport:
    """Fetch every feed once and store the headlines not seen before. A feed that fails is
    noted and skipped; it never stops the others."""
    report = NewsReport()
    jobs: list[tuple[str, str, Callable[[], bytes]]] = [
        (YAHOO, t, functools.partial(ticker_feed, t)) for t in tickers
    ]
    jobs += [(name, MARKET, functools.partial(market_feed, name)) for name in MARKET_FEEDS]
    cutoff = now - timedelta(days=KEEP_DAYS)
    for source, feed, fetch in jobs:
        try:
            items = parse_feed(fetch(), source=source, feed=feed)
        except (FetchError, FetchPolicyError) as exc:
            report.failed[f"{source}:{feed}"] = describe(exc)
            continue
        fresh = [h for h in items if h.published_at is None or h.published_at >= cutoff]
        report.stored += store_headlines(brain, run, fresh, now=now)
    brain.log(
        run,
        LogKind.OUTCOME,
        Actor.CODE,
        item_ref="money:news",
        data={"stored": report.stored, "failed": sorted(report.failed)[:20]},
    )
    return report


def store_headlines(brain: Brain, run: Run, items: Sequence[Headline], *, now: datetime) -> int:
    stored = 0
    with brain.transaction():
        for item in items:
            cursor = brain.conn.execute(
                "INSERT INTO money_headlines (link, title, source, feed, published_at, "
                "fetched_at, run_id) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (link) DO NOTHING",
                (
                    item.link,
                    item.title,
                    item.source,
                    item.feed,
                    item.published_at.strftime("%Y-%m-%dT%H:%M:%SZ") if item.published_at else None,
                    now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    run.id,
                ),
            )
            stored += cursor.rowcount
    return stored


# --- sorting by the model --------------------------------------------------------------------


def headline_skill(skill: Skill, tickers: Sequence[str]) -> Skill:
    """`skill` with an enum of exactly the answers a headline may get."""
    schema: Mapping[str, Any] = {
        "type": "object",
        "properties": {
            "about": {"enum": [*tickers, MARKET, OTHER]},
            "matters": {"enum": ["yes", "no"]},
        },
        "required": ["about", "matters"],
        "additionalProperties": False,
    }
    return dataclasses.replace(skill, output_schema=schema)


def classify(
    brain: Brain,
    run: Run,
    model: ModelClient,
    skill: Skill,
    *,
    holdings: Mapping[str, str],  # ticker: its name, from quotes
    now: datetime,
) -> int:
    """Sort the newest unsorted headlines. Returns how many were sorted; one the model could
    not answer stays unsorted and is tried again on the next run."""
    cutoff = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = brain.conn.execute(
        "SELECT id, title FROM money_headlines WHERE about IS NULL "
        "AND coalesce(published_at, fetched_at) >= ? "
        "ORDER BY coalesce(published_at, fetched_at) DESC LIMIT ?",
        (cutoff, CLASSIFY_LIMIT),
    ).fetchall()
    tickers = sorted(holdings)
    sized = headline_skill(skill, tickers)
    listed = [{"ticker": t, "name": holdings[t] or t} for t in tickers]
    sorted_n = 0
    for row in rows:
        decision = model.decide(
            run,
            sized,
            {"holdings": listed, "headline": row["title"]},
            item_ref=f"money:headline:{row['id']}",
        )
        if decision.status is not DecisionStatus.OK or decision.output is None:
            if decision.status is DecisionStatus.MODEL_ERROR:
                break  # the model is down: the rest wait for the next run
            continue
        about = str(decision.output["about"])
        matters = decision.output["matters"] == "yes"
        brain.conn.execute(
            "UPDATE money_headlines SET about = ?, matters = ? WHERE id = ? AND about IS NULL",
            (about, int(matters), row["id"]),
        )
        sorted_n += 1
    brain.log(
        run,
        LogKind.DECISION,
        Actor.HUGO,
        item_ref="money:headlines",
        data={"sorted": sorted_n, "asked": len(rows), "at": now_iso()},
    )
    return sorted_n


__all__ = ["HEADLINE_SKILL", "MARKET", "Headline", "classify", "fetch_news", "parse_feed"]
