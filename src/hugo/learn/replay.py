"""`hugo lesson replay ID`: what a candidate rule would change, before the owner promotes it.

It applies the rule to every email the message ledger knows and to the dev set, and lists each
email whose label would change, with the owner's own answer where there is one: their
correction, or their dev label. Then it scores the dev set with the rule on and gates that run
against the dev baseline. The test set is never used: lessons are tuned on dev only.

A changed email is a fix when the owner's answer agrees with the new label, wrong when it does
not, and uncorrected when the owner never said anything about it. A good lesson fixes the
emails it came from and changes nothing the owner did not correct.

A never-spam rule changes where an email goes, not its label: replay lists each spam-folder
email in the ledger it would rescue to Hugo/Rescued, or hand to the owner because the model
said spam. The dev set keeps no authentication result, so it changes no dev email.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.mailstate import message_record
from hugo.brain.store import Actor, Brain, Lesson, LessonKind, LessonStatus, LogKind, Run, now_iso
from hugo.evals.dataset import EvalSet
from hugo.evals.gate import GateResult
from hugo.learn.corrections import corrections, owner_label_for
from hugo.triage.pipeline import RESCUED
from hugo.triage.rules import (
    RuleOutcome,
    apply_never_spam,
    apply_rule,
    before_model,
    never_spam_for,
    rule_for,
)

DEV = "dev"


@dataclass(frozen=True)
class ReplayChange:
    where: str  # "ledger" or "dev"
    ref: str
    sender: str
    old: str | None
    new: str
    owner: str | None  # the owner's label for it, or "not X", or None
    action: str | None = None  # a never-spam rule's move, for example "rescue to Hugo/Rescued"

    @property
    def verdict(self) -> str:
        if self.owner is None:
            return "uncorrected"
        if self.owner.startswith("not "):
            return "fix" if self.new != self.owner[4:] else "wrong"
        return "fix" if self.new == self.owner else "wrong"


def check_replayable(lesson: Lesson) -> str:
    """The lesson's sender, or ValueError when it is not a sender rule that can be replayed."""
    if lesson.kind is not LessonKind.RULE or not lesson.scope.startswith("sender:"):
        raise ValueError(f"lesson {lesson.id} is not a sender rule, so it cannot be replayed")
    if lesson.status is LessonStatus.RETIRED:
        raise ValueError(f"lesson {lesson.id} is retired")
    sender = lesson.scope.split(":", 1)[1]
    if not (rule_for(sender, lesson) or never_spam_for(sender, lesson)):
        raise ValueError(f"lesson {lesson.id} is not a rule code can apply")
    return sender


def ledger_changes(brain: Brain, lesson: Lesson) -> list[ReplayChange]:
    """Every email in the message ledger whose label the rule would change."""
    sender = check_replayable(lesson)
    said = _owner_answers(brain, sender)
    if never_spam_for(sender, lesson):
        return _never_spam_changes(brain, lesson, sender, said)
    changes = []
    for row in brain.conn.execute(
        "SELECT * FROM messages WHERE sender = ? AND status = 'labelled' ORDER BY id", (sender,)
    ):
        record = message_record(row)
        outcome = _apply(
            lesson,
            record.label,
            in_spam=bool(record.in_spam),
            authenticated=record.authenticated,
            owner_label=owner_label_for(brain, record.message_id),
        )
        if outcome.label is not None:
            changes.append(
                ReplayChange(
                    where="ledger",
                    ref=f"yahoo:{record.folder}:{record.uidvalidity}:{record.uid}",
                    sender=sender,
                    old=record.label,
                    new=outcome.label,
                    owner=said.get(record.message_id) if record.message_id else None,
                )
            )
    return changes


def dev_changes(
    lesson: Lesson, eval_set: EvalSet, baseline: Mapping[str, Any]
) -> list[ReplayChange]:
    """Every dev email from the lesson's sender whose baseline label the rule would change.

    The dev set keeps no authentication result, so a rule that needs one leaves it alone.
    """
    sender = check_replayable(lesson)
    if eval_set.name != DEV:
        raise ValueError("a lesson is replayed on the dev set only, never the test set")
    if never_spam_for(sender, lesson):
        return []
    labels = {r["id"]: r.get("label") for r in baseline["emails"]}
    changes = []
    for email in eval_set.emails:
        if email.sender != sender:
            continue
        old = labels.get(email.id)
        outcome = _apply(lesson, old, in_spam=email.in_spam, authenticated=None, owner_label=None)
        if outcome.label is not None:
            changes.append(
                ReplayChange("dev", email.id, sender, old, outcome.label, email.expected)
            )
    return changes


