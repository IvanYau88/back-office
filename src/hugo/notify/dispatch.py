"""The dispatcher: sends what is new in the outbox to the owner's channel, as one vague nudge.

It runs inside the worker, under the lease, so there is only ever one sender.

- Every outbox entry not yet carried by a send, and at most two days old, joins the next send.
  The message is built from counts of what those entries reported, never from their text.
- A send is claimed and committed as `sending` before the POST, and marked `sent` after a
  2xx. A crash in between leaves it `sending`, which the next worker marks `unknown`: it is
  never sent again, because "nothing repeats" matters more than "nothing is missed", and
  every entry is still shown by `hugo outbox`.
- A 429, a server error, or no answer is retried later (Discord's `retry_after`, or 5, 15,
  then 60 minutes), up to `MAX_ATTEMPTS`; a webhook that is gone fails at once.
- Quiet hours hold sends until they end, and at most `max_per_day` go out in 24 hours.
- With the channel off, or no webhook in `.env`, nothing is sent and nothing is claimed.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import NotifyChannel, NotifyConfig, quiet_window
from hugo.notify.discord import SendResult
from hugo.notify.policy import message
from hugo.runtime.base import ACTION_WAITING, EMAIL_NEEDS_OWNER
from hugo.runtime.clock import iso
from hugo.runtime.store import LazyRun, LeaseLostError, lazy_run
from hugo.runtime.worker import EVENT_NEEDS_OWNER

MAX_ATTEMPTS = 5
RETRY_MINUTES = (5, 15, 60)
MAX_AGE = timedelta(days=2)  # longer than the daily limit can hold an entry back


class Sender(Protocol):
    def send(self, text: str) -> SendResult: ...


@dataclass(frozen=True)
class DispatchReport:
    send_id: int | None
    status: str  # sent, retry, failed, held, or nothing
    why: str | None = None


def in_quiet_hours(window: str, zone: ZoneInfo, now: datetime) -> bool:
    if not window:
        return False
    (start_h, start_m), (end_h, end_m) = quiet_window(window)
    local = now.astimezone(zone).time()
    start, end = time(start_h, start_m), time(end_h, end_m)
    if start <= end:
        return start <= local < end
    return local >= start or local < end


def recover_sending(brain: Brain, run: Run, *, now: datetime) -> list[int]:
    """Sends a dead worker left mid-POST: they may have arrived, so they are never resent."""
    rows = brain.conn.execute("SELECT id FROM notify_sends WHERE status = 'sending'").fetchall()
    with brain.transaction():
        for row in rows:
            brain.conn.execute(
                "UPDATE notify_sends SET status = 'unknown', updated_at = ? WHERE id = ?",
                (iso(now), row["id"]),
            )
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.CODE,
                item_ref=f"send:{row['id']}",
                data={"change": "send_unknown", "why": "worker_lost"},
            )
    return [row["id"] for row in rows]


def dispatch(
    brain: Brain,
    config: NotifyConfig,
    zone: ZoneInfo,
    *,
    sender: Sender | None,
    holder: str,
    now: datetime,
) -> DispatchReport:
    if config.channel is NotifyChannel.NONE:
        return DispatchReport(None, "nothing", "notifications are off")
    if sender is None:
        return DispatchReport(None, "held", "no webhook in .env")
    if in_quiet_hours(config.quiet_hours, zone, now):
        return DispatchReport(None, "held", "quiet hours")
    with lazy_run(brain) as lazy:
        claimed = _claim(brain, lazy, config, holder=holder, now=now)
        if isinstance(claimed, DispatchReport):
            return claimed
        send_id, emails, jobs, actions, attempt = claimed
        result = sender.send(message(emails=emails, jobs=jobs, actions=actions))
        return _record(brain, lazy.get(), send_id, attempt, result, now=now)


def _claim(
    brain: Brain, lazy: LazyRun, config: NotifyConfig, *, holder: str, now: datetime
) -> DispatchReport | tuple[int, int, int, int, int]:
    """Claim the next send, and commit the claim before anything is sent."""
    with brain.transaction():
        held = brain.conn.execute(
            "SELECT 1 FROM worker_lease WHERE id = 1 AND holder = ? AND expires_at > ?",
            (holder, iso(now)),
        ).fetchone()
        if held is None:
            raise LeaseLostError("only the lease holder sends notifications")
        new = [
            row["id"]
            for row in brain.conn.execute(
                "SELECT o.id FROM outbox o WHERE o.created_at >= ? AND NOT EXISTS "
                "(SELECT 1 FROM notify_items i WHERE i.outbox_id = o.id) AND EXISTS "
                "(SELECT 1 FROM reported r WHERE r.outbox_id = o.id) ORDER BY o.id",
                (iso(now - MAX_AGE),),
            )
        ]
        retry = brain.conn.execute(
            "SELECT * FROM notify_sends WHERE status = 'retry' ORDER BY id LIMIT 1"
        ).fetchone()
        if retry is None and not new:
            return DispatchReport(None, "nothing")
        sent_today = brain.conn.execute(
            "SELECT count(*) FROM notify_sends WHERE status = 'sent' AND sent_at > ?",
            (iso(now - timedelta(days=1)),),
        ).fetchone()[0]
        if sent_today >= config.max_per_day:
            return DispatchReport(None, "held", "daily limit")
        run = lazy.get()
        emails, jobs, actions = _counts(brain, new)
        if retry is None:
            cursor = brain.conn.execute(
                "INSERT INTO notify_sends (channel, status, emails, jobs, actions, not_before, "
                "created_at, updated_at) VALUES (?, 'retry', ?, ?, ?, ?, ?, ?)",
                (config.channel.value, emails, jobs, actions, iso(now), iso(now), iso(now)),
            )
            send_id, not_before, attempts = int(cursor.lastrowid or 0), iso(now), 0
        else:
            send_id, not_before, attempts = retry["id"], retry["not_before"], retry["attempts"]
            brain.conn.execute(
                "UPDATE notify_sends SET emails = emails + ?, jobs = jobs + ?, "
                "actions = actions + ?, updated_at = ? WHERE id = ?",
                (emails, jobs, actions, iso(now), send_id),
            )
        brain.conn.executemany(
            "INSERT INTO notify_items (outbox_id, send_id) VALUES (?, ?)",
            [(outbox_id, send_id) for outbox_id in new],
        )
        if new:
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.CODE,
                item_ref=f"send:{send_id}",
                data={
                    "change": "send_queued",
                    "outbox": new,
                    "emails": emails,
                    "jobs": jobs,
                    "actions": actions,
                },
            )
        if not_before > iso(now):
            return DispatchReport(send_id, "retry", "waiting to retry")
        attempt = attempts + 1
        brain.conn.execute(
            "UPDATE notify_sends SET status = 'sending', attempts = ?, updated_at = ? WHERE id = ?",
            (attempt, iso(now), send_id),
        )
        row = brain.conn.execute(
            "SELECT emails, jobs, actions FROM notify_sends WHERE id = ?", (send_id,)
        ).fetchone()
        brain.log(
            run,
            LogKind.ACTION,
            Actor.CODE,
            item_ref=f"send:{send_id}",
            data={"change": "send_started", "attempt": attempt, "channel": config.channel.value},
        )
    return send_id, row["emails"], row["jobs"], row["actions"], attempt


def _counts(brain: Brain, outbox_ids: Sequence[int]) -> tuple[int, int, int]:
    if not outbox_ids:
        return 0, 0, 0
    marks = ",".join("?" * len(outbox_ids))
    rows = brain.conn.execute(
        f"SELECT what, count(*) AS n FROM reported WHERE outbox_id IN ({marks}) GROUP BY what",
        tuple(outbox_ids),
    ).fetchall()
    counts = {row["what"]: row["n"] for row in rows}
    return (
        counts.get(EMAIL_NEEDS_OWNER, 0),
        counts.get(EVENT_NEEDS_OWNER, 0),
        counts.get(ACTION_WAITING, 0),
    )


def _record(
    brain: Brain, run: Run, send_id: int, attempt: int, result: SendResult, *, now: datetime
) -> DispatchReport:
    if result.ok:
        status, not_before, why = "sent", iso(now), None
    elif result.gone or attempt >= MAX_ATTEMPTS:
        status, not_before, why = "failed", iso(now), result.error
    else:
        wait = (
            timedelta(seconds=max(1.0, result.retry_after))
            if result.retry_after
            else timedelta(minutes=RETRY_MINUTES[min(attempt, len(RETRY_MINUTES)) - 1])
        )
        status, not_before, why = "retry", iso(now + wait), result.error
    with brain.transaction():
        brain.conn.execute(
            "UPDATE notify_sends SET status = ?, last_error = ?, not_before = ?, updated_at = ?, "
            "sent_at = ? WHERE id = ?",
            (
                status,
                why,
                not_before,
                iso(now),
                iso(now) if status == "sent" else None,
                send_id,
            ),
        )
        brain.log(
            run,
            LogKind.OUTCOME if status != "failed" else LogKind.CHECK_FAILED,
            Actor.CODE,
            item_ref=f"send:{send_id}",
            data={
                "change": f"send_{status}",
                "attempt": attempt,
                "http": result.status,
                "error": why,
            },
        )
    return DispatchReport(send_id, status, why)


def summary(brain: Brain, config: NotifyConfig, *, webhook: bool) -> str:
    """One line for `hugo runtime status`. Never the webhook URL."""
    if config.channel is NotifyChannel.NONE:
        return "notify: off (channel = none), the outbox is only shown here"
    rows = brain.conn.execute("SELECT status, count(*) AS n FROM notify_sends GROUP BY status")
    counts = json.dumps({row["status"]: row["n"] for row in rows}, sort_keys=True)
    last = brain.conn.execute("SELECT max(sent_at) FROM notify_sends").fetchone()[0]
    hook = "webhook set" if webhook else "no webhook in .env, nothing is sent"
    return f"notify: {config.channel.value}, {hook}; sends {counts}; last sent {last or 'never'}"
