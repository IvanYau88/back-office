"""Reading the owner's reactions to the bot's nudges, by polling Discord's REST API.

- Only the bot's own sends are checked: those sent in the last `RECENT_DAYS`, and older ones
  (up to `REMIND_DAYS`) that still carry something unacknowledged, at most `MAX_MESSAGES`.
- For each, one request per emoji lists who reacted; only the owner's user id counts, and a
  bot (Hugo's own reaction among them) never does. Names and text are never read or kept.
- A reaction the owner newly added becomes one event, deduplicated on the send, the emoji, and
  how many times it appeared, and the worker applies it (`runtime/attention.py`). Discord does
  not say when a reaction was made, so "latest" means first seen latest: if ✅ and ⏰ are both
  new in one poll, ✅ is queued first and ⏰ wins, which keeps the reminder. Taking a reaction
  away changes nothing; adding it again counts as new.
- A send whose bot reactions failed gets them added again here, up to `MAX_REACTION_TRIES`.
- Newest sends are read first. Discord limits how fast reactions are listed: the bot waits
  out a short `retry_after` once per request (`discord.MAX_WAIT_S`), and a longer one, or a
  second 429, ends the poll, which the next one picks up.
- Polling runs in the worker, under the lease, like sending.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from hugo.brain.store import Actor, Brain, LogKind
from hugo.notify.discord import Seen, SendResult
from hugo.notify.dispatch import REMIND_DAYS, add_reactions
from hugo.notify.policy import REACTIONS, Reaction
from hugo.runtime.clock import iso
from hugo.runtime.store import EventKind, LazyRun, LeaseLostError, add_event, lazy_run

RECENT_DAYS = 2
MAX_MESSAGES = 20
MAX_REACTION_TRIES = 3  # the bot's own reactions, per message, before it stops trying


class Bot(Protocol):
    channel: str

    def react(self, message_id: str) -> SendResult: ...

    def seen(self, message_id: str, reaction: Reaction) -> Seen: ...


@dataclass
class PollReport:
    checked: int = 0
    events: list[int] = field(default_factory=list)
    error: str | None = None


def poll_reactions(brain: Brain, bot: Bot, *, holder: str, now: datetime) -> PollReport:
    report = PollReport()
    held = brain.conn.execute(
        "SELECT 1 FROM worker_lease WHERE id = 1 AND holder = ? AND expires_at > ?",
        (holder, iso(now)),
    ).fetchone()
    if held is None:
        raise LeaseLostError("only the lease holder reads reactions")
    sends = brain.conn.execute(
        "SELECT s.id, s.discord_message, s.reactions_added FROM notify_sends s "
        "WHERE s.status = 'sent' AND s.discord_message IS NOT NULL AND s.discord_channel = ? "
        "AND (s.sent_at >= ? OR (s.sent_at >= ? AND EXISTS (SELECT 1 FROM notify_items i "
        "JOIN outbox o ON o.id = i.outbox_id WHERE i.send_id = s.id AND o.acked_at IS NULL))) "
        "ORDER BY s.id DESC LIMIT ?",
        (
            bot.channel,
            iso(now - timedelta(days=RECENT_DAYS)),
            iso(now - timedelta(days=REMIND_DAYS)),
            MAX_MESSAGES,
        ),
    ).fetchall()
    read: list[tuple[int, Reaction, bool]] = []  # what was read, newest send first
    with lazy_run(brain) as lazy:
        for send in sends:  # newest first, so a rate limit only ever leaves older ones
            if (
                not send["reactions_added"]
                and _reaction_tries(brain, send["id"]) < MAX_REACTION_TRIES
            ):
                add_reactions(brain, lazy.get(), bot, send["id"], send["discord_message"])
            if not _read(bot, send, read, report):
                break
            report.checked += 1
        # Noted oldest send first, ack before snooze, so what was seen latest still wins.
        for send_id, reaction, owner in sorted(
            read, key=lambda r: (r[0], list(REACTIONS).index(r[1]))
        ):
            event_id = _note(brain, lazy, send_id, reaction, owner, now=now)
            if event_id is not None:
                report.events.append(event_id)
    return report


def _read(bot: Bot, send: Any, read: list[tuple[int, Reaction, bool]], report: PollReport) -> bool:
    """Read the owner's reactions to one send into `read`. False when rate limited, which ends
    the poll: still limited after the bot waited out a short retry_after, or told to wait
    longer."""
    for reaction in REACTIONS:
        seen = bot.seen(send["discord_message"], reaction)
        if not seen.result.ok:
            report.error = seen.result.error
            if seen.result.status == 429:
                return False
            continue
        read.append((send["id"], reaction, seen.owner))
    return True


def _reaction_tries(brain: Brain, send_id: int) -> int:
    """How often adding the bot's own reactions to this message failed. After a few, it
    stops: the owner can still react, and a missing permission should not fill the log."""
    return int(
        brain.conn.execute(
            "SELECT count(*) FROM raw_log WHERE item_ref = ? AND kind = 'check_failed' "
            "AND json_extract(data, '$.change') = 'reactions_failed'",
            (f"send:{send_id}",),
        ).fetchone()[0]
    )


def _note(
    brain: Brain, lazy: LazyRun, send_id: int, reaction: Reaction, present: bool, *, now: datetime
) -> int | None:
    """Record what the owner's reaction is now; an event if it newly appeared."""
    row = brain.conn.execute(
        "SELECT present, appeared FROM discord_reactions WHERE send_id = ? AND reaction = ?",
        (send_id, reaction),
    ).fetchone()
    was = bool(row and row["present"])
    if present == was:
        return None
    run = lazy.get()
    with brain.transaction():
        if not present:
            brain.conn.execute(
                "UPDATE discord_reactions SET present = 0, changed_at = ? WHERE send_id = ? "
                "AND reaction = ?",
                (iso(now), send_id, reaction),
            )
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.OWNER,
                item_ref=f"send:{send_id}",
                data={"change": "reaction_removed", "reaction": reaction},
            )
            return None
        appeared = (row["appeared"] if row else 0) + 1
        brain.conn.execute(
            "INSERT INTO discord_reactions (send_id, reaction, present, appeared, first_seen, "
            "changed_at) VALUES (?, ?, 1, ?, ?, ?) ON CONFLICT (send_id, reaction) DO UPDATE "
            "SET present = 1, appeared = excluded.appeared, changed_at = excluded.changed_at",
            (send_id, reaction, appeared, iso(now), iso(now)),
        )
        return add_event(
            brain,
            run,
            source="discord",
            source_id=f"send:{send_id}:{reaction}:{appeared}",
            kind=EventKind.DISCORD_REACTION,
            payload={"send": send_id, "reaction": reaction},
            now=now,
        )