def record_replay(
    brain: Brain,
    run: Run,
    lesson: Lesson,
    *,
    skill: str,
    skill_version: int,
    eval_run: str,
    result: GateResult,
    changes: Sequence[ReplayChange],
) -> int:
    """Keep the replay, so `hugo lesson promote` can require a passing one."""
    uncorrected = sum(1 for change in changes if change.verdict == "uncorrected")
    with brain.transaction():
        cursor = brain.conn.execute(
            "INSERT INTO lesson_replays (lesson_id, at, run_id, skill, skill_version, eval_run, "
            "baseline_run, gate_passed, changed, uncorrected) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lesson.id,
                now_iso(),
                run.id,
                skill,
                skill_version,
                eval_run,
                result.baseline_id,
                int(result.passed),
                len(changes),
                uncorrected,
            ),
        )
        replay_id = int(cursor.lastrowid or 0)
        brain.log(
            run,
            LogKind.OUTCOME,
            Actor.CODE,
            item_ref=f"lesson:{lesson.id}",
            data={
                "replay": replay_id,
                "eval_run": eval_run,
                "baseline_run": result.baseline_id,
                "gate_passed": result.passed,
                "changed": len(changes),
                "uncorrected": uncorrected,
                "skill_version": skill_version,
            },
        )
    return replay_id


def _never_spam_changes(
    brain: Brain, lesson: Lesson, sender: str, said: Mapping[str, str]
) -> list[ReplayChange]:
    """Every spam-folder email in the ledger the never-spam rule would rescue or hand over."""
    changes = []
    for row in brain.conn.execute(
        "SELECT * FROM messages WHERE sender = ? AND status = 'labelled' AND in_spam = 1 "
        "ORDER BY id",
        (sender,),
    ):
        record = message_record(row)
        ref = f"yahoo:{record.folder}:{record.uidvalidity}:{record.uid}"
        # As in triage, the rule sees the model's own answer, before the stranger overrule.
        model_label = _model_label(brain, record.run_id, ref) or record.label
        outcome = apply_never_spam(
            lesson,
            current=model_label,
            in_spam=True,
            authenticated=record.authenticated,
            owner_label=owner_label_for(brain, record.message_id),
        )
        if not outcome.fired or model_label is None:
            continue
        rescue = outcome.rescue
        changes.append(
            ReplayChange(
                where="ledger",
                ref=ref,
                sender=sender,
                old=record.label,
                new=model_label if rescue else "needs_owner",
                owner=said.get(record.message_id) if record.message_id else None,
                action=f"rescue to {RESCUED}" if rescue else "hand to the owner (model said spam)",
            )
        )
    return changes


def _model_label(brain: Brain, run_id: str, item_ref: str) -> str | None:
    """The model's own label for an email in a triage run, from the raw log, or None."""
    if not run_id:
        return None
    row = brain.conn.execute(
        "SELECT json_extract(data, '$.output.label') FROM raw_log WHERE run_id = ? "
        "AND item_ref = ? AND kind = 'decision' AND actor = 'hugo' ORDER BY id LIMIT 1",
        (run_id, item_ref),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] is not None else None


def _apply(
    lesson: Lesson,
    current: str | None,
    *,
    in_spam: bool,
    authenticated: bool | None,
    owner_label: str | None,
) -> RuleOutcome:
    """As `decide_email` applies a rule: before the model when it may, otherwise after."""
    return apply_rule(
        lesson,
        current=None if before_model(lesson) else current,
        in_spam=in_spam,
        authenticated=authenticated,
        owner_label=owner_label,
    )


def _owner_answers(brain: Brain, sender: str) -> dict[str, str]:
    """The owner's latest answer for each email of `sender`, by Message-ID."""
    answers: dict[str, str] = {}
    for correction in corrections(brain, sender=sender):
        if correction.message_id:
            answers[correction.message_id] = (
                correction.label if correction.label is not None else f"not {correction.not_label}"
            )
    return answers
