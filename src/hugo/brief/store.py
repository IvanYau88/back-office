"""What the morning brief says, gathered by code from `state.db`, and the table that keeps it.

`gather` reads the night's important mail, what waits on the owner, the job steps coming up,
and the newest close, and `save` keeps one snapshot a day, so the card and its opening line
always agree. `figures` is all the model ever sees of it: counts and percentages, never a
sender, a subject, or a dollar amount. This is the board's side: it never imports the model.

An email is "overnight" by when Hugo first logged it, never by its own Date header, which its
sender writes, or by the ledger's `updated_at`, which every nightly sort rewrites.
"""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from hugo.board.views import RESCUED, Hub, hub, sender_parts
from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.money.view import HeadlineRow, percent
from hugo.runtime.clock import iso

EVENING = time(17, 0)  # the brief covers mail since this local time the day before
NEXT_DAYS = 7  # job steps due within this many days are named


@dataclass(frozen=True)
class BriefMail:
    id: int  # the email's ledger id
    at: str  # when Hugo first saw it
    sender: str
    sender_name: str
    subject: str
    excerpt: str
    undecided: bool  # Hugo could not label it, so the owner should look


@dataclass(frozen=True)
class BriefStep:
    company: str
    due: str
    interview: bool


@dataclass(frozen=True)
class MorningBrief:
    day: str  # the owner's calendar day it is for
    since: str  # mail first seen from here on counts as overnight
    sorted_ok: bool  # the night's sort finished before this was written
    mail: list[BriefMail] = field(default_factory=list)
    other_mail: int = 0  # emails first seen overnight that are not in `mail`
    rescues: int = 0
    moves: int = 0
    to_label: int = 0
    stuck: int = 0
    steps: list[BriefStep] = field(default_factory=list)
    close_day: str | None = None
    value: float | None = None
    day_change: float | None = None
    day_return: float | None = None
    prices_stale: bool = False
    news: list[HeadlineRow] = field(default_factory=list)
    matches: list[str] = field(default_factory=list)  # tickers the screen newly found
    opening: str = ""
    written_by: str = "code"  # model, when its opening passed every check
    created_at: str = ""

    @property
    def important(self) -> int:
        return sum(1 for m in self.mail if not m.undecided)

    @property
    def undecided(self) -> int:
        return sum(1 for m in self.mail if m.undecided)


def gather(brain: Brain, config: AppConfig, *, now: datetime) -> MorningBrief:
    zone = config.runtime.zone
    today = now.astimezone(zone).date()
    since = datetime.combine(today - timedelta(days=1), EVENING, zone).astimezone(UTC)
    data = hub(
        brain,
        zone=zone,
        now=now,
        quiet_days=config.jobs.quiet_days,
        money_settings=config.money,
    )
    mail, others = _overnight(brain, since)
    kinds = [d.kind if d.target != RESCUED else "rescue" for d in data.decisions]
    money = data.money.brief
    return MorningBrief(
        day=today.isoformat(),
        since=iso(since),
        sorted_ok=_sorted_tonight(brain, today, zone),
        mail=mail,
        other_mail=others,
        rescues=kinds.count("rescue"),
        moves=kinds.count("move"),
        to_label=kinds.count("label"),
        stuck=kinds.count("stuck"),
        steps=_steps(data),
        close_day=None if money is None else money.day,
        value=None if money is None else money.value,
        day_change=None if money is None else money.day_change,
        day_return=None if money is None else money.day_return,
        prices_stale=data.money.stale,
        news=[] if money is None else money.headlines,
        matches=[] if money is None else sorted({m.ticker for m in money.new_matches}),
    )


