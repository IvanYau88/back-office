"""The runtime's tables in `state.db`: events, timers, the worker lease, the outbox, and what
was already reported.

Every change here goes through the `Brain` inside a run and writes a `raw_log` entry in the
same transaction, with two exceptions that are routine and kept off the log: the worker's
heartbeat, and a mail poll that found nothing new (it only moves its timer and cursor).
Payloads are ids and counts only, checked by `store.check_log_data` before any insert.
"""

import json
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from hugo.brain.db import BrainError
from hugo.brain.store import Actor, Brain, LogKind, Run, RunStatus, check_log_data
from hugo.runtime.clock import iso, parse_iso

RUNTIME_SKILL = "runtime"  # the skill name of the scheduler's and the lease's own runs
MAX_BATCH = 50
MAX_OUTBOX_TEXT = 200


class EventStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    NEEDS_OWNER = "needs_owner"


class EventKind(StrEnum):
    TRIAGE_NIGHTLY = "triage_nightly"
    NEW_MAIL = "new_mail"
    ACTION_APPROVED = "action_approved"
    DISCORD_REACTION = "discord_reaction"
    APPLICATION_FOLLOWUP = "application_followup"
    MONEY_DAILY = "money_daily"
    MONEY_BRIEF = "money_brief"
    ASK_QUESTION = "ask_question"
    NOTES_NIGHTLY = "notes_nightly"
    POINT_SCREEN = "point_screen"
    DO_TASK = "do_task"


class TimerAction(StrEnum):
    TRIAGE_NIGHTLY = "triage_nightly"  # makes a triage_nightly event
    MAIL_POLL = "mail_poll"  # checks the inbox, and makes a new_mail event if mail arrived
    APPLICATION_FOLLOWUP = "application_followup"  # a quiet application's one follow-up
    MONEY_DAILY = "money_daily"  # prices, metrics, the screen and headlines, after the close
    NOTES_NIGHTLY = "notes_nightly"  # lines for the owner's notes, each one a proposal
    MONEY_BRIEF = "money_brief"  # the morning brief's headlines and its one nudge


@dataclass(frozen=True)
class Event:
    id: int
    source: str
    source_id: str
    kind: EventKind
    payload: Mapping[str, Any]
    status: EventStatus
    attempts: int
    last_error: str | None
    run_id: str | None
    created_at: str
    not_before: str


@dataclass(frozen=True)
class Timer:
    id: int
    name: str
    kind: str  # schedule or followup
    action: TimerAction
    recurrence: Mapping[str, Any] | None
    next_due: str | None
    last_fired: str | None
    status: str
    state: Mapping[str, Any]


@dataclass(frozen=True)
class Lease:
    holder: str
    pid: int
    boot_id: str
    acquired_at: str
    heartbeat_at: str
    expires_at: str


@dataclass(frozen=True)
class OutboxItem:
    id: int
    run_id: str
    text: str
    status: str
    created_at: str
    shown_at: str | None


# --- events -------------------------------------------------------------------------------


def add_event(
    brain: Brain,
    run: Run,
    *,
    source: str,
    source_id: str,
    kind: EventKind,
    payload: Mapping[str, Any],
    now: datetime,
) -> int | None:
    """Add a pending event, or return None if one with this source id already exists."""
    encoded = check_log_data(payload)
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO events (source, source_id, kind, payload, status, created_at, "
            "not_before, updated_at) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?) "
            "ON CONFLICT (source, source_id) DO NOTHING",
            (source, source_id, kind, encoded, iso(now), iso(now), iso(now)),
        )
        if cursor.rowcount == 0:
            return None
        event_id = int(cursor.lastrowid or 0)
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"event:{event_id}",
            data={"change": "event_added", "kind": kind, "source": source, **payload},
        )
    return event_id


