"""The retrieval gate: per call, decide whether memory is needed and fetch only what fits.

It is code, not a model call, so it is cheap and predictable:

1. A skill whose `memory` list is empty never gets memory.
2. Otherwise the gate builds the exact scopes this call may see: `general`, `skill:<name>`,
   `sender:<address>`, and `domain:<domain>`, each only if the skill lists that kind and the
   call has the key it needs.
3. It looks up promoted lessons and approved facts in exactly those scopes. Candidate
   lessons, proposed facts, and anything retired are never returned.
4. Rule lessons go back to code, which applies them before any model call. Guidance lessons
   and facts are the only memory a prompt may see, most specific scope first, capped by count
   and by characters.

`Recall.trace()` holds ids and scopes only, so a trace never repeats memory text.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.scopes import ScopeError, domain_scope, sender_scope, skill_scope
from hugo.brain.store import Brain, Fact, Lesson, LessonKind
from hugo.skills.loader import Skill

MAX_PROMPT_ITEMS = 8
MAX_PROMPT_CHARS = 1_200

# Most specific first: what is true of this sender beats what is true in general.
_SPECIFICITY = ("sender", "domain", "skill", "general")


@dataclass(frozen=True)
class Recall:
    needed: bool
    reason: str
    scopes: tuple[str, ...] = ()
    rules: tuple[Lesson, ...] = ()
    guidance: tuple[Lesson, ...] = ()
    facts: tuple[Fact, ...] = ()
    dropped: int = 0  # prompt items left out by the count or character cap

    def prompt_lines(self) -> list[str]:
        """The memory a prompt may include, one line each, facts before guidance."""
        return [f"Fact: {fact.statement}" for fact in self.facts] + [
            f"Lesson: {lesson.statement}" for lesson in self.guidance
        ]

    def trace(self) -> dict[str, Any]:
        return {
            "needed": self.needed,
            "reason": self.reason,
            "scopes": list(self.scopes),
            "rule_lessons": [lesson.id for lesson in self.rules],
            "guidance_lessons": [lesson.id for lesson in self.guidance],
            "facts": [fact.id for fact in self.facts],
            "dropped": self.dropped,
        }


def recall(
    brain: Brain,
    skill: Skill,
    *,
    sender: str | None = None,
    max_items: int = MAX_PROMPT_ITEMS,
    max_chars: int = MAX_PROMPT_CHARS,
) -> Recall:
    """What memory this one call of `skill` may use, about `sender` if given."""
    if not skill.memory:
        return Recall(needed=False, reason="the skill uses no memory")
    scopes = _scopes(skill, sender)
    if not scopes:
        return Recall(needed=False, reason="no scope applies to this call")
    rank = {scope: index for index, scope in enumerate(scopes)}
    lessons = brain.promoted_lessons_in(scopes)
    facts = sorted(brain.facts_in(scopes), key=lambda fact: (rank[fact.scope], fact.id))
    rules = tuple(lesson for lesson in lessons if lesson.kind is LessonKind.RULE)
    guidance = sorted(
        (lesson for lesson in lessons if lesson.kind is LessonKind.GUIDANCE),
        key=lambda lesson: (rank[lesson.scope], -lesson.fired_count, lesson.id),
    )
    kept_facts, kept_guidance, dropped = _cap(facts, guidance, max_items, max_chars)
    if not rules and not kept_facts and not kept_guidance:
        reason = "nothing promoted or approved matches"
        if dropped:
            reason = "every match was over the prompt cap"
        return Recall(needed=False, reason=reason, scopes=scopes, dropped=dropped)
    return Recall(
        needed=True,
        reason=(
            f"{len(rules)} rule(s), {len(kept_guidance)} guidance lesson(s), "
            f"{len(kept_facts)} fact(s) match"
        ),
        scopes=scopes,
        rules=rules,
        guidance=tuple(kept_guidance),
        facts=tuple(kept_facts),
        dropped=dropped,
    )


def _scopes(skill: Skill, sender: str | None) -> tuple[str, ...]:
    available: dict[str, str] = {"general": "general", "skill": skill_scope(skill.name)}
    if sender is not None:
        try:
            available["sender"] = sender_scope(sender)
            available["domain"] = domain_scope(sender)
        except ScopeError:
            pass  # an address memory cannot be filed under gets no sender or domain memory
    return tuple(
        available[kind] for kind in _SPECIFICITY if kind in skill.memory and kind in available
    )


def _cap(
    facts: Sequence[Fact], guidance: Sequence[Lesson], max_items: int, max_chars: int
) -> tuple[list[Fact], list[Lesson], int]:
    kept_facts: list[Fact] = []
    kept_guidance: list[Lesson] = []
    used = 0
    dropped = 0
    items: list[Fact | Lesson] = [*facts, *guidance]
    for item in items:
        size = len(item.statement)
        if len(kept_facts) + len(kept_guidance) >= max_items or used + size > max_chars:
            dropped += 1
            continue
        used += size
        if isinstance(item, Lesson):
            kept_guidance.append(item)
        else:
            kept_facts.append(item)
    return kept_facts, kept_guidance, dropped
