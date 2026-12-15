"""Learned sender rules: a promoted lesson that settles an email in code, under hard safety rules.

A rule names one exact sender address, never a domain, and either the label that sender's mail
gets (`sender_label`) or a label it must not get (`sender_not_label`, which makes it `unsure`,
so it stays where it was found). It never reaches a prompt. Three rules make it safe:

- It never changes an email the model or the owner called important or personal into anything
  else. So a rule whose label is not important or personal applies only after the model has
  answered: the model is still asked, and its important or personal answer stands.
- A rule that would keep mail out of spam, or out of Hugo/Review, applies only when the
  receiving server saw SPF or DKIM pass for the sender's domain. Without that, anyone could
  forge the sender's address to get past the spam folder.
- A rule never applies to an email whose answer is unknown: one the model could not decide.

`hugo triage` counts a rule as fired only when it changed or settled the label.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.store import Lesson, LessonKind
from hugo.triage.signals import LABELS, RESCUE_LABELS, UNSURE, Settled

SENDER_LABEL = "sender_label"
SENDER_NOT_LABEL = "sender_not_label"
PROTECTED = frozenset({"important", "personal"})


@dataclass(frozen=True)
class RuleOutcome:
    """What a matching rule did: `label` is the new label, or None when it did not apply."""

    lesson: Lesson
    label: str | None
    reason: str

    @property
    def settled(self) -> Settled | None:
        """The label as code settled it, with the lesson behind it, or None."""
        return None if self.label is None else Settled(self.label, self.reason, (self.lesson.id,))


def rule_for(sender: str, lesson: Lesson) -> bool:
    """Whether `lesson` is a well-formed rule for exactly this sender address."""
    rule = lesson.rule or {}
    return (
        lesson.kind is LessonKind.RULE
        and bool(sender)
        and lesson.scope == f"sender:{sender}"
        and rule.get("type") in (SENDER_LABEL, SENDER_NOT_LABEL)
        and rule.get("label") in LABELS
        and not (rule.get("type") == SENDER_NOT_LABEL and rule.get("label") in PROTECTED)
    )


def sender_rule(sender: str, lessons: Sequence[Lesson]) -> Lesson | None:
    """The oldest rule for this exact sender, or None."""
    matching = sorted((lesson for lesson in lessons if rule_for(sender, lesson)), key=_id)
    return matching[0] if matching else None


def before_model(rule: Lesson) -> bool:
    """Whether the rule may settle an email before the model is asked: only a rule that
    makes it important or personal, which cannot hide anything the owner needs."""
    data = rule.rule or {}
    return data.get("type") == SENDER_LABEL and data.get("label") in PROTECTED


def apply_rule(
    rule: Lesson,
    *,
    current: str | None,
    in_spam: bool,
    authenticated: bool | None,
    owner_label: str | None = None,
) -> RuleOutcome:
    """Apply `rule` to an email whose label so far is `current`.

    `current` is None before the model is asked, which only `before_model` rules allow.
    `owner_label` is a label the owner gave this very email, if any.
    """
    data: dict[str, Any] = dict(rule.rule or {})
    target = str(data.get("label"))
    new = target if data.get("type") == SENDER_LABEL else UNSURE
    refusal = _refusal(
        rule,
        new,
        target,
        current=current,
        in_spam=in_spam,
        authenticated=authenticated,
        owner_label=owner_label,
    )
    if refusal is not None:
        return RuleOutcome(rule, None, refusal)
    return RuleOutcome(rule, new, f"promoted lesson {rule.id}")


def _refusal(
    rule: Lesson,
    new: str,
    target: str,
    *,
    current: str | None,
    in_spam: bool,
    authenticated: bool | None,
    owner_label: str | None,
) -> str | None:
    """Why the rule may not turn `current` into `new`, or None when it may."""
    not_label = (rule.rule or {}).get("type") == SENDER_NOT_LABEL
    checks = (
        (current is None and not before_model(rule), "it applies only after the model answers"),
        (not_label and current != target, f"the label is not {target}"),
        (new == current, "the label already agrees"),
        (owner_label in PROTECTED and new != owner_label, f"the owner called it {owner_label}"),
        (current in PROTECTED, f"the model called it {current}"),
        (
            _keeps_out_of_spam(new, current=current, in_spam=in_spam) and authenticated is not True,
            "it would keep mail out of spam, and the sender is not authenticated",
        ),
    )
    return next((why for refused, why in checks if refused), None)


def _keeps_out_of_spam(new: str, *, current: str | None, in_spam: bool) -> bool:
    if new == "spam":
        return False
    if in_spam:
        return new in RESCUE_LABELS
    # In the inbox: spam would go to Hugo/Review, and before the model it might have.
    return current in (None, "spam")


def _id(lesson: Lesson) -> int:
    return lesson.id