def events(
    brain: Brain, *, statuses: Sequence[EventStatus] = tuple(EventStatus), limit: int = 1000
) -> list[Event]:
    marks = ",".join("?" * len(statuses))
    rows = brain.conn.execute(
        f"SELECT * FROM events WHERE status IN ({marks}) ORDER BY id LIMIT ?",
        (*statuses, limit),
    ).fetchall()
    return [_event(row) for row in rows]


def event(brain: Brain, event_id: int) -> Event:
    row = brain.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise BrainError(f"no event {event_id}")
    return _event(row)


def claim_events(
    brain: Brain,
    run: Run,
    *,
    now: datetime,
    kinds: Sequence[EventKind] = tuple(EventKind),
    limit: int = MAX_BATCH,
) -> list[Event]:
    """Claim the pending events that are due, for `run`. Each claim counts as an attempt,
    committed before any work, so a crash also counts and an event cannot crash forever."""
    claimed: list[Event] = []
    with brain.transaction():
        rows = brain.conn.execute(
            f"SELECT * FROM events WHERE status = 'pending' AND not_before <= ? "
            f"AND kind IN ({','.join('?' * len(kinds))}) ORDER BY id LIMIT ?",
            (iso(now), *kinds, limit),
        ).fetchall()
        for row in rows:
            attempt = row["attempts"] + 1
            brain.conn.execute(
                "UPDATE events SET status = 'running', attempts = ?, run_id = ?, updated_at = ? "
                "WHERE id = ?",
                (attempt, run.id, iso(now), row["id"]),
            )
            brain.conn.execute(
                "INSERT INTO event_runs (event_id, run_id, attempt) VALUES (?, ?, ?)",
                (row["id"], run.id, attempt),
            )
            brain.log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref=f"event:{row['id']}",
                data={"change": "event_claimed", "attempt": attempt},
            )
            claimed.append(event(brain, row["id"]))
    return claimed


def earlier_runs(brain: Brain, event_ids: Sequence[int], *, current: str) -> list[str]:
    """The runs of earlier attempts at these events."""
    if not event_ids:
        return []
    marks = ",".join("?" * len(event_ids))
    rows = brain.conn.execute(
        f"SELECT DISTINCT run_id FROM event_runs WHERE event_id IN ({marks}) AND run_id != ?",
        (*event_ids, current),
    ).fetchall()
    return [row["run_id"] for row in rows]


def attempt_runs(brain: Brain, event_ids: Sequence[int]) -> list[str]:
    """The runs of every attempt at these events."""
    if not event_ids:
        return []
    marks = ",".join("?" * len(event_ids))
    rows = brain.conn.execute(
        f"SELECT DISTINCT run_id FROM event_runs WHERE event_id IN ({marks})", tuple(event_ids)
    ).fetchall()
    return [row["run_id"] for row in rows]


def mark_done(
    brain: Brain, run: Run, claimed: Sequence[Event], *, holder: str, now: datetime
) -> None:
    """Mark the run's events done. Only the lease holder can: if the lease was taken over, this
    refuses, and the new holder retries the events."""
    with brain.transaction():
        for item in claimed:
            cursor = brain.conn.execute(
                "UPDATE events SET status = 'done', done_at = ?, updated_at = ?, last_error = NULL "
                "WHERE id = ? AND status = 'running' AND run_id = ? AND EXISTS ("
                "SELECT 1 FROM worker_lease WHERE id = 1 AND holder = ? AND expires_at > ?)",
                (iso(now), iso(now), item.id, run.id, holder, iso(now)),
            )
            if cursor.rowcount != 1:
                raise LeaseLostError(f"event {item.id} is no longer this worker's to finish")
            brain.log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref=f"event:{item.id}",
                data={"change": "event_done", "attempt": item.attempts},
            )


