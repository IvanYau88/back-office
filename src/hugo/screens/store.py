"""The `questions` table: what the owner asked Ask Hugo, and the answer the worker stored.

The board adds a question and its `ask_question` event; the worker plans, fetches, and
stores the answer; the board draws it. The question's text stays in this table: the event,
raw_log, and the outbox carry only its id.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.runtime.clock import iso, parse_iso
from hugo.runtime.store import EventKind, add_event
from hugo.screens.catalog import check_question
from hugo.screens.tools import Data

INVALID_PLAN = "invalid_plan"
FRESH = timedelta(minutes=30)  # nothing goes on with what was typed longer ago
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
    task: int | None = None  # not a question but a task (`act.store`), which has its own state
    job: dict[str, Any] | None = None  # an application the owner moved (`jobmove`), for its card
    career: dict[str, Any] | None = None  # CareerOps' answer, or how far it is (`careerops.desk`)

    def as_json(self) -> dict[str, Any]:
        return {
            "layout": self.layout,
            "blocks": [{"block": b.block, "data": b.data.as_json()} for b in self.blocks],
            **({"chat": self.chat} if self.chat else {}),
            **({"task": self.task} if self.task else {}),
            **({"job": self.job} if self.job else {}),
            **({"career": self.career} if self.career else {}),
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
            task=int(raw["task"]) if raw.get("task") else None,
            job=raw.get("job"),
            career=raw.get("career"),
        )


@dataclass(frozen=True)
class Question:
    id: int
    text: str
    status: str  # pending, answered, or refused
    refusal: str | None
    answer: Answer | None  # while pending: what code fetched, before the reply is written
    summary: str | None  # the reply: the model's, checked against the data, or code's for chat
    created_at: str
    answered_at: str | None
    event_status: str | None  # needs_owner when the worker gave up on it
    conversation_id: int | None = None


@dataclass(frozen=True)
class Conversation:
    id: int
    started_at: str
    first: str  # its first question, as the history lists it
    questions: int


def add_question(
    brain: Brain,
    run: Run,
    text: str,
    *,
    now: datetime,
    conversation: int | None = None,
    task: int | None = None,
    done: Answer | None = None,
    said: str | None = None,
    waiting: Answer | None = None,
) -> int:
    """Store the question, in `conversation` if it exists, else in the current one (a new one
    if there is none), and add the event the worker answers it from. With `task`, the owner
    asked for that task: its row in `tasks` says how far it is, so nothing waits here. With
    `done`, code has answered already, and `said` is its reply. With `waiting`, someone else
    answers it (`careerops.desk`), so it gets no event."""
    line = check_question(text)
    with brain.transaction():  # the question, its event, and their log entries, or none
        chosen = conversation if conversation and _exists(brain, conversation) else None
        chosen = chosen or current_conversation(brain) or _start(brain, run, now)
        cursor = brain.conn.execute(
            "INSERT INTO questions (text, status, created_at, conversation_id) "
            "VALUES (?, 'pending', ?, ?)",
            (line, iso(now), chosen),
        )
        question_id = int(cursor.lastrowid or 0)
        if task is not None:
            done = Answer("stack", [], task=task)
        if done is not None:
            plan = {"task": task} if task is not None else {}
            store_answer(brain, run, question_id, plan=plan, answer=done, summary=said, now=now)
            return question_id
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.OWNER,
            item_ref=f"question:{question_id}",
            data={"change": "question_asked", "chars": len(line)},
        )
        if waiting is not None:
            brain.conn.execute(
                "UPDATE questions SET found = ? WHERE id = ?",
                (json.dumps(waiting.as_json()), question_id),
            )
            return question_id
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


def _exists(brain: Brain, conversation: int) -> bool:
    found = brain.conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conversation,))
    return found.fetchone() is not None


def _start(brain: Brain, run: Run, now: datetime) -> int:
    cursor = brain.conn.execute("INSERT INTO conversations (started_at) VALUES (?)", (iso(now),))
    conversation = int(cursor.lastrowid or 0)
    brain.log(
        run,
        LogKind.MEMORY_CHANGE,
        Actor.OWNER,
        item_ref=f"conversation:{conversation}",
        data={"change": "conversation_started"},
    )
    return conversation


def current_conversation(brain: Brain) -> int | None:
    """The conversation the owner was last in: the one with the newest question, or a newer
    one just started and still empty."""
    row = brain.conn.execute(
        "SELECT c.id FROM conversations c LEFT JOIN questions q ON q.conversation_id = c.id "
        "GROUP BY c.id ORDER BY max(coalesce(q.created_at, c.started_at)) DESC, c.id DESC LIMIT 1"
    ).fetchone()
    return None if row is None else int(row[0])


def new_conversation(brain: Brain, run: Run, *, now: datetime) -> int:
    """Start a fresh conversation, or stay in the current one if nothing was asked in it."""
    with brain.transaction():
        current = current_conversation(brain)
        if current is not None and not _asked_in(brain, current):
            return current
        return _start(brain, run, now)


def _asked_in(brain: Brain, conversation: int) -> bool:
    found = brain.conn.execute(
        "SELECT 1 FROM questions WHERE conversation_id = ? LIMIT 1", (conversation,)
    )
    return found.fetchone() is not None


def last_task(brain: Brain, conversation: int | None, *, now: datetime) -> int | None:
    """The task this conversation ended with, if it is from the last half hour."""
    row = brain.conn.execute(
        "SELECT id FROM questions WHERE conversation_id = ? ORDER BY id DESC LIMIT 1",
        (conversation or current_conversation(brain),),
    ).fetchone()
    last = None if row is None else question(brain, int(row[0]))
    if last is None or last.answer is None or parse_iso(last.created_at) < now - FRESH:
        return None
    return last.answer.task


def thread(brain: Brain, conversation: int) -> list[Question]:
    """A conversation's questions, oldest first."""
    ids = brain.conn.execute(
        "SELECT id FROM questions WHERE conversation_id = ? ORDER BY id", (conversation,)
    ).fetchall()
    return [q for (i,) in ids if (q := question(brain, int(i))) is not None]


