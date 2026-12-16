"""Triage's operational state in `state.db`: sender history and what happened to each message.

This is a cache and a ledger, not memory: the model never sees it directly, and every decision
it records is also in `raw_log`. Sender history feeds the deterministic signals, and the
message ledger is how Stage 5 notices the owner moving mail back. The ledger alone also keeps
what the board shows of an email, its sender's display name and a short excerpt of its visible
text; neither goes to raw_log.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hugo.brain.store import Brain, Run, now_iso

ACCOUNT = "yahoo"
# How sender history is counted. 2: `received` counts the inbox and the Archive folder.
# A cached row counted another way is stale and is looked up again.
HISTORY_VERSION = 2
NAME_CHARS = 100  # the longest display name the ledger keeps; the schema checks it
EXCERPT_CHARS = 200  # the longest excerpt the ledger keeps; the schema checks it


@dataclass(frozen=True)
class SenderHistory:
    address: str
    owner_wrote_to: int | None  # messages in Sent addressed to the sender; None if unknown
    received: int | None  # messages from the sender in the inbox and Archive; None if unknown
    checked_at: str


@dataclass(frozen=True)
class MessageRecord:
    folder: str
    uidvalidity: int
    uid: int
    message_id: str
    in_reply_to: str
    sender: str
    sent_at: str
    label: str | None
    status: str  # labelled, needs_owner, or model_error
    decided_by: str  # model, code, or none
    planned_folder: str | None
    moved_to: str | None
    subject: str = ""  # shown by `hugo review`; never a body
    authenticated: bool | None = None  # SPF or DKIM passed for the sender's domain
    in_spam: bool | None = None  # found in the spam folder
    sender_name: str = ""  # the From header's display name, for the board only
    excerpt: str | None = None  # the start of the visible text, for the board; None if unknown
    run_id: str = ""  # the run that last decided it; set when read back


def excerpt(visible_text: str) -> str:
    """The start of an email's visible text for the ledger, at most `EXCERPT_CHARS` long.

    `visible_text` is `MailMessage.snippet`, which `mail/message.py` has already stripped of
    hidden content. A longer text is cut at the last space that fits and ends with an ellipsis.
    """
    if len(visible_text) <= EXCERPT_CHARS:
        return visible_text
    cut = visible_text[: EXCERPT_CHARS - 1]
    space = cut.rfind(" ")
    if space > EXCERPT_CHARS // 2:
        cut = cut[:space]
    return cut.rstrip() + "\N{HORIZONTAL ELLIPSIS}"


def sender_history(brain: Brain, address: str, *, max_age: timedelta) -> SenderHistory | None:
    """The cached history for `address`, if it was checked within `max_age`.

    A history with an unknown part, from a search that failed, is never served from the cache:
    the failure may have been a dropped connection, so the next run looks it up again.
    """
    row = brain.conn.execute("SELECT * FROM senders WHERE address = ?", (address,)).fetchone()
    if row is None or row["history_version"] != HISTORY_VERSION:
        return None
    if row["owner_wrote_to"] is None or row["received"] is None:
        return None
    checked = datetime.fromisoformat(row["checked_at"].replace("Z", "+00:00"))
    if datetime.now(UTC) - checked > max_age:
        return None
    return SenderHistory(row["address"], row["owner_wrote_to"], row["received"], row["checked_at"])


def save_sender_history(
    brain: Brain, address: str, *, owner_wrote_to: int | None, received: int | None
) -> SenderHistory:
    checked_at = now_iso()
    domain = address.rsplit("@", 1)[-1]
    brain.conn.execute(
        "INSERT INTO senders (address, domain, owner_wrote_to, received, checked_at, "
        "history_version) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (address) DO UPDATE SET "
        "owner_wrote_to = excluded.owner_wrote_to, received = excluded.received, "
        "checked_at = excluded.checked_at, history_version = excluded.history_version",
        (address, domain, owner_wrote_to, received, checked_at, HISTORY_VERSION),
    )
    return SenderHistory(address, owner_wrote_to, received, checked_at)


def record_message(brain: Brain, run: Run, record: MessageRecord) -> None:
    """Insert or update the ledger row for one message, keyed by folder, UIDVALIDITY and UID."""
    brain.conn.execute(
        "INSERT INTO messages (account, folder, uidvalidity, uid, message_id, in_reply_to, "
        "sender, sent_at, label, status, decided_by, planned_folder, moved_to, run_id, "
        "updated_at, subject, authenticated, in_spam, sender_name, excerpt) VALUES (?, ?, ?, ?, ?, "
        "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (account, folder, uidvalidity, uid) DO UPDATE SET "
        "label = excluded.label, status = excluded.status, decided_by = excluded.decided_by, "
        "planned_folder = excluded.planned_folder, "
        "moved_to = coalesce(excluded.moved_to, messages.moved_to), "
        "run_id = excluded.run_id, updated_at = excluded.updated_at, "
        "subject = excluded.subject, authenticated = excluded.authenticated, "
        "in_spam = excluded.in_spam, sender_name = excluded.sender_name, "
        "excerpt = excluded.excerpt",
        (
            ACCOUNT,
            record.folder,
            record.uidvalidity,
            record.uid,
            record.message_id,
            record.in_reply_to,
            record.sender,
            record.sent_at,
            record.label,
            record.status,
            record.decided_by,
            record.planned_folder,
            record.moved_to,
            run.id,
            now_iso(),
            record.subject,
            None if record.authenticated is None else int(record.authenticated),
            None if record.in_spam is None else int(record.in_spam),
            record.sender_name[:NAME_CHARS],
            None if record.excerpt is None else record.excerpt[:EXCERPT_CHARS],
        ),
    )


def messages(brain: Brain) -> list[MessageRecord]:
    rows = brain.conn.execute("SELECT * FROM messages ORDER BY id").fetchall()
    return [message_record(row) for row in rows]


def message_record(row: Any) -> MessageRecord:
    """One `messages` row as a `MessageRecord`."""
    authenticated, in_spam = row["authenticated"], row["in_spam"]
    return MessageRecord(
        folder=row["folder"],
        uidvalidity=row["uidvalidity"],
        uid=row["uid"],
        message_id=row["message_id"],
        in_reply_to=row["in_reply_to"],
        sender=row["sender"],
        sent_at=row["sent_at"],
        label=row["label"],
        status=row["status"],
        decided_by=row["decided_by"],
        planned_folder=row["planned_folder"],
        moved_to=row["moved_to"],
        subject=row["subject"],
        authenticated=None if authenticated is None else bool(authenticated),
        in_spam=None if in_spam is None else bool(in_spam),
        sender_name=row["sender_name"],
        excerpt=row["excerpt"],
        run_id=row["run_id"],
    )
