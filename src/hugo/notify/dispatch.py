"""The dispatcher: sends what is new in the outbox to the owner's channel, as one vague nudge.

It runs inside the worker, under the lease, so there is only ever one sender.

- Every outbox entry not yet carried by a send, and at most two days old, joins the next send.
  The message is built from counts of what those entries reported, never from their text.
- After a nudge is sent, the bot adds its own ✅ and ⏰ to it (`notify/reactions.py` reads the
  owner's). An entry the owner has not acknowledged is reminded about at most once a day, for
  `REMIND_DAYS`, or at the snooze time the owner chose; a reminder counts only what still
  needs the owner (an action still pending, a job still stuck) and is the same fixed sentence.
- A send is claimed and committed as `sending` before the POST, and marked `sent` after a
  2xx. A crash in between leaves it `sending`, which the next worker marks `unknown`: it is
  never sent again, because "nothing repeats" matters more than "nothing is missed", and
  every entry is still shown by `hugo outbox`.
- A 429, a server error, or no answer is retried later (Discord's `retry_after`, or 5, 15,
  then 60 minutes), up to `MAX_ATTEMPTS`; a bot whose token or channel is gone fails at once.
- Quiet hours hold sends until they end, and at most `max_per_day` go out in 24 hours.
- With the channel off, or no bot in `.env`, nothing is sent and nothing is claimed.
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
from hugo.runtime.base import ACTION_WAITING, APPLICATION_QUIET, EMAIL_NEEDS_OWNER, MONEY_BRIEF
from hugo.runtime.clock import iso
from hugo.runtime.store import LazyRun, LeaseLostError, lazy_run
from hugo.runtime.worker import EVENT_NEEDS_OWNER

MAX_ATTEMPTS = 5
RETRY_MINUTES = (5, 15, 60)
MAX_AGE = timedelta(days=2)  # longer than the daily limit can hold an entry back
REMIND_AFTER = timedelta(days=1)
REMIND_DAYS = 7


class Reactor(Protocol):
    channel: str

    def react(self, message_id: str) -> SendResult: ...


class Sender(Reactor, Protocol):
    def send(self, text: str) -> SendResult: ...


@dataclass(frozen=True)
class DispatchReport:
    send_id: int | None
    status: str  # sent, retry, failed, held, or nothing
    why: str | None = None


type Counts = tuple[int, int, int, int, int]  # emails, jobs, actions, follow-ups, briefs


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
            _schedule_reminders(brain, row["id"], now=now)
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
        return DispatchReport(None, "held", "no Discord bot in .env")
    if in_quiet_hours(config.quiet_hours, zone, now):
        return DispatchReport(None, "held", "quiet hours")
    with lazy_run(brain) as lazy:
        claimed = _claim(brain, lazy, config, holder=holder, now=now)
        if isinstance(claimed, DispatchReport):
            return claimed
        send_id, (emails, jobs, actions, followups, briefs), attempt = claimed
        result = sender.send(
            message(
                emails=emails, jobs=jobs, actions=actions, followups=followups, brief=briefs > 0
            )
        )
        report = _record(brain, lazy.get(), send_id, attempt, result, sender=sender, now=now)
        if result.ok and result.message_id:
            add_reactions(brain, lazy.get(), sender, send_id, result.message_id)
        return report


def add_reactions(brain: Brain, run: Run, sender: Reactor, send_id: int, message_id: str) -> bool:
    """The bot's own ✅ and ⏰ under its message. A failure is logged and tried again later."""
    result = sender.react(message_id)
    with brain.transaction():
        if result.ok:
            brain.conn.execute(
                "UPDATE notify_sends SET reactions_added = 1 WHERE id = ?", (send_id,)
            )
        brain.log(
            run,
            LogKind.ACTION if result.ok else LogKind.CHECK_FAILED,
            Actor.CODE,
            item_ref=f"send:{send_id}",
            data={
                "change": "reactions_added" if result.ok else "reactions_failed",
                "http": result.status,
                "error": result.error,
            },
        )
    return result.ok


