"""The two model calls of a screen plan, run only by the worker.

1. The plan: the model sees the owner's question, the ones just before it when it leans on them
   (`follow.py`), and the catalog in the skill, never stored data. Its answer is checked by the
   schema and then by `catalog.plan_problems`, retried with the exact problems, and after that
   the question is refused, never guessed.
2. The reply, for every answered plan: the model sees the question and what the plan's tools
   fetched, as data (figures, and the first few rows, such as an email's sender, subject,
   label, and stored excerpt, never its body), and answers in one to three first-person
   sentences. Code keeps it only if every number, date, and name in it is in that data, and
   it repeats no text an email's sender wrote (`reply_problems`, `provenance`); else it is
   dropped and the blocks show under a line code wrote from code's own fields.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.store import Run
from hugo.model.client import Decision, DecisionStatus, ModelClient
from hugo.screens.catalog import Plan, parse_plan, plan_problems
from hugo.screens.provenance import sender_text_problems
from hugo.screens.tools import Data
from hugo.skills.loader import Skill

PLAN_SKILL = "screen-plan"
REPLY_SKILL = "screen-reply"
REPLY_LIMIT = 300  # characters; `questions.summary` holds at most 300
MAX_SENTENCES = 3

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"[A-Za-z][A-Za-z'&.-]*")
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
# Capitalised words that are neither a name nor a date: they may start any sentence.
_PLAIN = frozenset(
    {
        "i",
        "i'm",
        "i've",
        "i'll",
        "i'd",
        "it's",
        "that's",
        "there's",
        "here",
        "here's",
        "you're",
        "you've",
        "you'll",
        "we",
        "my",
        "yes",
        "sure",
        "sorry",
        "right",
        "now",
        "just",
        "also",
        "overall",
        "not",
        "nothing's",
        "everything",
        "something",
        "what",
        "which",
        "when",
        "while",
        "if",
        "as",
        "at",
        "by",
        "for",
        "to",
        "then",
        "than",
        "yet",
        "still",
        "nobody",
        "two",
        "three",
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
    before: Sequence[str] = (),
) -> Planned:
    # An argument may be copied from any of the owner's own lines the model sees.
    asked = " | ".join([question, *before])
    decision = model.decide(
        run,
        skill,
        {"question": question, **({"before": list(before)} if before else {})},
        checks=[lambda output: plan_problems(output, asked)],
        item_ref=item_ref,
        think=think,
        log_output=False,  # a plan may quote the question, and a summary its figures
    )
    if decision.status is not DecisionStatus.OK or decision.output is None:
        return Planned(decision, None)
    if plan_problems(decision.output, asked):  # checked again: a plan runs only if clean
        return Planned(decision, None)
    return Planned(decision, parse_plan(decision.output))


def reply_input(question: str, found: Sequence[Data]) -> dict[str, Any]:
    """What the reply sees: the question and what each tool fetched, once per distinct fetch."""
    seen: list[dict[str, Any]] = []
    for data in found:
        facts = data.reply_facts()
        if facts not in seen:
            seen.append(facts)
    return {"question": question, "found": seen}


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)
    else:
        yield str(value)


def _bare(word: str) -> str:
    """A word as the checks compare it: no case, and no full stop or quote it ends a sentence
    with ("Prize." is "prize"); "Inc." and "U.S." keep their inner marks."""
    return word.casefold().rstrip(".'-")


def reply_problems(text: str, found: Sequence[Mapping[str, Any]]) -> list[str]:
    """Why a reply may not be shown: a number, date, or name that is not in what code fetched
    (its titles, labels, values, and rows), text a sender wrote (`provenance`), or its length.
    The question is not a source: a number the owner typed is not a fact."""
    problems = []
    known = " ".join(_strings(list(found)))
    allowed = set(_NUMBER.findall(known))
    stray = [n for n in _NUMBER.findall(text) if n not in allowed]
    if stray:
        problems.append(
            f"the numbers {', '.join(stray)} are not in what was found; use only its "
            "numbers, written exactly as they are, or none"
        )
    words = {_bare(w) for w in _WORD.findall(known)}
    names = [
        w.rstrip(".'-")
        for w in _WORD.findall(text)
        if w[0].isupper() and _bare(w) not in words and _bare(w) not in _PLAIN
    ]
    if names:
        problems.append(
            f"the names {', '.join(dict.fromkeys(names))} are not in what was found; "
            "name only what it names"
        )
    if "\n" in text or len(text) > REPLY_LIMIT:
        problems.append(f"write at most {MAX_SENTENCES} sentences, under {REPLY_LIMIT} characters")
    elif len(_SENTENCE_END.findall(text.strip())) > MAX_SENTENCES:
        problems.append(f"write at most {MAX_SENTENCES} sentences")
    if re.search(r"\bhugo\b", text, re.IGNORECASE):
        problems.append('speak as yourself, in the first person ("I sorted"), never "Hugo"')
    problems.extend(sender_text_problems(text, found))
    return problems


@dataclass(frozen=True)
class Reply:
    text: str | None  # None when there was nothing to say, or it was dropped
    asked: bool  # whether the model was asked
    dropped: bool  # it failed its checks every time
    decision: Decision | None = None


def write_reply(
    model: ModelClient,
    run: Run,
    skill: Skill,
    question: str,
    found: Sequence[Data],
    *,
    item_ref: str,
    think: bool | None = None,
) -> Reply:
    """The first-person reply to an answered question, from everything its tools fetched."""
    given = reply_input(question, found)
    if not given["found"]:
        return Reply(None, asked=False, dropped=False)
    decision = model.decide(
        run,
        skill,
        given,
        checks=[lambda output: reply_problems(str(output.get("reply", "")), given["found"])],
        item_ref=item_ref,
        think=think,
        log_output=False,  # a reply quotes the figures, and maybe a sender or a subject
    )
    if decision.status is DecisionStatus.MODEL_ERROR:
        return Reply(None, asked=True, dropped=False, decision=decision)
    text = " ".join(str((decision.output or {}).get("reply", "")).split())
    if decision.status is not DecisionStatus.OK or reply_problems(text, given["found"]):
        return Reply(None, asked=True, dropped=True, decision=decision)
    return Reply(text, asked=True, dropped=False, decision=decision)


__all__ = [
    "PLAN_SKILL",
    "REPLY_SKILL",
    "Planned",
    "Reply",
    "plan_question",
    "reply_input",
    "reply_problems",
    "write_reply",
]