def release_failed(
    brain: Brain,
    run: Run,
    item: Event,
    *,
    error: str,
    max_attempts: int,
    now: datetime,
    wait: bool = True,
) -> EventStatus:
    """After a failed attempt: retry later, or, past the cap, hand the event to the owner."""
    error = error[:200]
    with brain.transaction():
        current = event(brain, item.id)
        if current.status is not EventStatus.RUNNING:
            return current.status
        if current.attempts >= max_attempts:
            brain.conn.execute(
                "UPDATE events SET status = 'needs_owner', last_error = ?, done_at = ?, "
                "updated_at = ? WHERE id = ?",
                (error, iso(now), iso(now), item.id),
            )
            brain.log(
                run,
                LogKind.NEEDS_OWNER,
                Actor.CODE,
                item_ref=f"event:{item.id}",
                data={"change": "event_needs_owner", "attempts": current.attempts, "error": error},
            )
            return EventStatus.NEEDS_OWNER
        retry_at = now + retry_delay(current.attempts) if wait else now
        brain.conn.execute(
            "UPDATE events SET status = 'pending', last_error = ?, not_before = ?, updated_at = ? "
            "WHERE id = ?",
            (error, iso(retry_at), iso(now), item.id),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"event:{item.id}",
            data={
                "change": "event_retry",
                "attempts": current.attempts,
                "error": error,
                "not_before": iso(retry_at),
            },
        )
        return EventStatus.PENDING


# Kinds the owner may send back to the worker after fixing what made them fail. A retried one
# only reads, decides in a dry run, or answers: an approved move or a Discord reaction is never
# run again from here.
RETRYABLE = frozenset(
    {
        EventKind.TRIAGE_NIGHTLY,
        EventKind.NEW_MAIL,
        EventKind.ASK_QUESTION,
        EventKind.MONEY_DAILY,
        EventKind.MONEY_BRIEF,
    }
)


def retry_event(brain: Brain, run: Run, event_id: int, *, now: datetime) -> Event:
    """Send an event that needs the owner back to the worker, at the owner's word.

    Its attempts are kept, so its history stays whole and the next claim is a new attempt:
    a retried event gets exactly one more try, and needs the owner again if that fails."""
    with brain.transaction():
        current = event(brain, event_id)
        if current.status is not EventStatus.NEEDS_OWNER:
            raise BrainError(f"event {event_id} is {current.status}, not needs_owner")
        if current.kind not in RETRYABLE:
            raise BrainError(f"event {event_id} is {current.kind}, which is never retried")
        brain.conn.execute(
            "UPDATE events SET status = 'pending', done_at = NULL, not_before = ?, "
            "updated_at = ? WHERE id = ? AND status = 'needs_owner'",
            (iso(now), iso(now), event_id),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.OWNER,
            item_ref=f"event:{event_id}",
            data={
                "change": "event_retried",
                "attempts": current.attempts,
                "error": current.last_error,
            },
        )
        return event(brain, event_id)


RETRY_MINUTES = (5, 15, 60)


def retry_delay(attempts: int) -> timedelta:
    """How long a failed event waits: 5 minutes, then 15, then an hour. A model server that
    is still starting after a cold boot gets about 20 minutes before the event needs the owner.
    """
    return timedelta(minutes=RETRY_MINUTES[min(max(attempts, 1), len(RETRY_MINUTES)) - 1])


def _event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        source=row["source"],
        source_id=row["source_id"],
        kind=EventKind(row["kind"]),
        payload=json.loads(row["payload"]),
        status=EventStatus(row["status"]),
        attempts=row["attempts"],
        last_error=row["last_error"],
        run_id=row["run_id"],
        created_at=row["created_at"],
        not_before=row["not_before"],
    )


# --- timers -------------------------------------------------------------------------------


def timers(brain: Brain, *, active_only: bool = False) -> list[Timer]:
    query = "SELECT * FROM timers"
    if active_only:
        query += " WHERE status = 'active'"
    rows = brain.conn.execute(query + " ORDER BY next_due IS NULL, next_due, id").fetchall()
    return [_timer(row) for row in rows]


def timer(brain: Brain, name: str) -> Timer | None:
    row = brain.conn.execute("SELECT * FROM timers WHERE name = ?", (name,)).fetchone()
    return None if row is None else _timer(row)