def _claim(
    brain: Brain, lazy: LazyRun, config: NotifyConfig, *, holder: str, now: datetime
) -> DispatchReport | tuple[int, Counts, int]:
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
        due = [] if retry is not None else _due_reminders(brain, lazy, now=now)
        if retry is None and not new and not due:
            return DispatchReport(None, "nothing")
        sent_today = brain.conn.execute(
            "SELECT count(*) FROM notify_sends WHERE status = 'sent' AND sent_at > ?",
            (iso(now - timedelta(days=1)),),
        ).fetchone()[0]
        if sent_today >= config.max_per_day:
            return DispatchReport(None, "held", "daily limit")
        run = lazy.get()
        emails, jobs, actions, followups, briefs = _counts(brain, new)
        if due:
            again = still_open(brain, due)
            emails, jobs, actions, followups, briefs = (
                emails + again[0],
                jobs + again[1],
                actions + again[2],
                followups + again[3],
                briefs + again[4],
            )
            brain.conn.executemany(
                "UPDATE outbox SET remind_at = NULL WHERE id = ?", [(i,) for i in due]
            )
            new = new + due
        briefs = min(briefs, 1)  # one brief is one sentence, however many entries carry it
        if retry is None:
            kind = "nudge" if len(new) > len(due) else "reminder"
            cursor = brain.conn.execute(
                "INSERT INTO notify_sends (channel, status, kind, emails, jobs, actions, "
                "followups, briefs, not_before, created_at, updated_at) "
                "VALUES (?, 'retry', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    config.channel.value,
                    kind,
                    emails,
                    jobs,
                    actions,
                    followups,
                    briefs,
                    iso(now),
                    iso(now),
                    iso(now),
                ),
            )
            send_id, not_before, attempts = int(cursor.lastrowid or 0), iso(now), 0
        else:
            send_id, not_before, attempts = retry["id"], retry["not_before"], retry["attempts"]
            brain.conn.execute(
                "UPDATE notify_sends SET emails = emails + ?, jobs = jobs + ?, "
                "actions = actions + ?, followups = followups + ?, briefs = max(briefs, ?), "
                "updated_at = ? WHERE id = ?",
                (emails, jobs, actions, followups, briefs, iso(now), send_id),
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
                    "reminders": due,
                    "emails": emails,
                    "jobs": jobs,
                    "actions": actions,
                    "followups": followups,
                    "briefs": briefs,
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
            "SELECT emails, jobs, actions, followups, briefs FROM notify_sends WHERE id = ?",
            (send_id,),
        ).fetchone()
        brain.log(
            run,
            LogKind.ACTION,
            Actor.CODE,
            item_ref=f"send:{send_id}",
            data={"change": "send_started", "attempt": attempt, "channel": config.channel.value},
        )
    counts = (row["emails"], row["jobs"], row["actions"], row["followups"], row["briefs"])
    return send_id, counts, attempt


def _due_reminders(brain: Brain, lazy: LazyRun, *, now: datetime) -> list[int]:
    """Entries due a reminder that still hold something for the owner. One that no longer
    does (its actions decided, its job resolved) stops being reminded, logged."""
    rows = brain.conn.execute(
        "SELECT id FROM outbox WHERE acked_at IS NULL AND remind_at IS NOT NULL "
        "AND remind_at <= ? AND created_at > ? ORDER BY id",
        (iso(now), iso(now - timedelta(days=REMIND_DAYS))),
    ).fetchall()
    due: list[int] = []
    for row in rows:
        if sum(still_open(brain, [row["id"]])):
            due.append(row["id"])
            continue
        brain.conn.execute("UPDATE outbox SET remind_at = NULL WHERE id = ?", (row["id"],))
        brain.log(
            lazy.get(),
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"outbox:{row['id']}",
            data={"change": "reminder_dropped", "why": "nothing left for the owner"},
        )
    return due


