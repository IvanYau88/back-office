"""Stage 6a, the always-on runtime: timers, events, the lease, batches, retries, and crashes.

Everything runs against a fake clock, `FakeImap`, and a fake Ollama: nothing here waits for a
real minute or reaches a server.
"""

import http.client
import io
import json
import os
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from hugo.brain.db import BrainError
from hugo.brain.health import model_health
from hugo.brain.mailstate import MessageRecord, messages, record_message
from hugo.brain.store import Brain, Run, UnsafeLogDataError
from hugo.cli import main
from hugo.config import AppConfig, ConfigError, NotifyChannel, NotifyConfig, RuntimeConfig
from hugo.jobsearch import store as jobs_store
from hugo.mail.imap import MailClient, MailError
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.notify.discord import DiscordBot
from hugo.notify.dispatch import dispatch
from hugo.runtime import store
from hugo.runtime.clock import iso, next_daily
from hugo.runtime.jobs import JobResult, TriageJob
from hugo.runtime.scheduler import (
    MONEY_BRIEF_TIMER,
    MONEY_DAILY_TIMER,
    NIGHTLY_TIMER,
    NOTES_TIMER,
    POLL_TIMER,
    InboxStatus,
    ensure_timers,
    mail_poll,
    tick,
)
from hugo.runtime.store import EventKind, EventStatus, LeaseLostError
from hugo.runtime.worker import LeaseHeldError, Worker
from hugo.triage.pipeline import NewMail, TriagePlan, triage_in_run
from tests.discord_fakes import CHANNEL, OWNER, FakeDiscord, token
from tests.fakes import TEST_KEY, FakeOllama, model_config
from tests.mail_fakes import FakeImap, raw_email
from tests.test_cli import CONFIG
from tests.test_triage_pipeline import ANSWERS, REPO_SKILLS, make_world

CHICAGO = ZoneInfo("America/Chicago")


@dataclass
class FakeClock:
    now: datetime = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class Killed(BaseException):
    """Stands in for kill -9: nothing below catches it, so nothing is finished or rolled back."""


def runtime_config(config: AppConfig, **changes: Any) -> AppConfig:
    runtime = replace(RuntimeConfig(time_zone="America/Chicago", nightly_triage="02:30"), **changes)
    return replace(config, runtime=runtime)


def log_changes(brain: Brain, change: str) -> list[dict[str, Any]]:
    rows = brain.conn.execute(
        "SELECT item_ref, data FROM raw_log WHERE json_extract(data, '$.change') = ? ORDER BY id",
        (change,),
    ).fetchall()
    return [{"item_ref": row["item_ref"], **json.loads(row["data"])} for row in rows]


# --- the clock and time zones -------------------------------------------------------------


def test_a_daily_time_is_the_owners_wall_clock_across_daylight_saving() -> None:
    before = datetime(2026, 3, 7, 12, 0, tzinfo=UTC)
    on_saturday = next_daily(23, 0, CHICAGO, before)
    on_sunday = next_daily(23, 0, CHICAGO, on_saturday)
    assert iso(on_saturday) == "2026-03-08T05:00:00Z"  # 23:00 CST is UTC-6
    assert iso(on_sunday) == "2026-03-09T04:00:00Z"  # 23:00 CDT is UTC-5
    assert on_sunday.astimezone(CHICAGO).hour == 23


def test_a_time_skipped_by_spring_forward_runs_an_hour_later_once() -> None:
    due = next_daily(2, 30, CHICAGO, datetime(2026, 3, 8, 6, 0, tzinfo=UTC))
    assert due.astimezone(CHICAGO).strftime("%m-%d %H:%M %Z") == "03-08 03:30 CDT"
    after = next_daily(2, 30, CHICAGO, due)
    assert after.astimezone(CHICAGO).strftime("%m-%d %H:%M %Z") == "03-09 02:30 CDT"


def test_a_time_repeated_by_fall_back_runs_once() -> None:
    due = next_daily(1, 30, CHICAGO, datetime(2026, 11, 1, 5, 0, tzinfo=UTC))
    assert iso(due) == "2026-11-01T06:30:00Z"  # the first 01:30, still CDT
    again = next_daily(1, 30, CHICAGO, due)
    assert iso(again) == "2026-11-02T07:30:00Z"  # not the second 01:30 the same night


def test_the_runtime_config_is_checked() -> None:
    with pytest.raises(ConfigError, match="time zone"):
        RuntimeConfig(time_zone="Mars/Olympus")
    with pytest.raises(ConfigError, match="HH:MM"):
        RuntimeConfig(nightly_triage="2:30")
    with pytest.raises(ConfigError, match="poll_minutes"):
        RuntimeConfig(poll_minutes=0)


# --- the scheduler ------------------------------------------------------------------------


@pytest.fixture
def brain(tmp_path: Path) -> Brain:
    return Brain.open(tmp_path / "state.db")


