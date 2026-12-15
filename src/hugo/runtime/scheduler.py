"""The scheduler: every minute, due timers become events and schedules move on.

A schedule missed while the PC was off fires once when it comes back, not once per missed
period: its next due time is the first occurrence after now, never after the missed one.
Each event's source id is the timer and the due time it fired for, so a scheduler that dies
between the two writes, or a second scheduler, can never make the same event twice.

The mail poll is a timer too. It reads the inbox's UIDVALIDITY and UIDNEXT from a read-only
EXAMINE, compares them with the message ledger and the last poll, and makes one `new_mail`
event per batch of new mail. A poll that finds nothing only moves its timer, unlogged, so
polling every few minutes does not bury real runs.
"""

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from hugo.brain.mailstate import ACCOUNT
from hugo.brain.store import Brain, Run, RunStatus
from hugo.config import AppConfig, local_time
from hugo.mail.imap import MailClient, MailError
from hugo.mail.policy import MailPolicyError
from hugo.runtime.clock import Clock, next_daily, next_every, parse_iso
from hugo.runtime.store import (
    RUNTIME_SKILL,
    EventKind,
    Timer,
    TimerAction,
    add_event,
    advance_timer,
    due_timers,
    put_schedule,
)

NIGHTLY_TIMER = "nightly-triage"
POLL_TIMER = "mail-poll"
MAX_MISSED_COUNT = 100_000  # how far missed periods are counted, for the log only


@dataclass(frozen=True)
class InboxStatus:
    folder: str
    uidvalidity: int
    uidnext: int


type Poll = Callable[[], InboxStatus]


@dataclass
class TickReport:
    fired: list[str] = field(default_factory=list)
    events: list[int] = field(default_factory=list)
    poll_error: str | None = None


def schedules(config: AppConfig) -> list[tuple[str, TimerAction, dict[str, Any]]]:
    """The default timers: the nightly dry-run triage and the mail poll."""
    runtime = config.runtime
    return [
        (
            NIGHTLY_TIMER,
            TimerAction.TRIAGE_NIGHTLY,
            {"daily": runtime.nightly_triage, "time_zone": runtime.time_zone},
        ),
        (POLL_TIMER, TimerAction.MAIL_POLL, {"every_minutes": runtime.poll_minutes}),
    ]


def next_occurrence(recurrence: Mapping[str, Any], after: datetime) -> datetime:
    if "daily" in recurrence:
        hour, minute = local_time(str(recurrence["daily"]))
        return next_daily(hour, minute, ZoneInfo(str(recurrence["time_zone"])), after)
    return next_every(int(recurrence["every_minutes"]), after)


def ensure_timers(brain: Brain, config: AppConfig, *, now: datetime) -> None:
    """Add the default timers, or update them when the config changed them."""
    with _lazy_run(brain) as run:
        for name, action, recurrence in schedules(config):
            first = now if action is TimerAction.MAIL_POLL else next_occurrence(recurrence, now)
            put_schedule(
                brain,
                run.get(),
                name=name,
                action=action,
                recurrence=recurrence,
                next_due=first,
                now=now,
            )


def tick(brain: Brain, *, now: datetime, poll: Poll | None) -> TickReport:
    """Fire every due timer once."""
    report = TickReport()
    due = due_timers(brain, now)
    if not due:
        return report
    with _lazy_run(brain) as run:
        for item in due:
            if item.action is TimerAction.MAIL_POLL:
                _poll(brain, run, item, now=now, poll=poll, report=report)
                continue
            assert item.next_due is not None
            event_id = add_event(
                brain,
                run.get(),
                source="timer",
                source_id=f"{item.name}@{item.next_due}",
                kind=EventKind(item.action.value),
                payload={"timer": item.name, "due": item.next_due},
                now=now,
            )
            if event_id is not None:
                report.events.append(event_id)
            next_due, missed = _advance(item, now)
            advance_timer(brain, run.get(), item, next_due=next_due, now=now, missed=missed)
            report.fired.append(item.name)
    return report


def _advance(item: Timer, now: datetime) -> tuple[datetime | None, int]:
    """The timer's next due time after `now`, and how many periods it missed."""
    if item.recurrence is None:
        return None, 0
    assert item.next_due is not None
    missed, moment = 0, parse_iso(item.next_due)
    while missed < MAX_MISSED_COUNT:
        moment = next_occurrence(item.recurrence, moment)
        if moment > now:
            break
        missed += 1
    return next_occurrence(item.recurrence, now), missed


