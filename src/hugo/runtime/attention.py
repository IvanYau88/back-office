"""Applying the owner's reactions to a nudge: acknowledge, or snooze until tomorrow.

The job reads only the event's payload (a send id and one of two words), never anything from
Discord, and never calls the model. It changes only the outbox entries behind that send: it
cannot approve, move, or change mail, and imports nothing that could.

- ✅ marks them seen (as `hugo outbox` does) and stops their reminders.
- ⏰ brings them back at `[notify] snooze_until` on the next calendar day in the owner's time
  zone, even if they were acknowledged before: the latest reaction wins.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig, local_time
from hugo.runtime.base import JobResult
from hugo.runtime.clock import iso, parse_iso
from hugo.runtime.store import Event

REACTIONS_SKILL = "discord-reactions"


def snooze_time(now: datetime, zone: ZoneInfo, at: str) -> datetime:
    """`at` (HH:MM) on the day after `now`'s local date, in UTC. A time a clock change skips
    is read with the offset from before the change, as zoneinfo does."""
    hour, minute = local_time(at)
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(hour, minute), tzinfo=zone).astimezone(UTC)


class ReactionJob:
    skill = REACTIONS_SKILL

    @property
    def dry_run(self) -> bool:
        return True  # it touches no mail, ever

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        acked = snoozed = 0
        for event in sorted(events, key=lambda e: e.id):
            send_id = int(str(event.payload["send"]))
            reaction = event.payload["reaction"]
            seen_at = parse_iso(event.created_at)
            if reaction == "ack":
                acked += _ack(brain, run, send_id, now=seen_at)
            elif reaction == "snooze":
                until = snooze_time(
                    seen_at, self._config.runtime.zone, self._config.notify.snooze_until
                )
                snoozed += _snooze(brain, run, send_id, until=until)
            else:
                raise ValueError("a reaction event is ack or snooze")
        return JobResult(counts={"acked": acked, "snoozed": snoozed})


def _items(brain: Brain, send_id: int) -> list[int]:
    rows = brain.conn.execute(
        "SELECT outbox_id FROM notify_items WHERE send_id = ? ORDER BY outbox_id", (send_id,)
    ).fetchall()
    return [row["outbox_id"] for row in rows]


def _ack(brain: Brain, run: Run, send_id: int, *, now: datetime) -> int:
    changed = 0
    with brain.transaction():
        for outbox_id in _items(brain, send_id):
            cursor = brain.conn.execute(
                "UPDATE outbox SET acked_at = ?, remind_at = NULL, status = 'shown', "
                "shown_at = coalesce(shown_at, ?) WHERE id = ? AND acked_at IS NULL",
                (iso(now), iso(now), outbox_id),
            )
            if cursor.rowcount:
                changed += 1
                _log(brain, run, outbox_id, send_id, "outbox_acked")
    return changed


def _snooze(brain: Brain, run: Run, send_id: int, *, until: datetime) -> int:
    changed = 0
    with brain.transaction():
        for outbox_id in _items(brain, send_id):
            brain.conn.execute(
                "UPDATE outbox SET acked_at = NULL, remind_at = ? WHERE id = ?",
                (iso(until), outbox_id),
            )
            changed += 1
            _log(brain, run, outbox_id, send_id, "outbox_snoozed", until=iso(until))
    return changed


def _log(brain: Brain, run: Run, outbox_id: int, send_id: int, change: str, **data: object) -> None:
    brain.log(
        run,
        LogKind.MEMORY_CHANGE,
        Actor.OWNER,
        item_ref=f"outbox:{outbox_id}",
        data={"change": change, "send": send_id, "via": "discord", **data},
    )