def test_default_timers_are_added_once_in_utc_from_the_owners_time(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock(datetime(2026, 12, 15, 20, 0, tzinfo=UTC))  # 14:00 in Chicago
    ensure_timers(brain, runtime_config(config), now=clock())
    ensure_timers(brain, runtime_config(config), now=clock() + timedelta(hours=1))
    nightly = store.timer(brain, NIGHTLY_TIMER)
    assert nightly is not None
    assert nightly.next_due == "2026-12-16T08:30:00Z"  # 02:30 CST
    assert (
        len(log_changes(brain, "timer_added")) == 5
    )  # triage, poll, notes, two for money
    ensure_timers(brain, runtime_config(config, nightly_triage="03:15"), now=clock())
    changed = store.timer(brain, NIGHTLY_TIMER)
    assert changed is not None
    assert changed.next_due == "2026-12-16T09:15:00Z"
    assert len(log_changes(brain, "timer_changed")) == 1


def test_a_schedule_missed_while_the_pc_was_off_fires_once(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock(datetime(2026, 12, 15, 20, 0, tzinfo=UTC))
    ensure_timers(brain, runtime_config(config), now=clock())
    clock.advance(days=4, hours=2)  # off for four nightly runs
    report = tick(brain, now=clock(), poll=None)
    assert sorted(report.fired) == sorted(
        [NIGHTLY_TIMER, NOTES_TIMER, MONEY_DAILY_TIMER, MONEY_BRIEF_TIMER]
    )
    assert sorted(e.kind for e in store.events(brain)) == sorted(
        [
            EventKind.TRIAGE_NIGHTLY,
            EventKind.NOTES_NIGHTLY,
            EventKind.MONEY_DAILY,
            EventKind.MONEY_BRIEF,
        ]
    )  # each once, not once per missed day
    fired = log_changes(brain, "timer_fired")
    assert next(f for f in fired if f["item_ref"] == f"timer:{NIGHTLY_TIMER}")["missed"] == 3
    nightly = store.timer(brain, NIGHTLY_TIMER)
    assert nightly is not None
    assert nightly.next_due == "2026-12-20T08:30:00Z"
    assert tick(brain, now=clock(), poll=None).fired == []
    assert len(store.events(brain)) == 4


def test_an_idle_tick_leaves_no_run(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())
    runs = brain.conn.execute("SELECT count(*) FROM runs").fetchone()[0]
    clock.advance(minutes=1)
    tick(brain, now=clock(), poll=lambda: InboxStatus("INBOX", 7, 500))  # the first look
    clock.advance(minutes=5)
    tick(brain, now=clock(), poll=lambda: InboxStatus("INBOX", 7, 500))  # nothing new
    assert brain.conn.execute("SELECT count(*) FROM runs").fetchone()[0] == runs
    poll = store.timer(brain, POLL_TIMER)
    assert poll is not None
    assert poll.state == {"folder": "INBOX", "uidnext": 500, "uidvalidity": 7}


def test_a_followup_fires_once_and_is_done(brain: Brain) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        store.add_followup(
            brain,
            run,
            name="recheck",
            action=store.TimerAction.TRIAGE_NIGHTLY,
            due=clock() + timedelta(minutes=30),
            now=clock(),
        )
    clock.advance(hours=1)
    assert tick(brain, now=clock(), poll=None).fired == ["recheck"]
    followup = store.timer(brain, "recheck")
    assert followup is not None
    assert followup.status == "done"
    assert tick(brain, now=clock(), poll=None).fired == []


def test_new_mail_makes_one_event_per_batch(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())
    inbox = {"next": 500}

    def poll() -> InboxStatus:
        return InboxStatus("INBOX", 7, inbox["next"])

    tick(brain, now=clock(), poll=poll)
    assert store.events(brain) == []  # the first look only notes where the inbox is
    inbox["next"] = 503
    clock.advance(minutes=5)
    tick(brain, now=clock(), poll=poll)
    clock.advance(minutes=5)
    tick(brain, now=clock(), poll=poll)  # the same UIDNEXT: nothing new
    (event,) = store.events(brain)
    assert event.kind is EventKind.NEW_MAIL
    assert event.payload == {"folder": "INBOX", "uidvalidity": 7, "after_uid": 499, "uidnext": 503}
    inbox["next"] = 504
    clock.advance(minutes=5)
    tick(brain, now=clock(), poll=poll)
    assert store.events(brain)[-1].payload["after_uid"] == 502  # UIDs below 503 are covered


def test_the_ledger_counts_as_already_seen(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())
    with brain.run("yahoo-triage", dry_run=True) as run:
        record_message(brain, run, _record(uid=510))
    tick(brain, now=clock(), poll=lambda: InboxStatus("INBOX", 7, 515))
    (event,) = store.events(brain)
    assert event.payload["after_uid"] == 510


def test_a_rebuilt_inbox_is_one_new_batch(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())
    tick(brain, now=clock(), poll=lambda: InboxStatus("INBOX", 7, 500))
    clock.advance(minutes=5)
    tick(brain, now=clock(), poll=lambda: InboxStatus("INBOX", 8, 40))
    (event,) = store.events(brain)
    assert event.payload == {"folder": "INBOX", "uidvalidity": 8, "after_uid": 0, "uidnext": 40}


def test_a_failed_poll_is_kept_on_the_timer_and_not_logged(brain: Brain, config: AppConfig) -> None:
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())

    def offline() -> InboxStatus:
        raise MailError("cannot connect")

    report = tick(brain, now=clock(), poll=offline)
    assert report.poll_error == "MailError"
    poll = store.timer(brain, POLL_TIMER)
    assert poll is not None
    assert poll.state["last_error"] == "MailError"
    assert poll.next_due == iso(clock() + timedelta(minutes=5))


def test_the_real_poll_reads_only_examine_and_uidnext() -> None:
    imap = FakeImap()
    imap.add("INBOX", raw_email(), sender="a@b.example")
    status = mail_poll(lambda: MailClient(imap, live=False))()
    assert status == InboxStatus("INBOX", imap.uidvalidity, 102)
    assert [c.split()[0] for c in imap.commands] == ["LIST", "EXAMINE", "LOGOUT"]
    assert imap.changes() == []


# --- events -------------------------------------------------------------------------------


def test_an_event_is_deduplicated_on_its_source_id(brain: Brain) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        first = _add(brain, run, clock, source_id="INBOX:7:503")
        second = _add(brain, run, clock, source_id="INBOX:7:503")
    assert first is not None
    assert second is None
    assert len(store.events(brain)) == 1
    assert len(log_changes(brain, "event_added")) == 1


def test_a_payload_is_ids_and_counts_only(brain: Brain) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run, pytest.raises(UnsafeLogDataError):
        store.add_event(
            brain,
            run,
            source="mail",
            source_id="x",
            kind=EventKind.NEW_MAIL,
            payload={"body": "hello"},
            now=clock(),
        )


# --- the worker ---------------------------------------------------------------------------


@dataclass
class RecordingJob:
    skill: str = "yahoo-triage"
    batches: list[list[int]] = field(default_factory=list)
    fail: Exception | BaseException | None = None
    needs_owner: list[tuple[str, str]] = field(default_factory=list)

    def __call__(self, brain: Brain, run: Run, events: Any, *, earlier: Any) -> JobResult:
        self.batches.append([e.id for e in events])
        if self.fail is not None:
            raise self.fail
        return JobResult(needs_owner=list(self.needs_owner), counts={"emails": 0})


def make_worker(
    brain: Brain, config: AppConfig, job: Any, clock: FakeClock, *, holder: str, pid: int | None
) -> Worker:
    return Worker(
        brain,
        runtime_config(config),
        {EventKind.TRIAGE_NIGHTLY: job, EventKind.NEW_MAIL: job},
        clock=clock,
        holder=holder,
        pid=pid,
    )


def test_one_worker_at_a_time_and_a_stale_lease_is_taken_over(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    job = RecordingJob()
    first = make_worker(brain, config, job, clock, holder="first", pid=os.getpid())
    assert first.start() == "new"
    second = make_worker(brain, config, job, clock, holder="second", pid=os.getpid())
    with pytest.raises(LeaseHeldError):
        second.start()
    clock.advance(seconds=91)  # the first worker's heartbeat stopped
    assert second.start() == "taken_over:expired"
    with pytest.raises(LeaseLostError):
        first.run_once()
    taken = log_changes(brain, "lease_taken")
    assert [(t["how"], t["previous"]) for t in taken] == [
        ("new", None),
        ("taken_over:expired", "first"),
    ]


def test_a_lease_whose_process_is_gone_is_taken_over_at_once(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    job = RecordingJob()
    dead = make_worker(brain, config, job, clock, holder="dead", pid=_dead_pid())
    dead.start()
    alive = make_worker(brain, config, job, clock, holder="alive", pid=os.getpid())
    assert alive.start() == "taken_over:process_gone"


def test_pending_events_run_as_one_batch_and_are_done_after_the_commit(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        ids = [_add(brain, run, clock, source_id=f"INBOX:7:{n}") for n in (501, 502, 503)]
    job = RecordingJob()
    worker = make_worker(brain, config, job, clock, holder="w", pid=os.getpid())
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done"
    assert job.batches == [ids]
    assert {e.status for e in store.events(brain)} == {EventStatus.DONE}
    run_row = brain.conn.execute("SELECT * FROM runs WHERE id = ?", (report.run_id,)).fetchone()
    assert run_row["status"] == "done"
    assert worker.run_once() is None
    assert len(log_changes(brain, "event_done")) == 3


def test_a_failing_event_is_retried_up_to_the_cap_then_needs_the_owner(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        event_id = _add(brain, run, clock, source_id="INBOX:7:501")
    job = RecordingJob(fail=RuntimeError("the server is down"))
    worker = make_worker(brain, config, job, clock, holder="w", pid=os.getpid())
    worker.start()
    for _ in range(3):
        report = worker.run_once()
        assert report is not None
        assert report.status == "failed"
        assert worker.run_once() is None  # it waits before the retry
        clock.advance(minutes=4)
        assert worker.run_once() is None
        clock.advance(minutes=16)
    event = store.event(brain, event_id or 0)
    assert event.status is EventStatus.NEEDS_OWNER
    assert event.attempts == 3
    assert worker.run_once() is None
    (item,) = store.outbox(brain, pending_only=True)
    assert item.text == "A Hugo job kept failing and needs you: run hugo runtime status"
    assert (
        brain.conn.execute(
            "SELECT count(*) FROM raw_log WHERE kind = 'needs_owner' AND item_ref = ?",
            (f"event:{event_id}",),
        ).fetchone()[0]
        == 1
    )


def test_an_owner_retry_gives_one_more_attempt_and_keeps_the_history(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        event_id = _add(brain, run, clock, source_id="INBOX:7:501") or 0
    job = RecordingJob(fail=RuntimeError("the server is down"))
    worker = make_worker(brain, config, job, clock, holder="w", pid=os.getpid())
    worker.start()
    for _ in range(3):
        assert worker.run_once() is not None
        clock.advance(minutes=61)
    assert store.event(brain, event_id).status is EventStatus.NEEDS_OWNER

    with brain.run("runtime", dry_run=True) as run:
        again = store.retry_event(brain, run, event_id, now=clock())
    assert (again.status, again.attempts, again.last_error) == (
        EventStatus.PENDING,
        3,
        "RuntimeError",
    )
    (entry,) = log_changes(brain, "event_retried")
    assert entry == {
        "change": "event_retried",
        "attempts": 3,
        "error": "RuntimeError",
        "item_ref": f"event:{event_id}",
    }
    assert (
        brain.conn.execute(
            "SELECT actor FROM raw_log WHERE data LIKE '%event_retried%'"
        ).fetchone()[0]
        == "owner"
    )

    report = worker.run_once()  # one more try, and a failure goes straight back to the owner
    assert report is not None
    assert report.needs_owner_events == [event_id]
    assert store.event(brain, event_id).attempts == 4
    with brain.run("runtime", dry_run=True) as run:
        store.retry_event(brain, run, event_id, now=clock())
    job.fail = None
    report = worker.run_once()
    assert report is not None
    assert report.status == "done"
    assert store.event(brain, event_id).status is EventStatus.DONE
    attempts = brain.conn.execute(
        "SELECT attempt FROM event_runs WHERE event_id = ? ORDER BY attempt", (event_id,)
    ).fetchall()
    assert [row[0] for row in attempts] == [1, 2, 3, 4, 5]


def test_only_a_stuck_event_of_a_safe_kind_can_be_retried(brain: Brain) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        pending = _add(brain, run, clock, source_id="INBOX:7:501") or 0
        approved = (
            store.add_event(
                brain,
                run,
                source="owner",
                source_id="action:1",
                kind=EventKind.ACTION_APPROVED,
                payload={"action": 1},
                now=clock(),
            )
            or 0
        )
        brain.conn.execute(
            "UPDATE events SET status = 'needs_owner', attempts = 3, done_at = ? WHERE id = ?",
            (iso(clock()), approved),
        )
        with pytest.raises(BrainError, match="not needs_owner"):
            store.retry_event(brain, run, pending, now=clock())
        with pytest.raises(BrainError, match="never retried"):
            store.retry_event(brain, run, approved, now=clock())
    assert store.event(brain, approved).status is EventStatus.NEEDS_OWNER


def test_an_event_that_kills_the_worker_every_time_still_reaches_the_owner(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        event_id = _add(brain, run, clock, source_id="INBOX:7:501")
    job = RecordingJob(fail=Killed())
    for attempt in range(3):
        worker = make_worker(brain, config, job, clock, holder=f"w{attempt}", pid=_dead_pid())
        worker.start()
        with pytest.raises(Killed):
            worker.run_once()
    last = make_worker(brain, config, job, clock, holder="last", pid=os.getpid())
    last.start()  # the third crash was the last attempt
    assert store.event(brain, event_id or 0).status is EventStatus.NEEDS_OWNER
    assert (
        brain.conn.execute("SELECT count(*) FROM runs WHERE status = 'running'").fetchone()[0] == 0
    )


def test_a_worker_that_lost_its_lease_cannot_mark_events_done(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        event_id = _add(brain, run, clock, source_id="INBOX:7:501")
    holder = {"worker": None}

    def slow(brain_: Brain, run_: Run, events: Any, *, earlier: Any) -> JobResult:
        clock.advance(seconds=200)  # the lease expires during the job
        other = make_worker(brain, config, RecordingJob(), clock, holder="new", pid=os.getpid())
        other.start()
        holder["worker"] = other  # type: ignore[assignment]
        return JobResult()

    stale = make_worker(brain, config, _job(slow), clock, holder="stale", pid=os.getpid())
    stale.start()
    with pytest.raises(LeaseLostError):
        stale.run_once()
    event = store.event(brain, event_id or 0)
    assert event.status is EventStatus.PENDING  # the new holder retries it
    assert log_changes(brain, "event_done") == []


def test_nothing_new_for_the_owner_is_a_logged_outcome_and_nothing_is_told_twice(
    brain: Brain, config: AppConfig
) -> None:
    clock = FakeClock()
    job = RecordingJob(needs_owner=[("yahoo:INBOX:7:501", "<a@b>")])
    worker = make_worker(brain, config, job, clock, holder="w", pid=os.getpid())
    worker.start()
    with brain.run("runtime", dry_run=True) as run:
        _add(brain, run, clock, source_id="INBOX:7:502")
    worker.run_once()
    with brain.run("runtime", dry_run=True) as run:
        _add(brain, run, clock, source_id="INBOX:7:503")
    worker.run_once()
    (item,) = store.outbox(brain, pending_only=True)
    assert item.text == "1 email needs you, check Hugo"
    outcomes = brain.conn.execute(
        "SELECT data FROM raw_log WHERE kind = 'outcome' AND data LIKE '%nothing_to_send%'"
    ).fetchall()
    assert len(outcomes) == 1


# --- triage through the worker, with crashes ----------------------------------------------


@dataclass
class TriageWorld:
    imap: FakeImap
    ollama: KillingOllama
    brain: Brain
    config: AppConfig
    clock: FakeClock

    def job(self) -> TriageJob:
        return TriageJob(
            self.config,
            open_mail=lambda: MailClient(self.imap, live=False),
            open_model=lambda brain: ModelClient(
                make_backend(model_config(self.ollama, name=self.ollama.name)),
                max_retries=2,
                boundary_key=TEST_KEY,
                brain=brain,
                traces=TraceWriter(self.config.paths.traces_dir),
            ),
        )

    def worker(self, holder: str, *, job: Any = None, pid: int | None = None) -> Worker:
        triage = job or self.job()
        return Worker(
            self.brain,
            self.config,
            {EventKind.TRIAGE_NIGHTLY: triage, EventKind.NEW_MAIL: triage},
            clock=self.clock,
            holder=holder,
            pid=os.getpid() if pid is None else pid,
        )

    def decisions(self) -> dict[str, int]:
        rows = self.brain.conn.execute(
            "SELECT item_ref, count(*) AS n FROM raw_log WHERE kind = 'decision' GROUP BY item_ref"
        ).fetchall()
        return {row["item_ref"]: row["n"] for row in rows}


def triage_world(tmp_path: Path, config: AppConfig) -> TriageWorld:
    world = make_world(tmp_path, ANSWERS)
    world.brain.close()
    ollama = KillingOllama(answers=world.ollama.answers)
    configured = runtime_config(
        replace(config, paths=replace(config.paths, skills_dir=REPO_SKILLS, data_dir=tmp_path)),
    )
    configured = replace(
        configured, triage=replace(configured.triage, inbox_limit=10, spam_limit=10)
    )
    brain = Brain.open(tmp_path / "state.db")
    return TriageWorld(world.imap, ollama, brain, configured, FakeClock())


def nightly(world: TriageWorld) -> int:
    with world.brain.run("runtime", dry_run=True) as run:
        event_id = store.add_event(
            world.brain,
            run,
            source="timer",
            source_id=f"{NIGHTLY_TIMER}@2026-12-16T08:30:00Z",
            kind=EventKind.TRIAGE_NIGHTLY,
            payload={"timer": NIGHTLY_TIMER, "due": "2026-12-16T08:30:00Z"},
            now=world.clock(),
        )
    assert event_id is not None
    return event_id


def test_nightly_triage_runs_the_dry_run_triage_through_the_worker(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    event_id = nightly(world)
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report
    assert report.counts == {"emails": 6, "skipped": 0, "actions_proposed": 4, "job_emails": 0}
    assert store.event(world.brain, event_id).status is EventStatus.DONE
    assert world.imap.changes() == []  # a dry run: EXAMINE only, no SELECT and no MOVE
    assert all(n == 1 for n in world.decisions().values())
    assert len(world.decisions()) == 6


def test_a_worker_killed_during_a_model_call_retries_once_and_repeats_nothing(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    event_id = nightly(world)
    world.ollama.kill_at = 2  # the third model call never returns
    crashed = world.worker("crashed", pid=_dead_pid())
    crashed.start()
    with pytest.raises(Killed):
        crashed.run_once()
    restarted = world.worker("restarted")
    restarted.start()
    report = restarted.run_once()
    assert report is not None
    assert report.status == "done", report
    event = store.event(world.brain, event_id)
    assert event.status is EventStatus.DONE
    assert event.attempts == 2
    assert all(n == 1 for n in world.decisions().values()), world.decisions()
    assert len(world.decisions()) == 6
    assert report.counts["skipped"] == 3  # the newsletter, settled by code, and two answers
    assert world.ollama.answers == []  # every scripted answer was asked for exactly once
    lost = world.brain.conn.execute(
        "SELECT count(*) FROM runs WHERE status = 'failed' AND id IN "
        "(SELECT run_id FROM event_runs WHERE event_id = ? AND attempt = 1)",
        (event_id,),
    ).fetchone()[0]
    assert lost == 1


def test_job_tracking_runs_after_the_nightly_triage_and_sets_a_followup(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    world.ollama.answers[0] = json.dumps({"label": "important"})  # Dana's pitch
    world.ollama.answers += [
        json.dumps({"match": "new"}),
        json.dumps({"company_quote": "", "role_quote": ""}),
        json.dumps({"stage": "no_change"}),
    ]
    nightly(world)
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report
    assert report.counts["job_emails"] == 1
    (app,) = jobs_store.applications(world.brain)
    assert (app.company, app.stage) == ("Growthco", "applied")
    assert store.timer(world.brain, f"application-followup:{app.id}") is not None
    assert world.imap.changes() == []
    assert world.ollama.answers == []


def test_job_tracking_logs_in_afresh_after_a_long_triage(tmp_path: Path, config: AppConfig) -> None:
    """2026-12-18: the server dropped a login that sat idle through 148 model answers, so a
    batch failed with MailError after all its triage. Tracking now opens its own login."""
    world = triage_world(tmp_path, config)
    nightly(world)
    opened: list[ClosingMail] = []

    def open_mail() -> MailClient:
        assert all(client.closed for client in opened), "the triage's login is still open"
        opened.append(ClosingMail(world.imap, live=False))
        return opened[-1]

    job = TriageJob(
        world.config,
        open_mail=open_mail,
        open_model=world.job()._open_model,
    )
    worker = world.worker("w", job=job)
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report
    assert len(opened) == 2
    assert all(client.closed for client in opened)


class ClosingMail(MailClient):
    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


def test_a_worker_killed_after_the_work_but_before_the_commit_repeats_nothing(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    event_id = nightly(world)
    real = world.job()

    def then_killed(brain: Brain, run: Run, events: Any, *, earlier: Any) -> JobResult:
        real(brain, run, events, earlier=earlier)
        raise Killed

    crashed = world.worker("crashed", job=_job(then_killed), pid=_dead_pid())
    crashed.start()
    with pytest.raises(Killed):
        crashed.run_once()
    assert store.event(world.brain, event_id).status is EventStatus.RUNNING
    restarted = world.worker("restarted")
    restarted.start()
    report = restarted.run_once()
    assert report is not None
    assert report.status == "done"
    assert report.counts == {"emails": 0, "skipped": 6, "actions_proposed": 0, "job_emails": 0}
    assert store.event(world.brain, event_id).attempts == 2
    assert all(n == 1 for n in world.decisions().values())
    assert len(world.decisions()) == 6


def test_a_new_mail_event_reads_only_the_new_uids(tmp_path: Path, config: AppConfig) -> None:
    world = triage_world(tmp_path, config)
    uid = world.imap.add("INBOX", raw_email(message_id="<late@x.example>"), sender="a@b.example")
    world.ollama.answers = [json.dumps({"label": "personal"})]
    with world.brain.run("runtime", dry_run=True) as run:
        store.add_event(
            world.brain,
            run,
            source="mail",
            source_id=f"INBOX:{world.imap.uidvalidity}:{uid + 1}",
            kind=EventKind.NEW_MAIL,
            payload={
                "folder": "INBOX",
                "uidvalidity": world.imap.uidvalidity,
                "after_uid": uid - 1,
                "uidnext": uid + 1,
            },
            now=world.clock(),
        )
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report
    assert list(world.decisions()) == [f"yahoo:INBOX:{world.imap.uidvalidity}:{uid}"]


def test_model_errors_fail_the_attempt_so_the_event_is_retried(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    event_id = nightly(world)
    world.ollama.answers = [{"error": "model is loading"}] * 40
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "failed"
    assert report.error == "JobFailedError"
    assert store.event(world.brain, event_id).status is EventStatus.PENDING


def test_a_server_without_the_model_is_named_in_the_log_and_the_health(
    tmp_path: Path, config: AppConfig
) -> None:
    """The outage of 2026-12-17: an empty Ollama held the port, and every run said only
    "ModelError". Now the event, the worker's report and the model's health name the cause,
    and the next run that finds the model clears it."""
    world = triage_world(tmp_path, config)
    event_id = nightly(world)
    world.ollama.listed = ()
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.error is not None
    assert report.error.startswith("ModelMissingError: the server on 127.0.0.1:")
    assert report.error.endswith(
        "has no model gemma4:12b-it-q4_K_M (it lists no models); another Ollama may hold the "
        "port, or run `ollama pull gemma4:12b-it-q4_K_M`"
    )
    assert store.event(world.brain, event_id).last_error == report.error
    health = model_health(world.brain.conn)
    assert health is not None
    assert not health.ok
    assert health.cause == report.error
    assert [e["change"] for e in log_changes(world.brain, "event_retry")] == ["event_retry"]

    world.ollama.listed = None
    world.clock.advance(minutes=6)
    report = worker.run_once()
    assert report is not None
    assert report.status == "done"
    health = model_health(world.brain.conn)
    assert health is not None
    assert health.ok


def test_instructions_are_loaded_every_run_and_only_their_size_logged(
    tmp_path: Path, config: AppConfig
) -> None:
    world = triage_world(tmp_path, config)
    world.config.paths.instructions.write_text("Be brief.\n")
    nightly(world)
    worker = world.worker("w")
    worker.start()
    worker.run_once()
    row = world.brain.conn.execute(
        "SELECT data FROM raw_log WHERE json_extract(data, '$.instructions') IS NOT NULL"
    ).fetchone()
    data = json.loads(row["data"])
    assert data["instructions"] == "loaded"
    assert data["bytes"] == 10
    assert "Be brief" not in row["data"]


# --- the move guard -----------------------------------------------------------------------


def test_a_live_retry_never_repeats_a_move(tmp_path: Path) -> None:
    world = make_world(tmp_path, ANSWERS, live=True)
    with world.brain.run("yahoo-triage", dry_run=False) as run:
        uid = world.imap.folders["INBOX"][0].uid  # the bill, moved by an earlier attempt
        record_message(
            world.brain,
            run,
            replace(
                _record(uid=uid, folder="INBOX"),
                uidvalidity=world.imap.uidvalidity,
                moved_to="Hugo/Receipts",
            ),
        )
    with world.brain.run("yahoo-triage", dry_run=False) as run:
        triage_in_run(
            world.brain,
            run,
            world.model,
            world.mail,
            world.skill,
            plan=TriagePlan(inbox_limit=10, spam_limit=10, scan_corrections=False),
            history_days=7,
        )
    moved = [c for c in world.imap.commands if c.startswith("UID MOVE")]
    assert not any("Receipts" in c for c in moved), moved
    assert uid in {m.uid for m in world.imap.folders["INBOX"]}
    skipped = world.brain.conn.execute(
        "SELECT data FROM raw_log WHERE json_extract(data, '$.move_skipped') IS NOT NULL"
    ).fetchall()
    assert [json.loads(r["data"])["move_skipped"] for r in skipped] == ["already moved"]


def test_new_mail_ranges_ignore_a_stale_uidvalidity(tmp_path: Path) -> None:
    world = make_world(tmp_path, ["personal"] * 10)
    with world.brain.run("yahoo-triage", dry_run=True) as run:
        report = triage_in_run(
            world.brain,
            run,
            world.model,
            world.mail,
            world.skill,
            plan=TriagePlan(
                inbox_limit=2,
                spam_limit=0,
                newest=False,
                new_mail=(NewMail(uidvalidity=1, after_uid=500, uidnext=600),),
                scan_corrections=False,
            ),
            history_days=7,
        )
    assert len(report.emails) == 2  # a rebuilt inbox: the newest, never the old range


# --- helpers ------------------------------------------------------------------------------


@dataclass
class KillingOllama(FakeOllama):
    """A fake Ollama that kills the worker while it waits for chat answer `kill_at` (0-based)."""

    kill_at: int | None = None
    chats_seen: int = 0

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        if path == "/api/chat":
            self.chats_seen += 1
            if self.kill_at is not None and self.chats_seen - 1 == self.kill_at:
                self.kill_at = None
                raise Killed
        return super().__call__(method, path, body)


def _job(function: Any) -> Any:
    @dataclass
    class Wrapped:
        skill: str = "yahoo-triage"

        def __call__(self, brain: Brain, run: Run, events: Any, *, earlier: Any) -> JobResult:
            return function(brain, run, events, earlier=earlier)  # type: ignore[no-any-return]

    return Wrapped()


def _add(brain: Brain, run: Run, clock: FakeClock, *, source_id: str) -> int | None:
    uidnext = int(source_id.rsplit(":", 1)[-1])
    return store.add_event(
        brain,
        run,
        source="mail",
        source_id=source_id,
        kind=EventKind.NEW_MAIL,
        payload={"folder": "INBOX", "uidvalidity": 7, "after_uid": uidnext - 2, "uidnext": uidnext},
        now=clock(),
    )


def _record(*, uid: int, folder: str = "INBOX") -> MessageRecord:
    return MessageRecord(
        folder=folder,
        uidvalidity=7,
        uid=uid,
        message_id=f"<{uid}@x.example>",
        in_reply_to="",
        sender="a@b.example",
        sent_at="",
        label="personal",
        status="labelled",
        decided_by="model",
        planned_folder=None,
        moved_to=None,
    )


def _dead_pid() -> int:
    """A pid that no process has: the highest possible, which Linux never hands out."""
    return 4_194_304


# --- the commands -------------------------------------------------------------------------


def test_status_and_outbox_commands(tmp_path: Path, config: AppConfig) -> None:
    path = tmp_path / "hugo.toml"
    path.write_text(
        CONFIG + '\n[runtime]\ntime_zone = "America/Chicago"\nnightly_triage = "02:30"\n'
    )
    brain = Brain.open(tmp_path / "data" / "state.db")
    clock = FakeClock()
    ensure_timers(brain, runtime_config(config), now=clock())
    with brain.run("runtime", dry_run=True) as run:
        store.add_outbox(brain, run, "1 email needs you, check Hugo", reported=[], now=clock())
    brain.close()

    def hugo(*args: str) -> str:
        out = io.StringIO()
        assert main(["--config", str(path), *args], out=out) == 0
        return out.getvalue()

    status = hugo("runtime", "status")
    assert "lease: free" in status
    assert "nightly-triage (schedule, active): next 2026-12-16 02:30 CST" in status
    assert "outbox: 1 to show" in status
    assert "1 email needs you, check Hugo" in hugo("outbox")
    assert hugo("outbox") == "nothing to show\n"
    assert "[shown]" in hugo("outbox", "--all")


def test_the_retry_command_gives_stuck_events_one_more_try(
    tmp_path: Path, config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG)
    brain = Brain.open(tmp_path / "data" / "state.db")
    clock = FakeClock()
    with brain.run("runtime", dry_run=True) as run:
        stuck = [_add(brain, run, clock, source_id=f"INBOX:7:{uid}") or 0 for uid in (501, 503)]
        brain.conn.execute(
            "UPDATE events SET status = 'needs_owner', attempts = 3, last_error = 'ModelError', "
            "done_at = ? WHERE id IN (?, ?)",
            (iso(clock()), *stuck),
        )
    brain.close()
    out = io.StringIO()
    assert main(["--config", str(path), "runtime", "retry", "1", "--all"], out=out) == 1
    assert "name event ids, or --all, not both" in capsys.readouterr().err
    assert main(["--config", str(path), "runtime", "retry", "--all"], out=out) == 0
    assert out.getvalue() == "2 event(s) go back to the worker, one more try each\n"
    brain = Brain.open(tmp_path / "data" / "state.db")
    assert [store.event(brain, i).status for i in stuck] == [EventStatus.PENDING] * 2
    brain.close()


def test_names_and_excerpts_never_reach_raw_log_the_outbox_or_discord(
    tmp_path: Path, config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Triage through the worker keeps each sender's name and an excerpt in the ledger, and the
    notification that follows is built from counts: neither reaches Discord."""
    discord = FakeDiscord()
    monkeypatch.setattr(http.client, "HTTPSConnection", discord.connection)
    world = triage_world(tmp_path, config)
    # Sam's email fails its checks three times, so it needs the owner and a notification goes.
    world.ollama.answers[1:2] = [json.dumps({"label": "bogus"})] * 3
    nightly(world)
    worker = world.worker("w")
    worker.start()
    report = worker.run_once()
    assert report is not None
    assert report.status == "done", report
    shown = {(r.sender_name, r.excerpt) for r in messages(world.brain)}
    assert ("Sam Rivera", "Are you free at 7?") in shown
    sent = dispatch(
        world.brain,
        NotifyConfig(channel=NotifyChannel.DISCORD),
        ZoneInfo("America/Chicago"),
        sender=DiscordBot(token(), channel=CHANNEL, owner=OWNER, timeout=5.0, sleep=lambda s: None),
        holder="w",
        now=world.clock(),
    )
    assert sent.status == "sent", sent
    leaks = [text for name, text in shown if text] + [name for name, _ in shown if name]
    stored = json.dumps(
        [
            [tuple(row) for row in world.brain.conn.execute(f"SELECT * FROM {table}")]
            for table in ("raw_log", "outbox", "notify_sends", "events")
        ]
    )
    wire = json.dumps([[r["body"], r["path"]] for r in discord.requests])
    for text in leaks:
        assert text not in stored, text
        assert text not in wire, text
