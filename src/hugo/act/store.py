"""The `tasks` table: what the owner asked Hugo to do, how far it is, and how it ended. One task
is open at a time. The goal and the step under way stay in this table: the event, raw_log, and
traces carry only ids and counts. `doing` may name a control on the screen, so the owner can see
what Hugo does and what waits for a yes; it is cleared when the task ends."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.point.store import clean_goal
from hugo.runtime.clock import iso
from hugo.runtime.store import EventKind, add_event

ACT_SKILL = "act-step"
CHECK_SKILL = "act-check"
MAX_TASK = 500
MAX_DOING = 300
LATE_S = 120  # a task the worker comes to later than this is dropped


class TaskStatus(StrEnum):
    PENDING = "pending"
    WORKING = "working"
    ASKING = "asking"
    FINISHED = "finished"
    STUCK = "stuck"
    BLOCKED = "blocked"
    STOPPED = "stopped"
    FAILED = "failed"


OPEN = frozenset({TaskStatus.PENDING, TaskStatus.WORKING, TaskStatus.ASKING})


class TaskOpenError(ValueError):
    """Another task is still under way."""


@dataclass(frozen=True)
class Task:
    id: int
    goal: str
    status: TaskStatus
    doing: str | None
    answer: str | None
    stop: bool
    steps: int
    created_at: str
    done_at: str | None = None


def add_task(brain: Brain, run: Run, goal: str, *, now: datetime, after: int | None = None) -> int:
    """Store the goal and the event the worker starts from. `after` is the task it goes on with."""
    line = clean_goal(goal, MAX_TASK)
    with brain.transaction():
        try:
            cursor = brain.conn.execute(
                "INSERT INTO tasks (goal, status, created_at) VALUES (?, 'pending', ?)",
                (line, iso(now)),
            )
        except sqlite3.IntegrityError:
            raise TaskOpenError("I am still on another task. Stop it first") from None
        task = int(cursor.lastrowid or 0)
        _log(brain, run, Actor.OWNER, task, change="task_asked", chars=len(line))
        add_event(
            brain,
            run,
            source="owner",
            source_id=f"task:{task}",
            kind=EventKind.DO_TASK,
            payload={"task": task} if after is None else {"task": task, "after": after},
            now=now,
        )
    return task


def tasks(brain: Brain, *, limit: int = 5) -> list[Task]:
    rows = brain.conn.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))
    return [_task(r) for r in rows]


def get_task(brain: Brain, task: int) -> Task | None:
    r = brain.conn.execute("SELECT * FROM tasks WHERE id = ?", (task,)).fetchone()
    return None if r is None else _task(r)


def stop_task(brain: Brain, run: Run, task: int, *, now: datetime) -> None:
    """The owner stops it. One the worker has not begun ends here; otherwise the worker sees
    this before its next step."""
    with brain.transaction():
        brain.conn.execute(
            "UPDATE tasks SET stop = 1 WHERE id = ? AND status IN ('working', 'asking')", (task,)
        )
        brain.conn.execute(
            "UPDATE tasks SET status = 'stopped', done_at = ? WHERE id = ? AND status = 'pending'",
            (iso(now), task),
        )
        _log(brain, run, Actor.OWNER, task, change="task_stop_asked")


def answer_task(brain: Brain, run: Run, task: int, step: int, *, yes: bool) -> None:
    """The owner's yes or no to the step that waits. `step` is the one they were shown."""
    with brain.transaction():
        brain.conn.execute(
            "UPDATE tasks SET answer = ? WHERE id = ? AND status = 'asking' AND steps = ? "
            "AND answer IS NULL",
            ("yes" if yes else "no", task, step),
        )
        _log(brain, run, Actor.OWNER, task, change="task_answered", yes=yes)


def progress(
    brain: Brain, run: Run, task: int, status: TaskStatus, doing: str, *, steps: int
) -> None:
    """The step under way, or with `ASKING` the one that waits for the owner's yes."""
    with brain.transaction():
        brain.conn.execute(
            "UPDATE tasks SET status = ?, doing = ?, steps = ?, answer = NULL WHERE id = ?",
            (status.value, doing[:MAX_DOING], steps, task),
        )
        _log(brain, run, Actor.CODE, task, change="task_step", status=status.value, step=steps)


def finish_task(brain: Brain, run: Run, task: int, status: TaskStatus, *, now: datetime) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE tasks SET status = ?, doing = NULL, answer = NULL, done_at = ? "
            "WHERE id = ? AND done_at IS NULL",
            (status.value, iso(now), task),
        )
        _log(brain, run, Actor.CODE, task, change="task_done", status=status.value)


def _log(brain: Brain, run: Run, actor: Actor, task: int, **data: str | int | bool) -> None:
    brain.log(run, LogKind.MEMORY_CHANGE, actor, item_ref=f"task:{task}", data=data)


def _task(r: sqlite3.Row) -> Task:
    return Task(
        r["id"],
        r["goal"],
        TaskStatus(r["status"]),
        r["doing"],
        r["answer"],
        bool(r["stop"]),
        r["steps"],
        r["created_at"],
        r["done_at"],
    )
