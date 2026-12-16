"""The worker's job for an `ask_question` event: plan, check, fetch, summarise, store.

A question whose plan fails its checks after the retries is refused as `invalid_plan`: The
Hub says it cannot answer that yet and lists what it can, never a guess. A refused plan runs
no tool. A model that cannot be reached fails the job, so the event is retried and, after the
retries, goes to the owner.
"""

from collections.abc import Callable, Sequence
from datetime import datetime

from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.config import AppConfig
from hugo.model.client import ModelClient
from hugo.runtime.base import JobFailedError, JobResult
from hugo.runtime.clock import system_clock
from hugo.runtime.store import Event
from hugo.screens.planner import PLAN_SKILL, SUMMARY_SKILL, plan_question, summarise
from hugo.screens.store import (
    ASK_SKILL,
    INVALID_PLAN,
    Answer,
    Block,
    pending,
    store_answer,
    store_refusal,
)
from hugo.screens.tools import Where, run_tools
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
        plan_skill = load_skill(config.paths.skills_dir, PLAN_SKILL, owner=owner)
        summary_skill = load_skill(config.paths.skills_dir, SUMMARY_SKILL, owner=owner)
        model = self._open_model(brain)
        counts = {"questions": len(waiting), "answered": 0, "refused": 0, "summaries": 0}
        for question_id, text in waiting:
            ref = f"question:{question_id}"
            planned = plan_question(model, run, plan_skill, text, item_ref=ref)
            if planned.model_error:
                raise JobFailedError("the model could not be reached")
            plan, now = planned.plan, self._clock()
            if plan is None or not plan.answerable:
                refusal = INVALID_PLAN if plan is None else plan.refusal
                store_refusal(
                    brain,
                    run,
                    question_id,
                    refusal=refusal,
                    plan=plan.as_json() if plan else None,
                    now=now,
                )
                counts["refused"] += 1
                continue
            where = Where(config.runtime.zone, now, config.jobs.quiet_days)
            data = run_tools(brain, plan, where)
            summary = None
            for step, fetched in zip(plan.steps, data, strict=True):
                if step.block == "summary":
                    made = summarise(
                        model, run, summary_skill, text, fetched, item_ref=f"{ref}:summary"
                    )
                    summary = made.text
                    if made.dropped:
                        brain.log(
                            run,
                            LogKind.CHECK_FAILED,
                            Actor.CODE,
                            item_ref=ref,
                            data={"summary": "dropped"},
                        )
                    break
            # A summary block keeps its data: without a summary it draws the figures instead.
            answer = Answer(
                plan.layout, [Block(s.block, d) for s, d in zip(plan.steps, data, strict=True)]
            )
            store_answer(
                brain,
                run,
                question_id,
                plan=plan.as_json(),
                answer=answer,
                summary=summary,
                now=self._clock(),
            )
            counts["answered"] += 1
            counts["summaries"] += summary is not None
        return JobResult(counts=counts)


__all__ = ["ASK_SKILL", "AskJob"]
