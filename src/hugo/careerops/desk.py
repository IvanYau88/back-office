"""The worker's side of CareerOps: pass a question on, look for the answer, store it.

The chat may take many minutes, and the worker does one job at a time, so nothing here waits:
the worker calls `tick` between its jobs, a thread does the talking, and the next `tick` picks
up what it found. The question's `found` holds how far it is, so a restarted worker goes on
from there, and a message that may have been sent is never sent twice.
"""

import json
import secrets
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hugo.brain.db import BrainError
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.careerops.client import CareerChat, ChatError, CostError
from hugo.careerops.words import Reply, ReportedJob, answer, delivered, message
from hugo.jobsearch.store import report_job
from hugo.runtime.clock import iso, parse_iso
from hugo.screens.store import Answer, add_question, store_answer

CAREER_SKILL = "careerops"  # the run a question is passed on, or its answer is stored, in
FIRST_LOOK = timedelta(seconds=5)
LONGEST_WAIT = timedelta(minutes=2)
GIVE_UP = timedelta(minutes=60)
LOST_AFTER = timedelta(minutes=3)  # by then a message that arrived is in the chat
SETTLED = timedelta(minutes=3)  # an answer without its last line, with nothing after it


def ask_careerops(
    brain: Brain, run: Run, text: str, *, now: datetime, conversation: int | None
) -> int:
    """Store what the owner typed for CareerOps. The worker passes it on."""
    waiting = Answer("stack", [], career={"state": "new", "request": secrets.token_hex(4)})
    return add_question(brain, run, text, now=now, conversation=conversation, waiting=waiting)


@dataclass
class _Talk:
    """One trip to the chat, on its own thread, which never touches the database."""

    question: int
    look: bool
    entries: list[dict[str, Any]] | None = None
    error: ChatError | None = None


class CareerDesk:
    def __init__(self, chat: CareerChat, *, clock: Callable[[], datetime]) -> None:
        self._chat = chat
        self._clock = clock
        self._talk: _Talk | None = None
        self._thread: threading.Thread | None = None

    def tick(self, brain: Brain) -> None:
        if self._thread is not None:
            if self._thread.is_alive():
                return
            talk, self._talk, self._thread = self._talk, None, None
            if talk is not None:
                self._heard(brain, talk)
        self._next(brain)

    def _next(self, brain: Brain) -> None:
        now = self._clock()
        for row in brain.conn.execute(
            "SELECT id, text, found FROM questions WHERE status = 'pending' "
            "AND json_extract(found, '$.career.state') IS NOT NULL ORDER BY id"
        ).fetchall():
            career = json.loads(row["found"])["career"]
            if career["state"] == "new":
                sending = {**career, "state": "sent", "at": iso(now), "next": iso(now + FIRST_LOOK)}
                with brain.run(CAREER_SKILL, dry_run=False) as run:
                    self._keep(brain, run, row["id"], sending, "passed_on")
                self._start(_Talk(row["id"], look=False), message(row["text"], career["request"]))
                return
            if parse_iso(career["next"]) <= now:
                self._start(_Talk(row["id"], look=True), "")
                return

    def _start(self, talk: _Talk, words: str) -> None:
        def go() -> None:
            try:
                if talk.look:
                    talk.entries = self._chat.read()
                else:
                    self._chat.send(words)
            except ChatError as exc:
                talk.error = exc

        self._talk = talk
        self._thread = threading.Thread(target=go, daemon=True)
        self._thread.start()

    def _heard(self, brain: Brain, talk: _Talk) -> None:
        row = brain.conn.execute(
            "SELECT found FROM questions WHERE id = ? AND status = 'pending'", (talk.question,)
        ).fetchone()
        if row is None:
            return
        career, now = json.loads(row["found"])["career"], self._clock()
        since = now - parse_iso(career["at"])
        with brain.run(CAREER_SKILL, dry_run=False) as run:
            if not talk.look:
                if talk.error is not None:
                    self._gave_up(brain, run, talk.question, NOT_SENT)
                return
            if isinstance(talk.error, CostError):
                self._gave_up(brain, run, talk.question, LOOK_THERE)
                return
            entries = talk.entries or []
            reply = answer(entries, career["request"])
            if reply is not None and (reply.jobs is not None or _settled(reply, now)):
                try:
                    self._answered(brain, run, talk.question, reply)
                except BrainError, sqlite3.Error:  # one bad report never stops the worker
                    self._answered(brain, run, talk.question, Reply(reply.text, None))
            elif (
                talk.error is None
                and since > LOST_AFTER
                and not delivered(entries, career["request"])
            ):
                self._gave_up(brain, run, talk.question, NOT_THERE)
            elif since > GIVE_UP:
                self._gave_up(brain, run, talk.question, LOOK_THERE)
            else:
                wait = min(max(FIRST_LOOK, since / 4), LONGEST_WAIT)
                self._keep(brain, run, talk.question, {**career, "next": iso(now + wait)}, "looked")

    def _keep(
        self, brain: Brain, run: Run, question: int, career: dict[str, Any], what: str
    ) -> None:
        with brain.transaction():
            brain.conn.execute(
                "UPDATE questions SET found = ? WHERE id = ? AND status = 'pending'",
                (json.dumps(Answer("stack", [], career=career).as_json()), question),
            )
            brain.log(
                run,
                LogKind.OUTCOME,
                Actor.CODE,
                item_ref=f"question:{question}",
                data={"careerops": what},
            )

    def _answered(self, brain: Brain, run: Run, question: int, reply: Reply) -> None:
        with brain.transaction():  # the answer and the board's moves, or none of them
            changed, kept = _to_board(brain, run, reply.jobs or [], question)
            career = {"text": reply.text, "changed": changed, "kept": kept, "link": self._chat.link}
            self._store(brain, run, question, career, _said(changed, kept, reply))

    def _gave_up(self, brain: Brain, run: Run, question: int, why: str) -> None:
        career = {"text": "", "changed": [], "kept": [], "link": self._chat.link}
        self._store(brain, run, question, career, why)

    def _store(
        self, brain: Brain, run: Run, question: int, career: dict[str, Any], said: str
    ) -> None:
        store_answer(
            brain,
            run,
            question,
            plan={"careerops": True},
            answer=Answer("stack", [], career=career),
            summary=said,
            now=self._clock(),
        )


