"""Follow-ups for quiet applications, on the Stage 6 runtime.

Every open application has one follow-up timer, due `quiet_days` after its last activity. News
on the application pushes the timer back; a closed one's timer is put away. When the timer
fires, the scheduler makes an `application_followup` event, and `FollowupJob` checks in code
that the application is still open and still quiet before it reports it, once per quiet spell
(the pointer carries the last activity). The outbox entry says only how many applications need a
follow-up, never which.
"""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.jobsearch import store
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import iso, parse_iso
from hugo.runtime.store import Event, TimerAction, timer

FOLLOWUP_SKILL = "jobs-followup"
TIMER_PREFIX = "application-followup:"
APPLICATION_QUIET = "application_quiet"


def timer_name(app_id: int) -> str:
    return f"{TIMER_PREFIX}{app_id}"


def quiet_pointer(app: store.Application) -> str:
    return f"application:{app.id}:{app.last_activity}"


def quiet_since(app: store.Application, *, quiet_days: int) -> datetime:
    return parse_iso(app.last_activity) + timedelta(days=quiet_days)


def schedule_followups(brain: Brain, run: Run, *, quiet_days: int, now: datetime) -> int:
    """Set, move, or put away each application's follow-up timer. Returns how many changed."""
    changed = 0
    for app in store.applications(brain, include_merged=True):
        name = timer_name(app.id)
        current = timer(brain, name)
        if not app.open:
            if current is not None and current.status == "active":
                _set(brain, run, name, status="done", due=current.next_due, app=app, now=now)
                changed += 1
            continue
        due = iso(quiet_since(app, quiet_days=quiet_days))
        if current is None:
            brain.conn.execute(
                "INSERT INTO timers (name, kind, action, next_due, status, state, created_at, "
                "updated_at) VALUES (?, 'followup', ?, ?, 'active', ?, ?, ?)",
                (
                    name,
                    TimerAction.APPLICATION_FOLLOWUP,
                    due,
                    _state(app),
                    iso(now),
                    iso(now),
                ),
            )
            _log(brain, run, name, "followup_added", due)
            changed += 1
        elif current.state.get("last_activity") != app.last_activity:
            _set(brain, run, name, status="active", due=due, app=app, now=now)
            changed += 1
    return changed


def _state(app: store.Application) -> str:
    return json.dumps({"application": app.id, "last_activity": app.last_activity}, sort_keys=True)


def _set(
    brain: Brain,
    run: Run,
    name: str,
    *,
    status: str,
    due: str | None,
    app: store.Application,
    now: datetime,
) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE timers SET status = ?, next_due = ?, state = ?, updated_at = ? WHERE name = ?",
            (status, due, _state(app), iso(now), name),
        )
        _log(brain, run, name, "followup_moved" if status == "active" else "followup_dropped", due)


def _log(brain: Brain, run: Run, name: str, change: str, due: str | None) -> None:
    brain.log(
        run,
        LogKind.MEMORY_CHANGE,
        Actor.CODE,
        item_ref=f"timer:{name}",
        data={"change": change, "next_due": due},
    )


class FollowupJob:
    """Reports applications whose follow-up timer fired and that are still quiet."""

    skill = FOLLOWUP_SKILL

    def __init__(self, config: AppConfig) -> None:
        self._quiet_days = config.jobs.quiet_days

    @property
    def dry_run(self) -> bool:
        return True

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        quiet: list[str] = []
        for event in events:
            name = str(event.payload.get("timer", ""))
            ident = name.removeprefix(TIMER_PREFIX)
            if not name.startswith(TIMER_PREFIX) or not ident.isdigit():
                raise JobFailedError("a follow-up event names no application")
            try:
                app = store.live_application(brain, int(ident))
            except store.JobsError:
                app = None
            due = str(event.payload.get("due", ""))
            if not due:
                raise JobFailedError("a follow-up event has no due time")
            # News since the timer was set makes the application due later than this timer.
            still = (
                app is not None
                and app.open
                and quiet_since(app, quiet_days=self._quiet_days) <= parse_iso(due)
            )
            brain.log(
                run,
                LogKind.DECISION,
                Actor.CODE,
                item_ref=f"application:{ident}",
                data={"followup": "quiet" if still else "not_quiet"},
            )
            if still and app is not None:
                quiet.append(quiet_pointer(app))
        return JobResult(quiet_applications=quiet, counts={"followups": len(quiet)})
