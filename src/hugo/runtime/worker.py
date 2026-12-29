"""The worker: exactly one at a time, holding the lease, runs pending events in batches.

- The lease has a heartbeat, renewed by a thread on its own connection, because one model
  call can take minutes. A lease whose heartbeat stopped, whose process is gone, or which was
  taken before this boot can be taken over, and the new holder first recovers what the dead
  one left: its open runs end as failed and its events are retried.
- Claiming an event counts an attempt and commits before any work, so a crash counts too.
- The events of a batch are marked done in the same commit that finishes their run, and only
  while this worker still holds the lease. A crash before that commit means a retry, never a
  lost event, and the retry skips whatever the ledger shows the crashed attempt already did.
- An event that fails `max_retries + 1` times goes to the owner (`needs_owner`).
- Each finished batch puts what newly needs the owner in the outbox, or logs that there is
  nothing to send. In 6a the outbox is only shown locally.
- Idle, the worker looks for due events every `IDLE_SECONDS`, or at once when the board nudges
  it after storing a question (`runtime/wake.py`); the nudge carries nothing, so the look
  stays the source of truth.
"""

import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hugo.brain.store import Brain, Run, RunStatus
from hugo.config import AppConfig
from hugo.model.http import failure_cause
from hugo.runtime.base import (
    ACTION_WAITING,
    APPLICATION_QUIET,
    EMAIL_NEEDS_OWNER,
    MONEY_BRIEF,
    Job,
    JobResult,
)
from hugo.runtime.clock import Clock, iso
from hugo.runtime.store import (
    RUNTIME_SKILL,
    Event,
    EventKind,
    EventStatus,
    LeaseLostError,
    add_outbox,
    already_reported,
    claim_events,
    earlier_runs,
    heartbeat,
    mark_done,
    nothing_to_send,
    recover_lost,
    release_failed,
    release_lease,
    take_lease,
)
from hugo.runtime.wake import Waker

EVENT_NEEDS_OWNER = "event_needs_owner"
IDLE_SECONDS = 5.0
# For crash drills only: the worker stops at this point and waits to be killed.
PAUSE_ENV = "HUGO_RUNTIME_PAUSE_AT"
PAUSE_POINTS = frozenset({"before_commit"})


@dataclass
class BatchReport:
    run_id: str
    skill: str
    events: list[int]
    status: str  # done, or failed
    needs_owner_events: list[int] = field(default_factory=list)
    outbox_id: int | None = None
    counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None


class LeaseHeldError(LeaseLostError):
    """Another worker holds a live lease."""


