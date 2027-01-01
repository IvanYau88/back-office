"""One question, answered the same way by the worker's `AskJob` and by `hugo screens eval`.

1. Small talk (`chat.small_talk`) gets its fixed reply from code: no model call, no tool.
2. Otherwise the model plans the screen (`planner.plan_question`); a plan that fails its
   checks after the retries, or a refusal, runs no tool.
3. Code runs the plan's read-only tools (`tools.run_tools`), and hands what they fetched to
   `on_found`, so The Hub can show it while the reply is written.
4. The model writes the first-person reply from what they fetched (`planner.write_reply`),
   kept only if every number, date, and name in it is in that data.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from hugo.brain.store import Brain, Run
from hugo.model.client import ModelClient
from hugo.screens.catalog import Plan
from hugo.screens.chat import Chat, small_talk
from hugo.screens.planner import Planned, Reply, plan_question, write_reply
from hugo.screens.tools import Data, Where, run_tools
from hugo.skills.loader import Skill


@dataclass(frozen=True)
class Skills:
    plan: Skill
    reply: Skill


@dataclass
class Outcome:
    chat: Chat | None = None  # small talk: answered by code
    planned: Planned | None = None  # None for small talk
    data: list[Data] = field(default_factory=list)  # one per plan step
    reply: Reply | None = None  # None when no tool ran

    @property
    def model_error(self) -> bool:
        return self.planned is not None and self.planned.model_error

    @property
    def plan(self) -> Plan | None:
        return None if self.planned is None else self.planned.plan


def answer_question(
    brain: Brain,
    model: Callable[[], ModelClient],  # opened only when the question needs it
    run: Run,
    skills: Skills,
    question: str,
    *,
    where: Where,
    item_ref: str,
    think: bool | None = None,
    on_found: Callable[[Plan, list[Data]], None] | None = None,
    before: Sequence[str] = (),  # what it leans on (`follow.just_before`)
) -> Outcome:
    chat = small_talk(question)
    if chat is not None:
        return Outcome(chat=chat)
    client = model()
    planned = plan_question(
        client, run, skills.plan, question, item_ref=item_ref, think=think, before=before
    )
    plan = planned.plan
    if planned.model_error or plan is None or not plan.answerable:
        return Outcome(planned=planned)
    data = run_tools(brain, plan, where)
    if on_found is not None:
        on_found(plan, data)
    reply = write_reply(
        client, run, skills.reply, question, data, item_ref=f"{item_ref}:reply", think=think
    )
    return Outcome(planned=planned, data=data, reply=reply)


__all__ = ["Outcome", "Skills", "answer_question"]