def _overnight(brain: Brain, since: datetime) -> tuple[list[BriefMail], int]:
    """The emails first seen since `since` that matter, newest first, and how many others came.
    The owner's own label, where they gave one, wins over Hugo's."""
    rows = brain.conn.execute(
        "SELECT * FROM (SELECT m.*, "
        "(SELECT min(l.at) FROM raw_log l WHERE l.item_ref = "
        "'yahoo:' || m.folder || ':' || m.uidvalidity || ':' || m.uid) AS first_seen, "
        "(SELECT c.label FROM corrections c WHERE c.source = 'owner' AND c.folder = m.folder "
        "AND c.uidvalidity = m.uidvalidity AND c.uid = m.uid ORDER BY c.id DESC LIMIT 1) "
        "AS owner_label FROM messages m WHERE m.account = ?) "
        "WHERE first_seen >= ? ORDER BY first_seen DESC, id DESC",
        (ACCOUNT, iso(since)),
    ).fetchall()
    found: list[BriefMail] = []
    seen: set[str] = set()
    others = 0
    for row in rows:
        if row["message_id"] and row["message_id"] in seen:
            continue  # the same email in a second folder
        seen.add(row["message_id"])
        undecided = row["owner_label"] is None and row["status"] != "labelled"
        if not undecided and (row["owner_label"] or row["label"]) != "important":
            others += 1
            continue
        name, address = sender_parts(row["sender_name"], row["sender"])
        found.append(
            BriefMail(
                id=row["id"],
                at=row["first_seen"],
                sender=address,
                sender_name=name,
                subject=row["subject"],
                excerpt=row["excerpt"] or "",
                undecided=undecided,
            )
        )
    return sorted(found, key=lambda m: m.undecided), others


def _sorted_tonight(brain: Brain, today: date, zone: ZoneInfo) -> bool:
    midnight = datetime.combine(today, time(0), zone)
    row = brain.conn.execute(
        "SELECT 1 FROM events WHERE kind = 'triage_nightly' AND status = 'done' AND done_at >= ?",
        (iso(midnight),),
    ).fetchone()
    return row is not None


def _steps(data: Hub) -> list[BriefStep]:
    """Overdue job steps, then those due within a week, soonest first."""
    due = data.jobs.overdue + [
        j for j in data.jobs.upcoming if j.days_to_next is not None and j.days_to_next <= NEXT_DAYS
    ]
    return [
        BriefStep(j.company, j.next_step_due, j.stage == "interviewing")
        for j in due
        if j.next_step_due
    ]


def figures(brief: MorningBrief) -> dict[str, str]:
    """All the model sees: code's own labels and figures, with nothing a sender wrote."""
    late = sum(1 for s in brief.steps if s.due < brief.day)
    found = {
        "Important emails overnight": str(brief.important),
        "Emails I was unsure about": str(brief.undecided),
        "Job steps overdue": str(late),
        "Job steps due this week": str(len(brief.steps) - late),
        "Emails to rescue from spam": str(brief.rescues),
    }
    if brief.day_return is not None:
        moved = round(brief.day_return * 100, 2)
        way = "up" if moved > 0 else "down" if moved < 0 else "flat"
        size = percent(abs(brief.day_return), places=2)
        found["Portfolio at the last close"] = way if way == "flat" else f"{way} {size}"
    if brief.news:
        found["Headlines that matter to the portfolio"] = str(len(brief.news))
    return found


def save(brain: Brain, run: Run, brief: MorningBrief) -> None:
    """Keep the brief for its day; a later one the same day replaces it."""
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO morning_briefs (day, body, run_id, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (day) DO UPDATE SET body = excluded.body, run_id = excluded.run_id, "
            "created_at = excluded.created_at",
            (brief.day, json.dumps(asdict(brief)), run.id, brief.created_at),
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"brief:{brief.day}",
            data={
                "important": brief.important,
                "unsure": brief.undecided,
                "headlines": len(brief.news),
                "sorted": brief.sorted_ok,
                "written_by": brief.written_by,
            },
        )


def load(brain: Brain, day: date) -> MorningBrief | None:
    """The brief of the owner's `day`, or None before it is written."""
    row = brain.conn.execute(
        "SELECT body FROM morning_briefs WHERE day = ?", (day.isoformat(),)
    ).fetchone()
    return None if row is None else _from_json(json.loads(row["body"]))


def _from_json(raw: Mapping[str, Any]) -> MorningBrief:
    return MorningBrief(
        **{
            **raw,
            "mail": [BriefMail(**m) for m in raw["mail"]],
            "steps": [BriefStep(**s) for s in raw["steps"]],
            "news": [HeadlineRow(**n) for n in raw["news"]],
        }
    )


__all__ = ["BriefMail", "BriefStep", "MorningBrief", "figures", "gather", "load", "save"]