def still_open(brain: Brain, outbox_ids: Sequence[int]) -> Counts:
    """Counts of what these entries reported that still needs the owner: every email, a job
    whose event still needs them, an action still pending, an application still quiet. A
    morning brief is never reminded: the next day brings a new one."""
    marks = ",".join("?" * len(outbox_ids))
    rows = brain.conn.execute(
        f"SELECT what, pointer FROM reported WHERE outbox_id IN ({marks})", tuple(outbox_ids)
    ).fetchall()
    emails = jobs = actions = followups = 0
    for row in rows:
        kind, _, ident = row["pointer"].partition(":")
        if row["what"] == EMAIL_NEEDS_OWNER:
            emails += 1
        elif row["what"] == EVENT_NEEDS_OWNER and kind == "event" and ident.isdigit():
            jobs += _exists(brain, "events", int(ident), "needs_owner")
        elif row["what"] == ACTION_WAITING and kind == "action" and ident.isdigit():
            actions += _exists(brain, "pending_actions", int(ident), "pending")
        elif row["what"] == APPLICATION_QUIET and kind == "application":
            followups += _still_quiet(brain, ident)
    return emails, jobs, actions, followups, 0


def _still_quiet(brain: Brain, ident: str) -> int:
    """1 if the application `<id>:<last activity>` names is open with no news since."""
    app_id, _, last_activity = ident.partition(":")
    if not app_id.isdigit():
        return 0
    found = brain.conn.execute(
        "SELECT 1 FROM applications WHERE id = ? AND merged_into IS NULL AND last_activity = ? "
        "AND stage IN ('applied', 'screening', 'interviewing', 'offer')",
        (int(app_id), last_activity),
    ).fetchone()
    return 1 if found else 0


def _exists(brain: Brain, table: str, row_id: int, status: str) -> int:
    found = brain.conn.execute(
        f"SELECT 1 FROM {table} WHERE id = ? AND status = ?", (row_id, status)
    ).fetchone()
    return 1 if found else 0


def _schedule_reminders(brain: Brain, send_id: int, *, now: datetime) -> None:
    """The entries a send carried come up again in a day, unless acknowledged by then."""
    brain.conn.execute(
        "UPDATE outbox SET remind_at = ? WHERE acked_at IS NULL AND id IN "
        "(SELECT outbox_id FROM notify_items WHERE send_id = ?)",
        (iso(now + REMIND_AFTER), send_id),
    )


def _counts(brain: Brain, outbox_ids: Sequence[int]) -> Counts:
    if not outbox_ids:
        return 0, 0, 0, 0, 0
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
        counts.get(APPLICATION_QUIET, 0),
        min(counts.get(MONEY_BRIEF, 0), 1),
    )


def _record(
    brain: Brain,
    run: Run,
    send_id: int,
    attempt: int,
    result: SendResult,
    *,
    sender: Sender,
    now: datetime,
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
            "sent_at = ?, discord_channel = ?, discord_message = ? WHERE id = ?",
            (
                status,
                why,
                not_before,
                iso(now),
                iso(now) if status == "sent" else None,
                sender.channel if result.message_id else None,
                result.message_id,
                send_id,
            ),
        )
        if status in ("sent", "failed"):
            _schedule_reminders(brain, send_id, now=now)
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


def summary(brain: Brain, config: NotifyConfig, *, bot: bool) -> str:
    """One line for `hugo runtime status`. Never the bot token."""
    if config.channel is NotifyChannel.NONE:
        return "notify: off (channel = none), the outbox is only shown here"
    rows = brain.conn.execute("SELECT status, count(*) AS n FROM notify_sends GROUP BY status")
    counts = json.dumps({row["status"]: row["n"] for row in rows}, sort_keys=True)
    last = brain.conn.execute("SELECT max(sent_at) FROM notify_sends").fetchone()[0]
    hook = "bot set" if bot else "no Discord bot in .env, nothing is sent"
    return f"notify: {config.channel.value}, {hook}; sends {counts}; last sent {last or 'never'}"
