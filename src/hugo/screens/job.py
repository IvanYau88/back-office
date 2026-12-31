"""The worker's job for an `ask_question` event: answer it (`answer.answer_question`), store.

Small talk is answered by code with a fixed first-person reply. A question whose plan fails
its checks after the retries is refused as `invalid_plan`: The Hub says it cannot answer that
yet and lists what it can, never a guess. A refused plan runs no tool. A model that cannot be
reached fails the job, so the event is retried and, after the retries, goes to the owner.

What the tools fetched is stored before the reply is written, so The Hub shows it meanwhile.
After a question the model read slowly, `warm` has the server read both skills ahead of the
next one (`docs/ask-speed.md`).
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.model.client import ModelClient
from hugo.model.http import ModelError
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import system_clock
from hugo.runtime.store import Event
from hugo.screens.answer import Skills, answer_question
from hugo.screens.catalog import Plan
from hugo.screens.chat import chat_reply
from hugo.screens.follow import just_before
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL
from hugo.screens.store import (
    ASK_SKILL,
    INVALID_PLAN,
    Answer,
    Block,
    pending,
    question,
    store_answer,
    store_found,
    store_refusal,
)
from hugo.screens.tools import Data, Where
from hugo.skills.loader import load_skill

# Reading the plan's prompt takes about 360 ms when its fixed part is saved, 1,050 when not.
# shortcut: measured on one graphics card, make it a setting when Hugo runs on another.
SLOW_READ_MS = 700


def _answer(plan: Plan, data: Sequence[Data]) -> Answer:
    return Answer(plan.layout, [Block(s.block, d) for s, d in zip(plan.steps, data, strict=True)])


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
        self._cold = False  # the last plan was read slowly

    def _skills(self, owner: str | None) -> Skills:
        folder = self._config.paths.skills_dir
        return Skills(
            plan=load_skill(folder, PLAN_SKILL, owner=owner),
            reply=load_skill(folder, REPLY_SKILL, owner=owner),
        )

    def warm(self, brain: Brain) -> None:
        """Between batches, so no answer waits for it: after a slow read, ready the next one."""
        if not self._cold:
            return
        self._cold = False
        skills = self._skills(brain.owner().display_name)
        try:
            model = self._open_model(brain)
            model.warm(skills.plan)
            model.warm(skills.reply)
        except ModelError:
            pass  # only speed is lost, and the next question reports a server that is down

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        ids = [int(str(e.payload["question"])) for e in events]
        waiting = pending(brain, ids)  # a retried event skips what an earlier try answered
        if not waiting:
            return JobResult(counts={"questions": 0})
        config = self._config
        owner = brain.owner().display_name
        skills = self._skills(owner)
        opened: list[ModelClient] = []

        def model() -> ModelClient:  # opened once, and only for a question that needs it
            if not opened:
                opened.append(self._open_model(brain))
            return opened[0]

        counts = {"questions": len(waiting), "answered": 0, "refused": 0, "replies": 0, "chat": 0}
        for question_id, text in waiting:
            ref = f"question:{question_id}"
            where = Where(config.runtime.zone, self._clock(), config.jobs.quiet_days)

            def found(plan: Plan, data: list[Data], asked: int = question_id) -> None:
                store_found(brain, run, asked, _answer(plan, data))

            asked = question(brain, question_id)
            outcome = answer_question(
                brain,
                model,
                run,
                skills,
                text,
                where=where,
                item_ref=ref,
                on_found=found,
                before=just_before(brain, asked) if asked is not None else (),
            )
            if outcome.planned is not None and outcome.planned.decision.attempts:
                first = outcome.planned.decision.attempts[0].reply
                self._cold = first is not None and first.prompt_ms > SLOW_READ_MS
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
            text_said = None if reply is None else reply.text
            store_answer(
                brain,
                run,
                question_id,
                plan=plan.as_json(),
                answer=_answer(plan, outcome.data),
                summary=text_said,
                now=self._clock(),
            )
            counts["answered"] += 1
            counts["replies"] += text_said is not None
        return JobResult(counts=counts)


__all__ = ["ASK_SKILL", "AskJob"]