NOT_SENT = (
    "I couldn't pass that on to Career Ops: Claude Code on this PC did not take it. Check the "
    "chat before you ask again."
)
NOT_THERE = "My message to Career Ops never showed up in its chat. Ask me again."
LOOK_THERE = "Career Ops has your question, but I couldn't get an answer back. Look in its chat."


def _settled(reply: Reply, now: datetime) -> bool:
    try:
        return now - parse_iso(reply.at) >= SETTLED
    except ValueError:
        return True


def _to_board(
    brain: Brain, run: Run, jobs: list[ReportedJob], question: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    changed, kept = [], []
    for job in jobs:
        app, before, what = report_job(
            brain, run, company=job.company, role=job.role, stage=job.stage, question=question
        )
        shown = {"id": app.id, "company": app.company, "role": app.role, "from": before}
        if what in ("added", "moved"):
            changed.append({**shown, "to": app.stage})
        elif what == "kept":
            kept.append({**shown, "to": job.stage})
    return changed, kept


def _said(changed: list[dict[str, Any]], kept: list[dict[str, Any]], reply: Reply) -> str:
    """Hugo's own line above the answer: counts, and never a word of Claude's."""
    added = sum(1 for c in changed if c["from"] is None)
    moved = len(changed) - added
    said = "Career Ops answered."
    if added:
        said += f" I added {_jobs(added)} to your Jobs board"
        said += f" and moved {moved}." if moved else "."
    elif moved:
        said += f" I moved {_jobs(moved)} on your Jobs board."
    if kept:
        said += f" I left {_jobs(len(kept))} where you put {'it' if len(kept) == 1 else 'them'}."
    if reply.jobs is None:
        said += " Its job list didn't pass my checks, so your board is as it was."
    return said


def _jobs(n: int) -> str:
    return "1 job" if n == 1 else f"{n} jobs"


__all__ = ["CAREER_SKILL", "CareerDesk", "ask_careerops"]