def due_timers(brain: Brain, now: datetime) -> list[Timer]:
    rows = brain.conn.execute(
        "SELECT * FROM timers WHERE status = 'active' AND next_due <= ? ORDER BY next_due, id",
        (iso(now),),
    ).fetchall()
    return [_timer(row) for row in rows]


def put_schedule(
    brain: Brain,
    run: Run,
    *,
    name: str,
    action: TimerAction,
    recurrence: Mapping[str, Any],
    next_due: datetime,
    now: datetime,
) -> None:
    """Add a schedule, or change one whose recurrence changed. An unchanged one is left as it
    is, so restarting the scheduler never moves a due time."""
    encoded = check_log_data(recurrence)
    with brain.transaction():
        current = timer(brain, name)
        if current is not None and current.recurrence == json.loads(encoded):
            return
        brain.conn.execute(
            "INSERT INTO timers (name, kind, action, recurrence, next_due, status, created_at, "
            "updated_at) VALUES (?, 'schedule', ?, ?, ?, 'active', ?, ?) "
            "ON CONFLICT (name) DO UPDATE SET action = excluded.action, "
            "recurrence = excluded.recurrence, next_due = excluded.next_due, "
            "status = 'active', updated_at = excluded.updated_at",
            (name, action, encoded, iso(next_due), iso(now), iso(now)),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"timer:{name}",
            data={
                "change": "timer_added" if current is None else "timer_changed",
                "action": action,
                "next_due": iso(next_due),
                **recurrence,
            },
        )


def add_followup(
    brain: Brain, run: Run, *, name: str, action: TimerAction, due: datetime, now: datetime
) -> None:
    """A one-off timer Hugo sets itself. It fires once and is then done."""
    with brain.transaction():
        brain.conn.execute(
            "INSERT INTO timers (name, kind, action, next_due, status, created_at, updated_at) "
            "VALUES (?, 'followup', ?, ?, 'active', ?, ?)",
            (name, action, iso(due), iso(now), iso(now)),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"timer:{name}",
            data={"change": "followup_added", "action": action, "next_due": iso(due)},
        )


def advance_timer(
    brain: Brain,
    run: Run | None,
    item: Timer,
    *,
    next_due: datetime | None,
    now: datetime,
    missed: int = 0,
    state: Mapping[str, Any] | None = None,
) -> None:
    """Record that `item` fired at `now`: a schedule moves to `next_due`, and a follow-up is
    done. With no run, nothing is logged: only a poll that found nothing is that quiet."""
    new_state = json.dumps(dict(state if state is not None else item.state), sort_keys=True)
    with brain.transaction():
        if next_due is None:
            brain.conn.execute(
                "UPDATE timers SET status = 'done', last_fired = ?, state = ?, updated_at = ? "
                "WHERE id = ?",
                (iso(now), new_state, iso(now), item.id),
            )
        else:
            brain.conn.execute(
                "UPDATE timers SET next_due = ?, last_fired = ?, state = ?, updated_at = ? "
                "WHERE id = ?",
                (iso(next_due), iso(now), new_state, iso(now), item.id),
            )
        if run is not None:
            brain.log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref=f"timer:{item.name}",
                data={
                    "change": "timer_fired" if next_due is not None else "followup_done",
                    "due": item.next_due,
                    "next_due": None if next_due is None else iso(next_due),
                    "missed": missed,
                },
            )


def _timer(row: sqlite3.Row) -> Timer:
    return Timer(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        action=TimerAction(row["action"]),
        recurrence=None if row["recurrence"] is None else json.loads(row["recurrence"]),
        next_due=row["next_due"],
        last_fired=row["last_fired"],
        status=row["status"],
        state=json.loads(row["state"]),
    )


# --- the worker lease ---------------------------------------------------------------------


class LeaseLostError(BrainError):
    """This worker no longer holds the lease, so it may not finish what it claimed."""


