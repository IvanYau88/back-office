"""The `questions` table: what the owner asked Ask Hugo, and the answer the worker stored.

The board adds a question and its `ask_question` event; the worker plans, fetches, and
stores the answer; the board draws it. The question's text stays in this table: the event,
raw_log, and the outbox carry only its id.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.runtime.clock import iso
from hugo.runtime.store import EventKind, add_event
from hugo.screens.catalog import check_question
from hugo.screens.tools import Data

INVALID_PLAN = "invalid_plan"
ASK_SKILL = "screen-plan"  # the run a question is asked and answered in


@dataclass(frozen=True)
class Block:
    block: str
    data: Data


@dataclass(frozen=True)
class Answer:
    layout: str
    blocks: list[Block]
    chat: str | None = None  # small talk that code answered (`chat.Chat`); it has no blocks

    def as_json(self) -> dict[str, Any]:
        return {
            "layout": self.layout,
            "blocks": [{"block": b.block, "data": b.data.as_json()} for b in self.blocks],
            **({"chat": self.chat} if self.chat else {}),
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> Answer:
        chat = raw.get("chat")
        return cls(
            layout=str(raw.get("layout", "stack")),
            blocks=[
                Block(str(b["block"]), Data.from_json(b["data"])) for b in raw.get("blocks", [])
            ],
            chat=str(chat) if chat else None,
        )


@dataclass(frozen=True)
class Question:
    id: int
    text: str
    status: str  # pending, answered, or refused
    refusal: str | None
    answer: Answer | None
    summary: str | None  # the reply: the model's, checked against the data, or code's for chat
    created_at: str
    answered_at: str | None
    event_status: str | None  # needs_owner when the worker gave up on it


def add_question(brain: Brain, run: Run, text: str, *, now: datetime) -> int:
    """Store the question and add the event the worker answers it from."""
    line = check_question(text)
    with brain.transaction():  # the question, its event, and their log entries, or none
        cursor = brain.conn.execute(
            "INSERT INTO questions (text, status, created_at) VALUES (?, 'pending', ?)",
            (line, iso(now)),
        )
        question_id = int(cursor.lastrowid or 0)
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.OWNER,
            item_ref=f"question:{question_id}",
            data={"change": "question_asked", "chars": len(line)},
        )
        event_id = add_event(
            brain,
            run,
            source="owner",
            source_id=f"question:{question_id}",
            kind=EventKind.ASK_QUESTION,
            payload={"question": question_id},
            now=now,
        )
        brain.conn.execute(
            "UPDATE questions SET event_id = ? WHERE id = ?", (event_id, question_id)
        )
    return question_id


def question(brain: Brain, question_id: int) -> Question | None:
    row = brain.conn.execute(
        "SELECT q.*, e.status AS event_status FROM questions q "
        "LEFT JOIN events e ON e.id = q.event_id WHERE q.id = ?",
        (question_id,),
    ).fetchone()
    if row is None:
        return None
    return Question(
        id=row["id"],
        text=row["text"],
        status=row["status"],
        refusal=row["refusal"],
        answer=Answer.from_json(json.loads(row["answer"])) if row["answer"] else None,
        summary=row["summary"],
        created_at=row["created_at"],
        answered_at=row["answered_at"],
        event_status=row["event_status"],
    )


def recent(brain: Brain, *, limit: int = 5) -> list[tuple[int, str]]:
    return [
        (row["id"], row["text"])
        for row in brain.conn.execute(
            "SELECT id, text FROM questions ORDER BY id DESC LIMIT ?", (limit,)
        )
    ]


def store_answer(
    brain: Brain,
    run: Run,
    question_id: int,
    *,
    plan: Mapping[str, Any],
    answer: Answer,
    summary: str | None,
    now: datetime,
) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE questions SET status = 'answered', plan = ?, answer = ?, summary = ?, "
            "run_id = ?, answered_at = ? WHERE id = ? AND status = 'pending'",
            (
                json.dumps(plan),
                json.dumps(answer.as_json()),
                summary,
                run.id,
                iso(now),
                question_id,
            ),
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"question:{question_id}",
            data={
                "answer": "answered",
                "blocks": len(answer.blocks),
                "summary": summary is not None,
            },
        )


def store_refusal(
    brain: Brain,
    run: Run,
    question_id: int,
    *,
    refusal: str,
    plan: Mapping[str, Any] | None,
    now: datetime,
) -> None:
    with brain.transaction():
        brain.conn.execute(
            "UPDATE questions SET status = 'refused', refusal = ?, plan = ?, run_id = ?, "
            "answered_at = ? WHERE id = ? AND status = 'pending'",
            (refusal, json.dumps(plan) if plan else None, run.id, iso(now), question_id),
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"question:{question_id}",
            data={"answer": "refused", "refusal": refusal},
        )


def pending(brain: Brain, ids: Sequence[int]) -> list[tuple[int, str]]:
    if not ids:
        return []
    return [
        (row["id"], row["text"])
        for row in brain.conn.execute(
            f"SELECT id, text FROM questions WHERE status = 'pending' "
            f"AND id IN ({','.join('?' * len(ids))}) ORDER BY id",
            list(ids),
        )
    ]


__all__ = [
    "ASK_SKILL",
    "INVALID_PLAN",
    "Answer",
    "Block",
    "Question",
    "add_question",
    "pending",
    "question",
    "recent",
    "store_answer",
    "store_refusal",
]