def _poll(
    brain: Brain,
    run: _LazyRun,
    item: Timer,
    *,
    now: datetime,
    poll: Poll | None,
    report: TickReport,
) -> None:
    next_due, _ = _advance(item, now)
    state: dict[str, Any] = dict(item.state)
    if poll is None:  # no mail account: the timer still moves on
        advance_timer(brain, None, item, next_due=next_due, now=now, state=state)
        return
    try:
        status = poll()
    except (MailError, MailPolicyError, OSError) as exc:
        # Being offline is routine: the error is kept on the timer and shown by status.
        state["last_error"] = type(exc).__name__
        report.poll_error = type(exc).__name__
        advance_timer(brain, None, item, next_due=next_due, now=now, state=state)
        return
    state.pop("last_error", None)
    after = _new_mail_after(brain, item, status)
    state.update(folder=status.folder, uidvalidity=status.uidvalidity, uidnext=status.uidnext)
    if after is None or status.uidnext <= after + 1:
        advance_timer(brain, None, item, next_due=next_due, now=now, state=state)
        return
    event_id = add_event(
        brain,
        run.get(),
        source="mail",
        source_id=f"{status.folder}:{status.uidvalidity}:{status.uidnext}",
        kind=EventKind.NEW_MAIL,
        payload={
            "folder": status.folder,
            "uidvalidity": status.uidvalidity,
            "after_uid": after,
            "uidnext": status.uidnext,
        },
        now=now,
    )
    if event_id is not None:
        report.events.append(event_id)
    advance_timer(brain, run.get(), item, next_due=next_due, now=now, state=state)
    report.fired.append(item.name)


def _new_mail_after(brain: Brain, item: Timer, status: InboxStatus) -> int | None:
    """The highest UID triage has already seen or been asked to read, or None on the first
    look, which only notes where the inbox is."""
    row = brain.conn.execute(
        "SELECT max(uid) AS top FROM messages WHERE account = ? AND folder = ? AND uidvalidity = ?",
        (ACCOUNT, status.folder, status.uidvalidity),
    ).fetchone()
    ledger_top: int | None = row["top"]
    seen_validity = item.state.get("uidvalidity")
    seen_next = item.state.get("uidnext")
    if seen_validity is None or seen_next is None:
        return ledger_top
    if seen_validity != status.uidvalidity:
        return ledger_top or 0  # the inbox was rebuilt: everything in it is new
    return max(int(seen_next) - 1, ledger_top or 0)


def mail_poll(open_mail: Callable[[], MailClient]) -> Poll:
    """A poll of the real inbox: LIST, EXAMINE, and the untagged UIDNEXT. Nothing else."""

    def poll() -> InboxStatus:
        mail = open_mail()
        try:
            inbox = mail.mailboxes().inbox.name
            uidvalidity = mail.open(inbox)
            return InboxStatus(inbox, uidvalidity, mail.uidnext())
        finally:
            mail.close()

    return poll


def run_scheduler(
    brain: Brain,
    config: AppConfig,
    *,
    clock: Clock,
    poll: Poll | None,
    once: bool = False,
    on_tick: Callable[[TickReport], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Tick at the start of every minute until stopped."""
    ensure_timers(brain, config, now=clock())
    while True:
        report = tick(brain, now=clock(), poll=poll)
        if on_tick is not None:
            on_tick(report)
        if once:
            return
        now = clock()
        sleep(60 - now.second - now.microsecond / 1_000_000 + 0.5)


class _LazyRun:
    """A run started only when a tick has something to log, so idle ticks leave no run."""

    def __init__(self, brain: Brain) -> None:
        self._brain = brain
        self.run: Run | None = None

    def get(self) -> Run:
        if self.run is None:
            self.run = self._brain.start_run(RUNTIME_SKILL, dry_run=True)
        return self.run


@contextmanager
def _lazy_run(brain: Brain) -> Iterator[_LazyRun]:
    lazy = _LazyRun(brain)
    try:
        yield lazy
    except BaseException as exc:
        if lazy.run is not None:
            brain.finish_run(lazy.run, RunStatus.FAILED, {"error": type(exc).__name__})
        raise
    if lazy.run is not None:
        brain.finish_run(lazy.run, RunStatus.DONE)
