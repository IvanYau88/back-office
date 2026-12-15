"""What the board shows, read from `state.db` by code. Nothing here calls the model or the
mail server, and nothing here changes anything: approving and rejecting go through
`runtime/actions.py`, as `hugo actions` does.

Senders and subjects come from email headers, so they are untrusted text: the page escapes
every one of them.
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain
from hugo.runtime.clock import iso

NEEDS_DAYS = 14
MAX_ROWS = 50
FRIENDLY_SKILLS = {
    "yahoo-triage": "Mail triage",
    "approved-actions": "Approved moves",
    "discord-reactions": "Your Discord reactions",
}


@dataclass(frozen=True)
class Email:
    sender: str
    subject: str
    folder: str
    when: str  # the email's Date header, as stored
    label: str | None
    why: str  # why it is shown, in plain words


@dataclass(frozen=True)
class StuckJob:
    event_id: int
    kind: str
    attempts: int
    error: str | None
    since: str


@dataclass(frozen=True)
class Waiting:
    action_id: int
    sender: str
    subject: str
    folder: str
    target: str
    label: str
    proposed: str
    expires: str


@dataclass(frozen=True)
class RunLine:
    at: str
    what: str
    status: str
    counts: dict[str, int]


@dataclass
class Board:
    emails: list[Email] = field(default_factory=list)
    jobs: list[StuckJob] = field(default_factory=list)
    unseen: int = 0  # outbox entries the owner has not acknowledged
    waiting: list[Waiting] = field(default_factory=list)
    runs: list[RunLine] = field(default_factory=list)
    labels: dict[str, int] = field(default_factory=dict)
    moved: int = 0
    nudges: int = 0
    unsure: list[Email] = field(default_factory=list)
    day_start: str = ""


def start_of_day(now: datetime, zone: ZoneInfo) -> datetime:
    local = now.astimezone(zone)
    return datetime.combine(local.date(), time(0, 0), tzinfo=zone).astimezone(UTC)


def board(brain: Brain, *, zone: ZoneInfo, now: datetime) -> Board:
    conn = brain.conn
    today = iso(start_of_day(now, zone))
    result = Board(day_start=today)
    for row in conn.execute(
        "SELECT sender, subject, folder, sent_at, label, status FROM messages "
        "WHERE account = ? AND status IN ('needs_owner', 'model_error') AND moved_to IS NULL "
        "AND updated_at >= ? ORDER BY updated_at DESC LIMIT ?",
        (ACCOUNT, iso(now - timedelta(days=NEEDS_DAYS)), MAX_ROWS),
    ):
        why = (
            "Hugo could not decide after its checks"
            if row["status"] == "needs_owner"
            else "the model could not be reached"
        )
        result.emails.append(_email(row, why))
    for row in conn.execute(
        "SELECT id, kind, attempts, last_error, updated_at FROM events "
        "WHERE status = 'needs_owner' ORDER BY id DESC LIMIT ?",
        (MAX_ROWS,),
    ):
        result.jobs.append(
            StuckJob(row["id"], row["kind"], row["attempts"], row["last_error"], row["updated_at"])
        )
    result.unseen = conn.execute(
        "SELECT count(*) FROM outbox WHERE acked_at IS NULL AND status = 'pending'"
    ).fetchone()[0]
    for row in conn.execute(
        "SELECT a.id, a.folder, a.target, a.label, a.created_at, a.expires_at, "
        "coalesce(m.sender, '') AS sender, coalesce(m.subject, '') AS subject "
        "FROM pending_actions a LEFT JOIN messages m ON m.account = a.account "
        "AND m.folder = a.folder AND m.uidvalidity = a.uidvalidity AND m.uid = a.uid "
        "WHERE a.status = 'pending' AND a.expires_at > ? ORDER BY a.id LIMIT 200",
        (iso(now),),
    ):
        result.waiting.append(
            Waiting(
                action_id=row["id"],
                sender=row["sender"],
                subject=row["subject"],
                folder=row["folder"],
                target=row["target"],
                label=row["label"],
                proposed=row["created_at"],
                expires=row["expires_at"],
            )
        )
    for row in conn.execute(
        "SELECT r.started_at, r.skill, r.status, "
        "(SELECT l.data FROM raw_log l WHERE l.run_id = r.id AND l.kind = 'run_finished' "
        "ORDER BY l.id DESC LIMIT 1) AS data FROM runs r "
        "WHERE r.started_at >= ? AND r.skill IN ('yahoo-triage', 'approved-actions', "
        "'discord-reactions') ORDER BY r.started_at DESC LIMIT 20",
        (today,),
    ):
        result.runs.append(
            RunLine(
                at=row["started_at"],
                what=FRIENDLY_SKILLS.get(row["skill"], row["skill"]),
                status=row["status"],
                counts=_counts(row["data"]),
            )
        )
    for row in conn.execute(
        "SELECT label, count(*) AS n FROM messages WHERE account = ? AND updated_at >= ? "
        "AND label IS NOT NULL GROUP BY label ORDER BY n DESC, label",
        (ACCOUNT, today),
    ):
        result.labels[row["label"]] = row["n"]
    result.moved = conn.execute(
        "SELECT count(*) FROM pending_actions WHERE status = 'done' AND done_at >= ?", (today,)
    ).fetchone()[0]
    result.nudges = conn.execute(
        "SELECT count(*) FROM notify_sends WHERE status = 'sent' AND sent_at >= ?", (today,)
    ).fetchone()[0]
    for row in conn.execute(
        "SELECT m.sender, m.subject, m.folder, m.sent_at, m.label, m.status, m.decided_by "
        "FROM messages m WHERE m.account = ? AND m.updated_at >= ? AND m.status = 'labelled' "
        "AND (m.decided_by = 'code' OR EXISTS (SELECT 1 FROM raw_log l JOIN runs r "
        "ON r.id = l.run_id WHERE l.kind = 'check_failed' AND l.at >= ? "
        "AND r.skill = 'yahoo-triage' AND l.item_ref = 'yahoo:' || m.folder || ':' "
        "|| m.uidvalidity || ':' || m.uid)) ORDER BY m.updated_at DESC LIMIT ?",
        (ACCOUNT, today, today, MAX_ROWS),
    ):
        why = (
            "code overruled the model's answer"
            if row["decided_by"] == "code"
            else "the model's first answer failed a check"
        )
        result.unsure.append(_email(row, why))
    return result


def _email(row: sqlite3.Row, why: str) -> Email:
    return Email(
        sender=row["sender"] or "(no sender)",
        subject=row["subject"] or "(no subject)",
        folder=row["folder"],
        when=row["sent_at"] or "",
        label=row["label"],
        why=why,
    )


def _counts(data: str | None) -> dict[str, int]:
    if not data:
        return {}
    try:
        parsed = json.loads(data)
    except ValueError:
        return {}
    return {
        k: v
        for k, v in parsed.items()
        if isinstance(v, int) and not isinstance(v, bool) and k != "events"
    }