class Worker:
    def __init__(
        self,
        brain: Brain,
        config: AppConfig,
        jobs: Mapping[EventKind, Job],
        *,
        clock: Clock,
        db_path: Path | None = None,
        after_commit: Callable[[Brain], object] | None = None,
        holder: str | None = None,
        pid: int | None = None,
        wake_file: Path | None = None,
    ) -> None:
        self._brain = brain
        self._config = config
        self._jobs = jobs
        self._clock = clock
        self._db_path = db_path
        self._after_commit = after_commit
        self.pid = os.getpid() if pid is None else pid
        self.holder = holder or f"{socket.gethostname()}:{self.pid}:{secrets.token_hex(3)}"
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._beat: threading.Thread | None = None
        self._waker = None if wake_file is None else Waker(wake_file)

    @property
    def max_attempts(self) -> int:
        return self._config.limits.max_retries + 1

    # --- the lease ------------------------------------------------------------------------

    def start(self) -> str:
        """Take the lease, recover what a dead worker left, and start the heartbeat."""
        brain, now = self._brain, self._clock()
        with brain.run(RUNTIME_SKILL, dry_run=True) as run:
            how = take_lease(
                brain,
                run,
                holder=self.holder,
                pid=self.pid,
                seconds=self._config.runtime.lease_seconds,
                now=now,
            )
            if how is None:
                raise LeaseHeldError("another worker holds a live lease")
            recovered = recover_lost(brain, run, max_attempts=self.max_attempts, now=now)
            self._report_needs_owner(run, recovered, now=now)
        if self._waker is not None:  # only the lease holder listens for a nudge
            self._waker.open()
        if self._db_path is not None:
            self._beat = threading.Thread(target=self._heartbeat, daemon=True)
            self._beat.start()
        return how

    def stop(self) -> None:
        self._stop.set()
        if self._beat is not None:
            self._beat.join(timeout=5)
        if self._waker is not None:
            self._waker.close()
        if not self._lost.is_set():
            with self._brain.run(RUNTIME_SKILL, dry_run=True) as run:
                release_lease(self._brain, run, holder=self.holder)

    def _heartbeat(self) -> None:
        assert self._db_path is not None
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        seconds = self._config.runtime.lease_seconds
        try:
            while not self._stop.wait(seconds / 6):
                try:
                    if not heartbeat(conn, holder=self.holder, seconds=seconds, now=self._clock()):
                        self._lost.set()
                        return
                except sqlite3.OperationalError:
                    continue  # busy: the next beat tries again, well inside the lease
        finally:
            conn.close()

    # --- batches --------------------------------------------------------------------------

    def run_once(self) -> BatchReport | None:
        """Run one batch of due events of one skill, or return None if none is due."""
        brain, now = self._brain, self._clock()
        seconds = self._config.runtime.lease_seconds
        if self._lost.is_set() or not heartbeat(
            brain.conn, holder=self.holder, seconds=seconds, now=now
        ):
            raise LeaseLostError("this worker lost the lease")
        job = self._next_job(now)
        if job is None:
            return None
        kinds = [kind for kind, candidate in self._jobs.items() if candidate.skill == job.skill]
        with brain.transaction():
            run = brain.start_run(job.skill, dry_run=getattr(job, "dry_run", True))
            claimed = claim_events(brain, run, now=now, kinds=kinds)
        ids = [item.id for item in claimed]
        report = BatchReport(run_id=run.id, skill=job.skill, events=ids, status="done")
        try:
            result = job(brain, run, claimed, earlier=earlier_runs(brain, ids, current=run.id))
        except Exception as exc:  # the attempt failed: retry the events, up to the cap
            self._fail(run, claimed, exc, report)
            return report
        _pause("before_commit")
        self._commit(run, claimed, result, report)
        return report

    def _next_job(self, now: datetime) -> Job | None:
        row = self._brain.conn.execute(
            "SELECT kind FROM events WHERE status = 'pending' AND not_before <= ? ORDER BY id "
            "LIMIT 1",
            (iso(now),),
        ).fetchone()
        return None if row is None else self._jobs[EventKind(row["kind"])]

    def _commit(
        self, run: Run, claimed: list[Event], result: JobResult, report: BatchReport
    ) -> None:
        brain, now = self._brain, self._clock()
        report.counts = dict(result.counts)
        with brain.transaction():
            mark_done(brain, run, claimed, holder=self.holder, now=now)
            pointers = [pointer for pointer, _ in result.needs_owner]
            seen = already_reported(brain, EMAIL_NEEDS_OWNER, pointers)
            new = [(EMAIL_NEEDS_OWNER, p, mid) for p, mid in result.needs_owner if p not in seen]
            waiting = already_reported(brain, ACTION_WAITING, result.actions_waiting)
            actions = [(ACTION_WAITING, p, "") for p in result.actions_waiting if p not in waiting]
            told = already_reported(brain, APPLICATION_QUIET, result.quiet_applications)
            quiet = [(APPLICATION_QUIET, p, "") for p in result.quiet_applications if p not in told]
            ready = already_reported(brain, MONEY_BRIEF, result.briefs)
            briefs = [(MONEY_BRIEF, p, "") for p in result.briefs[:1] if p not in ready]
            if new or actions or quiet or briefs:
                text = _outbox_text(
                    emails=len(new),
                    actions=len(actions),
                    followups=len(quiet),
                    brief=bool(briefs),
                )
                report.outbox_id = add_outbox(
                    brain, run, text, reported=new + actions + quiet + briefs, now=now
                )
            else:
                nothing_to_send(brain, run)
            brain.finish_run(run, RunStatus.DONE, {"events": len(claimed), **result.counts})
        if self._after_commit is not None:
            self._after_commit(brain)

    def _fail(self, run: Run, claimed: list[Event], exc: Exception, report: BatchReport) -> None:
        brain, now = self._brain, self._clock()
        report.status, report.error = "failed", failure_cause(exc)
        needs: list[int] = []
        with brain.transaction():
            for item in claimed:
                status = release_failed(
                    brain,
                    run,
                    item,
                    error=report.error,
                    max_attempts=self.max_attempts,
                    now=now,
                )
                if status is EventStatus.NEEDS_OWNER:
                    needs.append(item.id)
            report.outbox_id = self._report_needs_owner(run, needs, now=now)
            brain.finish_run(run, RunStatus.FAILED, {"error": type(exc).__name__})
        report.needs_owner_events = needs
        if self._after_commit is not None:
            self._after_commit(brain)

    def _report_needs_owner(self, run: Run, event_ids: list[int], *, now: datetime) -> int | None:
        """Tell the owner, once, about events that now need them."""
        brain = self._brain
        needing = [
            event_id
            for event_id in event_ids
            if brain.conn.execute(
                "SELECT 1 FROM events WHERE id = ? AND status = 'needs_owner'", (event_id,)
            ).fetchone()
        ]
        pointers = [f"event:{event_id}" for event_id in needing]
        seen = already_reported(brain, EVENT_NEEDS_OWNER, pointers)
        new = [(EVENT_NEEDS_OWNER, p, "") for p in pointers if p not in seen]
        if not new:
            return None
        text = (
            "A Hugo job kept failing and needs you: run hugo runtime status"
            if len(new) == 1
            else f"{len(new)} Hugo jobs kept failing and need you: run hugo runtime status"
        )
        return add_outbox(brain, run, text, reported=new, now=now)

    # --- the loop -------------------------------------------------------------------------

    def run_forever(
        self,
        *,
        on_batch: Callable[[BatchReport], None] | None = None,
        idle: Callable[[], None] | None = None,
        once: bool = False,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        """Run batches until stopped. `idle` runs after every batch and every idle wait,
        under the lease, which is how notifications go out. An idle wait lasts
        `IDLE_SECONDS`, or ends early when the board nudges the worker (`runtime/wake.py`)."""
        if sleep is None:
            sleep = time.sleep if self._waker is None else self._waker.wait
        while True:
            report = self.run_once()
            if idle is not None:
                idle()
            if report is not None and on_batch is not None:
                on_batch(report)
            if once and report is None:
                return
            if report is None:
                sleep(IDLE_SECONDS)


def _outbox_text(*, emails: int, actions: int, followups: int = 0, brief: bool = False) -> str:
    """Vague on purpose: no sender, subject, or content, ever."""
    parts = []
    if emails:
        parts.append("1 email needs you" if emails == 1 else f"{emails} emails need you")
    if actions:
        parts.append(
            "1 action waits for you" if actions == 1 else f"{actions} actions wait for you"
        )
    if followups:
        parts.append(
            "1 application needs a follow-up"
            if followups == 1
            else f"{followups} applications need a follow-up"
        )
    if brief:
        parts.append("your morning brief is ready" if parts else "Your morning brief is ready")
    head = ", ".join(parts[:-1])
    return f"{head} and {parts[-1]}, check Hugo" if head else f"{parts[-1]}, check Hugo"


def _pause(point: str) -> None:
    """Stop here, for a crash drill, if `HUGO_RUNTIME_PAUSE_AT` names this point."""
    if os.environ.get(PAUSE_ENV) == point and point in PAUSE_POINTS:
        print(
            f"paused at {point}, pid {os.getpid()}: waiting to be killed",
            file=sys.stderr,
            flush=True,
        )
        while True:
            time.sleep(60)