def conversations(brain: Brain, *, limit: int = 30) -> list[Conversation]:
    """Past conversations that have a question, the most recent first."""
    return [
        Conversation(row["id"], row["started_at"], row["first"], row["n"])
        for row in brain.conn.execute(
            "SELECT c.id, c.started_at, count(q.id) AS n, max(q.created_at) AS last, "
            "(SELECT text FROM questions WHERE conversation_id = c.id ORDER BY id LIMIT 1) "
            "AS first FROM conversations c JOIN questions q ON q.conversation_id = c.id "
            "GROUP BY c.id ORDER BY last DESC, c.id DESC LIMIT ?",
            (limit,),
        )
    ]


def question(brain: Brain, question_id: int) -> Question | None:
    row = brain.conn.execute(
        "SELECT q.*, e.status AS event_status FROM questions q "
        "LEFT JOIN events e ON e.id = q.event_id WHERE q.id = ?",
        (question_id,),
    ).fetchone()
    if row is None:
        return None
    found = row["answer"] or row["found"]
    return Question(
        id=row["id"],
        text=row["text"],
        status=row["status"],
        refusal=row["refusal"],
        answer=Answer.from_json(json.loads(found)) if found else None,
        summary=row["summary"],
        created_at=row["created_at"],
        answered_at=row["answered_at"],
        event_status=row["event_status"],
        conversation_id=row["conversation_id"],
    )


def recent(brain: Brain, *, limit: int = 5) -> list[tuple[int, str]]:
    return [
        (row["id"], row["text"])
        for row in brain.conn.execute(
            "SELECT id, text FROM questions ORDER BY id DESC LIMIT ?", (limit,)
        )
    ]


def store_found(brain: Brain, run: Run, question_id: int, answer: Answer) -> None:
    """What code fetched for a question whose reply is still being written."""
    with brain.transaction():
        brain.conn.execute(
            "UPDATE questions SET found = ? WHERE id = ? AND status = 'pending'",
            (json.dumps(answer.as_json()), question_id),
        )
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"question:{question_id}",
            data={"answer": "found", "blocks": len(answer.blocks)},
        )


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
            "found = NULL, run_id = ?, answered_at = ? WHERE id = ? AND status = 'pending'",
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
            "UPDATE questions SET status = 'refused', refusal = ?, plan = ?, found = NULL, "
            "run_id = ?, answered_at = ? WHERE id = ? AND status = 'pending'",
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
    "Conversation",
    "Question",
    "add_question",
    "conversations",
    "current_conversation",
    "last_task",
    "new_conversation",
    "pending",
    "question",
    "recent",
    "store_answer",
    "store_found",
    "store_refusal",
    "thread",
]