def boot_id() -> str:
    """This machine's boot, so a lease left by a process from an earlier boot is known dead."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        return "unknown"


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lease(brain: Brain) -> Lease | None:
    row = brain.conn.execute("SELECT * FROM worker_lease WHERE id = 1").fetchone()
    if row is None:
        return None
    return Lease(
        holder=row["holder"],
        pid=row["pid"],
        boot_id=row["boot_id"],
        acquired_at=row["acquired_at"],
        heartbeat_at=row["heartbeat_at"],
        expires_at=row["expires_at"],
    )


def lease_is_dead(current: Lease, *, now: datetime) -> str | None:
    """Why `current` can be taken over, or None while its holder may still be working."""
    if current.expires_at <= iso(now):
        return "expired"
    if current.boot_id != boot_id():
        return "earlier_boot"
    if not pid_alive(current.pid):
        return "process_gone"
    return None


def take_lease(
    brain: Brain, run: Run, *, holder: str, pid: int, seconds: int, now: datetime
) -> str | None:
    """Take the lease if it is free, ours, or dead. Returns how it was taken ("new",
    "taken_over" with why, or "renewed"), or None if a live worker holds it."""
    expires = iso(now + timedelta(seconds=seconds))
    with brain.transaction():
        current = lease(brain)
        if current is not None and current.holder != holder:
            why = lease_is_dead(current, now=now)
            if why is None:
                return None
            how = f"taken_over:{why}"
        else:
            how = "renewed" if current is not None else "new"
        brain.conn.execute(
            "INSERT INTO worker_lease (id, holder, pid, boot_id, acquired_at, heartbeat_at, "
            "expires_at) VALUES (1, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
            "holder = excluded.holder, pid = excluded.pid, boot_id = excluded.boot_id, "
            "acquired_at = excluded.acquired_at, heartbeat_at = excluded.heartbeat_at, "
            "expires_at = excluded.expires_at",
            (holder, pid, boot_id(), iso(now), iso(now), expires),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref="lease",
            data={
                "change": "lease_taken",
                "how": how,
                "holder": holder,
                "previous": None if current is None else current.holder,
            },
        )
    return how


def heartbeat(conn: sqlite3.Connection, *, holder: str, seconds: int, now: datetime) -> bool:
    """Renew the lease on its own connection, as the heartbeat thread does. False if another
    worker took it over. Routine, so not logged."""
    cursor = conn.execute(
        "UPDATE worker_lease SET heartbeat_at = ?, expires_at = ? WHERE id = 1 AND holder = ?",
        (iso(now), iso(now + timedelta(seconds=seconds)), holder),
    )
    conn.commit()
    return cursor.rowcount == 1


def holds_lease(brain: Brain, holder: str, *, now: datetime) -> bool:
    current = lease(brain)
    return current is not None and current.holder == holder and current.expires_at > iso(now)


def release_lease(brain: Brain, run: Run, *, holder: str) -> None:
    with brain.transaction():
        cursor = brain.conn.execute(
            "DELETE FROM worker_lease WHERE id = 1 AND holder = ?", (holder,)
        )
        if cursor.rowcount:
            brain.log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.CODE,
                item_ref="lease",
                data={"change": "lease_released", "holder": holder},
            )


# --- the outbox and what was reported -----------------------------------------------------


def add_outbox(
    brain: Brain, run: Run, text: str, *, reported: Sequence[tuple[str, str, str]], now: datetime
) -> int:
    """Put one result in the outbox, with the pointers (what, pointer, Message-ID) it reports,
    so the same thing is never reported twice."""
    if not 1 <= len(text) <= MAX_OUTBOX_TEXT or "\n" in text:
        raise BrainError(f"an outbox entry is one line of 1 to {MAX_OUTBOX_TEXT} characters")
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO outbox (run_id, text, status, created_at) VALUES (?, ?, 'pending', ?)",
            (run.id, text, iso(now)),
        )
        outbox_id = int(cursor.lastrowid or 0)
        brain.conn.executemany(
            "INSERT INTO reported (what, pointer, message_id, outbox_id, reported_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [(what, pointer, mid, outbox_id, iso(now)) for what, pointer, mid in reported],
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"outbox:{outbox_id}",
            data={"change": "outbox_added", "reported": len(reported)},
        )
    return outbox_id


def nothing_to_send(brain: Brain, run: Run) -> None:
    """A run that has nothing new for the owner says so: silence is a logged outcome."""
    brain.log(run, LogKind.OUTCOME, Actor.CODE, data={"outbox": "nothing_to_send"})


def already_reported(brain: Brain, what: str, pointers: Sequence[str]) -> set[str]:
    if not pointers:
        return set()
    marks = ",".join("?" * len(pointers))
    rows = brain.conn.execute(
        f"SELECT pointer FROM reported WHERE what = ? AND pointer IN ({marks})",
        (what, *pointers),
    ).fetchall()
    return {row["pointer"] for row in rows}


def outbox(brain: Brain, *, pending_only: bool) -> list[OutboxItem]:
    query = "SELECT * FROM outbox"
    if pending_only:
        query += " WHERE status = 'pending'"
    rows = brain.conn.execute(query + " ORDER BY id").fetchall()
    return [
        OutboxItem(
            id=row["id"],
            run_id=row["run_id"],
            text=row["text"],
            status=row["status"],
            created_at=row["created_at"],
            shown_at=row["shown_at"],
        )
        for row in rows
    ]


def mark_shown(brain: Brain, run: Run, ids: Sequence[int], *, now: datetime) -> None:
    with brain.transaction():
        for outbox_id in ids:
            brain.conn.execute(
                "UPDATE outbox SET status = 'shown', shown_at = ?, "
                "acked_at = coalesce(acked_at, ?), remind_at = NULL "
                "WHERE id = ? AND status = 'pending'",
                (iso(now), iso(now), outbox_id),
            )
            brain.log(
                run,
                LogKind.MEMORY_CHANGE,
                Actor.OWNER,
                item_ref=f"outbox:{outbox_id}",
                data={"change": "outbox_shown"},
            )


def parse_time(text: str | None) -> datetime | None:
    return None if text is None else parse_iso(text)


def recover_lost(brain: Brain, run: Run, *, max_attempts: int, now: datetime) -> list[int]:
    """After taking the lease: events a dead worker left running are retried, or handed to
    the owner past the cap, and the runs it left open end as failed. Returns the event ids."""
    recovered: list[int] = []
    with brain.transaction():
        lost = events(brain, statuses=(EventStatus.RUNNING,))
        lost_runs = {item.run_id for item in lost if item.run_id is not None}
        for run_id in sorted(lost_runs):
            row = brain.conn.execute(
                "SELECT * FROM runs WHERE id = ? AND status = 'running'", (run_id,)
            ).fetchone()
            if row is not None:
                dead = Run(id=row["id"], skill=row["skill"], dry_run=bool(row["dry_run"]))
                brain.finish_run(dead, RunStatus.FAILED, {"error": "worker_lost"})
        for item in lost:
            # The crash was not the event's fault, so its retry need not wait.
            release_failed(
                brain,
                run,
                item,
                error="worker_lost",
                max_attempts=max_attempts,
                now=now,
                wait=False,
            )
            recovered.append(item.id)
    return recovered


class LazyRun:
    """A run started only when a tick has something to log, so idle ticks leave no run."""

    def __init__(self, brain: Brain) -> None:
        self._brain = brain
        self.run: Run | None = None

    def get(self) -> Run:
        if self.run is None:
            self.run = self._brain.start_run(RUNTIME_SKILL, dry_run=True)
        return self.run


@contextmanager
def lazy_run(brain: Brain) -> Iterator[LazyRun]:
    lazy = LazyRun(brain)
    try:
        yield lazy
    except BaseException as exc:
        if lazy.run is not None:
            brain.finish_run(lazy.run, RunStatus.FAILED, {"error": type(exc).__name__})
        raise
    if lazy.run is not None:
        brain.finish_run(lazy.run, RunStatus.DONE)
