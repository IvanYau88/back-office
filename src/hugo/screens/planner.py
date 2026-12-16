"""The two model calls of a screen plan, run only by the worker.

1. The plan: the model sees the owner's question and the catalog in the skill, never stored
   data. Its answer is checked by the schema and then by `catalog.plan_problems`, retried with
   the exact problems, and after that the question is refused, never guessed.
2. The summary, only when the plan has a summary block: the model sees the question and the
   figures that block's tool fetched, as data, and writes one or two sentences. Code keeps it
   only if every number, date, and name in it is in those figures
   (`summary_problems`); else it is dropped and the blocks show alone.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hugo.brain.store import Run
from hugo.model.client import Decision, DecisionStatus, ModelClient
from hugo.screens.catalog import Plan, parse_plan, plan_problems
from hugo.screens.tools import Data
from hugo.skills.loader import Skill

PLAN_SKILL = "screen-plan"
SUMMARY_SKILL = "screen-summary"
SUMMARY_LIMIT = 240
MAX_SENTENCES = 2

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"[A-Za-z][A-Za-z'&.-]*")
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
# Capitalised words that are neither a name nor a date: they may start any sentence.
_PLAIN = frozenset(
    {
        "i",
        "hugo",
        "the",
        "a",
        "an",
        "your",
        "you",
        "there",
        "no",
        "none",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "they",
        "all",
        "both",
        "most",
        "some",
        "each",
        "every",
        "only",
        "one",
        "nothing",
        "in",
        "on",
        "of",
        "and",
        "but",
        "so",
        "over",
        "since",
        "across",
        "from",
        "with",
        "after",
        "before",
        "today",
        "last",
        "yes",
    }
)


@dataclass(frozen=True)
class Planned:
    decision: Decision
    plan: Plan | None  # set only when the plan passed every check

    @property
    def model_error(self) -> bool:
        return self.decision.status is DecisionStatus.MODEL_ERROR


def plan_question(
    model: ModelClient,
    run: Run,
    skill: Skill,
    question: str,
    *,
    item_ref: str,
    think: bool | None = None,
) -> Planned:
    decision = model.decide(
        run,
        skill,
        {"question": question},
        checks=[lambda output: plan_problems(output, question)],
        item_ref=item_ref,
        think=think,
        log_output=False,  # a plan may quote the question, and a summary its figures
    )
    if decision.status is not DecisionStatus.OK or decision.output is None:
        return Planned(decision, None)
    if plan_problems(decision.output, question):  # checked again: a plan runs only if clean
        return Planned(decision, None)
    return Planned(decision, parse_plan(decision.output))


def summary_input(question: str, data: Data) -> dict[str, Any]:
    return {"question": question, "about": data.title, "facts": data.facts()}


def summary_problems(text: str, facts: Mapping[str, str], title: str) -> list[str]:
    """Why a summary may not be shown: a number, date, or name that is not in the figures code
    fetched (their labels, values, and the title code wrote), or its length. The question is
    not a source: a number the owner typed is not a fact."""
    problems = []
    known = " ".join([title, *(f"{k} {v}" for k, v in facts.items())])
    allowed = set(_NUMBER.findall(known))
    stray = [n for n in _NUMBER.findall(text) if n not in allowed]
    if stray:
        problems.append(
            f"the numbers {', '.join(stray)} are not in the facts; use only the facts' "
            "numbers, written exactly as they are, or none"
        )
    words = {w.casefold() for w in _WORD.findall(known)}
    names = [
        w
        for w in _WORD.findall(text)
        if w[0].isupper() and w.casefold() not in words and w.casefold() not in _PLAIN
    ]
    if names:
        problems.append(
            f"the names {', '.join(dict.fromkeys(names))} are not in the facts; "
            "name only what the facts name"
        )
    if "\n" in text or len(text) > SUMMARY_LIMIT:
        problems.append(
            f"write at most {MAX_SENTENCES} sentences, under {SUMMARY_LIMIT} characters"
        )
    elif len(_SENTENCE_END.findall(text.strip())) > MAX_SENTENCES:
        problems.append(f"write at most {MAX_SENTENCES} sentences")
    return problems


@dataclass(frozen=True)
class Summary:
    text: str | None  # None when there was nothing to summarise, or it was dropped
    asked: bool  # whether the model was asked
    dropped: bool  # it failed its checks every time
    decision: Decision | None = None


def summarise(
    model: ModelClient,
    run: Run,
    skill: Skill,
    question: str,
    data: Data,
    *,
    item_ref: str,
    think: bool | None = None,
) -> Summary:
    facts = data.facts()
    if not facts:
        return Summary(None, asked=False, dropped=False)
    decision = model.decide(
        run,
        skill,
        summary_input(question, data),
        checks=[lambda output: summary_problems(str(output.get("summary", "")), facts, data.title)],
        item_ref=item_ref,
        think=think,
        log_output=False,  # a plan may quote the question, and a summary its figures
    )
    if decision.status is DecisionStatus.MODEL_ERROR:
        return Summary(None, asked=True, dropped=False, decision=decision)
    text = str((decision.output or {}).get("summary", "")).strip()
    if decision.status is not DecisionStatus.OK or summary_problems(text, facts, data.title):
        return Summary(None, asked=True, dropped=True, decision=decision)
    return Summary(text, asked=True, dropped=False, decision=decision)


__all__ = [
    "PLAN_SKILL",
    "SUMMARY_SKILL",
    "Planned",
    "Summary",
    "plan_question",
    "summarise",
    "summary_input",
    "summary_problems",
]
