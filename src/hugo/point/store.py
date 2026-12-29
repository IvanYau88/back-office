"""The `points` table: what the owner asked to be shown, and how it ended. The goal stays in
this table: the event, raw_log, and traces carry only its id. Nothing seen on the screen is
stored anywhere."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.runtime.clock import iso
from hugo.runtime.store import EventKind, add_event

POINT_SKILL = "point-control"
MAX_GOAL = 200


class PointError(ValueError):
    """Why a goal is refused, in words for the owner."""


class PointStatus(StrEnum):
    PENDING = "pending"
    SHOWN = "shown"
    NOT_THERE = "not_there"
    BLOCKED = "blocked"
    FAILED = "failed"


@dataclass(frozen=True)
class Point:
    id: int
    goal: str
    status: PointStatus
    created_at: str


def clean_goal(goal: str, most: int) -> str:
    """The owner's goal as one tidy line, or `PointError`."""
    line = " ".join(goal.split())
    if not line or len(line) > most:
        raise PointError(f"say what you want to do in 1 to {most} characters")
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in line):
        raise PointError("the text holds characters that cannot be shown")
    return line


def add_point(brain: Brain, run: Run, goal: str, *, now: datetime) -> int:
    """Store the goal and the event the worker looks from."""
    line = clean_goal(goal, MAX_GOAL)
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO points (goal, status, created_at) VALUES (?, 'pending', ?)",
            (line, iso(now)),
        )
        point = int(cursor.lastrowid or 0)
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.OWNER,
            item_ref=f"point:{point}",
            data={"change": "point_asked", "chars": len(line)},
        )
        add_event(
            brain,
            run,
            source="owner",
            source_id=f"point:{point}",
            kind=EventKind.POINT_SCREEN,
            payload={"point": point},
            now=now,
        )
    return point


def points(brain: Brain, *, limit: int = 5) -> list[Point]:
    rows = brain.conn.execute(
        "SELECT id, goal, status, created_at FROM points ORDER BY id DESC LIMIT ?", (limit,)
    )
    return [Point(r["id"], r["goal"], PointStatus(r["status"]), r["created_at"]) for r in rows]


def get_point(brain: Brain, point: int) -> Point | None:
    r = brain.conn.execute(
        "SELECT id, goal, status, created_at FROM points WHERE id = ?", (point,)
    ).fetchone()
    return None if r is None else Point(r[0], r[1], PointStatus(r[2]), r[3])


def finish(brain: Brain, run: Run, point: int, status: PointStatus, *, now: datetime) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE points SET status = ?, done_at = ? WHERE id = ? AND status = 'pending'",
            (status.value, iso(now), point),
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"point:{point}",
            data={"change": "point_done", "status": status.value},
        )
