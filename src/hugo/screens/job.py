"""The worker's job for an `ask_question` event: answer it (`answer.answer_question`), store.

Small talk is answered by code with a fixed first-person reply. A question whose plan fails
its checks after the retries is refused as `invalid_plan`: The Hub says it cannot answer that
yet and lists what it can, never a guess. A refused plan runs no tool. A model that cannot be
reached fails the job, so the event is retried and, after the retries, goes to the owner.
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.model.client import ModelClient
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import system_clock
from hugo.runtime.store import Event
from hugo.screens.answer import Skills, answer_question
from hugo.screens.chat import chat_reply
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL
from hugo.screens.store import (
    ASK_SKILL,
    INVALID_PLAN,
    Answer,
    Block,
    pending,
    store_answer,
    store_refusal,
)
from hugo.screens.tools import Where
from hugo.skills.loader import load_skill


class AskJob:
    skill = ASK_SKILL
    dry_run = False  # it reads state.db and writes only the answer; it never touches mail

    def __init__(
        self,
        config: AppConfig,
        *,
        open_model: Callable[[Brain], ModelClient],
        clock: Callable[[], datetime] = system_clock,
    ) -> None:
        self._config = config
        self._open_model = open_model
        self._clock = clock

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        ids = [int(str(e.payload["question"])) for e in events]
        waiting = pending(brain, ids)  # a retried event skips what an earlier try answered
        if not waiting:
            return JobResult(counts={"questions": 0})
        config = self._config
        owner = brain.owner().display_name
        skills = Skills(
            plan=load_skill(config.paths.skills_dir, PLAN_SKILL, owner=owner),
            reply=load_skill(config.paths.skills_dir, REPLY_SKILL, owner=owner),
        )
        opened: list[ModelClient] = []

        def model() -> ModelClient:  # opened once, and only for a question that needs it
            if not opened:
                opened.append(self._open_model(brain))
            return opened[0]

        counts = {"questions": len(waiting), "answered": 0, "refused": 0, "replies": 0, "chat": 0}
        for question_id, text in waiting:
            ref = f"question:{question_id}"
            where = Where(config.runtime.zone, self._clock(), config.jobs.quiet_days)
            outcome = answer_question(brain, model, run, skills, text, where=where, item_ref=ref)
            if outcome.chat is not None:
                store_answer(
                    brain,
                    run,
                    question_id,
                    plan={"chat": outcome.chat.value},
                    answer=Answer("stack", [], chat=outcome.chat.value),
                    summary=chat_reply(outcome.chat, owner),
                    now=self._clock(),
                )
                counts["answered"] += 1
                counts["chat"] += 1
                continue
            if outcome.model_error:
                raise JobFailedError("the model could not be reached")
            plan = outcome.plan
            if plan is None or not plan.answerable:
                store_refusal(
                    brain,
                    run,
                    question_id,
                    refusal=INVALID_PLAN if plan is None else plan.refusal,
                    plan=plan.as_json() if plan else None,
                    now=self._clock(),
                )
                counts["refused"] += 1
                continue
            reply = outcome.reply
            if reply is not None and reply.dropped:
                brain.log(
                    run, LogKind.CHECK_FAILED, Actor.CODE, item_ref=ref, data={"reply": "dropped"}
                )
            answer = Answer(
                plan.layout,
                [Block(s.block, d) for s, d in zip(plan.steps, outcome.data, strict=True)],
            )
            text_said = None if reply is None else reply.text
            store_answer(
                brain,
                run,
                question_id,
                plan=plan.as_json(),
                answer=answer,
                summary=text_said,
                now=self._clock(),
            )
            counts["answered"] += 1
            counts["replies"] += text_said is not None
        return JobResult(counts=counts)


__all__ = ["ASK_SKILL", "AskJob"]
