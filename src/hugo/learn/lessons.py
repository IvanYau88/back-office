"""Candidate lessons from the owner's corrections, and the rules for promoting and pruning them.

One correction is noise. When the same correction, the same sender address and the same
verdict, holds for at least two different emails, code proposes one candidate rule lesson for
that exact address. Two rescues from the spam folder, by a move or by a label other than spam,
make a never-spam rule. Each lesson keeps its provenance: the corrections, their runs, and
their emails. A sender whose corrections disagree, two different labels, a label and "not that
label", or spam and a rescue, learns no rule of that kind: the corrections cancel, code retires
the candidate, and `hugo lesson list` says so. Only the latest correction of each email counts.

A candidate becomes a rule that code applies only when the owner promotes it, and only after
`hugo lesson replay` passed the release gate for the current skill version.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hugo.brain.db import BrainError
from hugo.brain.store import Actor, Brain, Lesson, LessonStatus, LogKind, Run
from hugo.learn.corrections import Correction, corrections
from hugo.triage.rules import PROTECTED, SENDER_LABEL, SENDER_NEVER_SPAM, SENDER_NOT_LABEL

LESSON_SOURCE = "corrections"
MIN_CORRECTIONS = 2


@dataclass(frozen=True)
class Contradiction:
    """A sender whose corrections disagree, so they teach no rule of that kind."""

    sender: str
    verdicts: dict[str, int]  # "promo": 2, "not spam": 1, ...
    kind: str = "label"  # "label": no label rule; "never_spam": no never-spam rule

    def describe(self) -> str:
        said = ", ".join(f"{count} say {verdict}" for verdict, count in self.verdicts.items())
        what = "no label rule" if self.kind == "label" else "no never-spam rule"
        return f"{self.sender}: corrections disagree ({said}), so they cancel: {what}"


@dataclass(frozen=True)
class Provenance:
    corrections: tuple[int, ...]
    runs: tuple[str, ...]
    message_ids: tuple[str, ...]


def latest_per_email(found: Sequence[Correction]) -> list[Correction]:
    """Only the newest correction of each email: the owner may change their mind."""
    latest: dict[str, Correction] = {}
    for correction in sorted(found, key=lambda c: c.id):
        latest[correction.email_key] = correction
    return sorted(latest.values(), key=lambda c: c.id)


def contradiction(sender: str, found: Sequence[Correction]) -> Contradiction | None:
    """Corrections of `sender` that disagree on the label, so no label rule is learned."""
    current = latest_per_email(found)
    labels = {c.label for c in current if c.label is not None}
    not_labels = {c.not_label for c in current if c.not_label is not None}
    if len(labels) <= 1 and not labels & not_labels:
        return None
    return Contradiction(sender, _counts(current))


def spam_contradiction(
    brain: Brain, sender: str, found: Sequence[Correction]
) -> Contradiction | None:
    """Rescues of `sender` from spam and corrections that call its mail spam, which cancel."""
    current = latest_per_email(found)
    if not any(c.label == "spam" for c in current) or not rescues(brain, current):
        return None
    return Contradiction(sender, _counts(current), kind="never_spam")


def rescues(brain: Brain, found: Sequence[Correction]) -> list[Correction]:
    """The corrections that say an email does not belong in spam: a move out of the spam
    folder, or a label other than spam for an email Hugo found there."""
    return [
        c
        for c in latest_per_email(found)
        if c.not_label == "spam" or (c.label not in (None, "spam") and _found_in_spam(brain, c))
    ]


def contradictions(brain: Brain) -> list[Contradiction]:
    by_sender: dict[str, list[Correction]] = defaultdict(list)
    for correction in corrections(brain):
        by_sender[correction.sender].append(correction)
    found: list[Contradiction] = []
    for sender, items in sorted(by_sender.items()):
        found += [
            item
            for item in (contradiction(sender, items), spam_contradiction(brain, sender, items))
            if item is not None
        ]
    return found


def update_candidates(brain: Brain, run: Run, sender: str) -> list[int]:
    """Propose, or retire, candidate lessons for `sender` after a new correction.

    Label rules come from the same label on two emails; a never-spam rule from two rescues out
    of the spam folder. Returns the ids of new candidates.
    """
    found = corrections(brain, sender=sender)
    own = [lesson for lesson in _lessons_for(brain, sender) if lesson.produced_by == LESSON_SOURCE]
    created: list[int] = []
    if contradiction(sender, found) is not None:
        _retire(brain, run, own, never_spam=False)
    else:
        created += _label_candidates(brain, run, sender, own, found)
    if spam_contradiction(brain, sender, found) is not None:
        _retire(brain, run, own, never_spam=True)
    else:
        created += _never_spam_candidate(brain, run, sender, own, rescues(brain, found))
    return created


def _label_candidates(
    brain: Brain, run: Run, sender: str, own: Sequence[Lesson], found: Sequence[Correction]
) -> list[int]:
    groups: dict[tuple[str, str], list[Correction]] = defaultdict(list)
    for correction in latest_per_email(found):
        groups[correction.verdict].append(correction)
    created = []
    for (kind, label), items in sorted(groups.items()):
        # "Not spam" teaches a never-spam rule instead, and important or personal mail is
        # never pushed away from its label.
        if len(items) < MIN_CORRECTIONS or (
            kind == "not_label" and (label in PROTECTED or label == "spam")
        ):
            continue
        rule = {"type": SENDER_LABEL if kind == "label" else SENDER_NOT_LABEL, "label": label}
        statement = (
            f"Mail from {sender} is {label}"
            if kind == "label"
            else f"Mail from {sender} is not {label}"
        ) + f", as the owner corrected {len(items)} emails"
        created += _propose(
            brain, run, sender, own=own, rule=rule, statement=statement, items=items
        )
    return created


def _never_spam_candidate(
    brain: Brain, run: Run, sender: str, own: Sequence[Lesson], rescued: Sequence[Correction]
) -> list[int]:
    if len(rescued) < MIN_CORRECTIONS:
        return []
    statement = (
        f"Mail from {sender} is never spam, as the owner rescued {len(rescued)} emails from "
        "the spam folder"
    )
    return _propose(
        brain,
        run,
        sender,
        own=own,
        rule={"type": SENDER_NEVER_SPAM},
        statement=statement,
        items=rescued,
    )


def _propose(
    brain: Brain,
    run: Run,
    sender: str,
    *,
    own: Sequence[Lesson],
    rule: dict[str, str],
    statement: str,
    items: Sequence[Correction],
) -> list[int]:
    """A new candidate for `rule`, or more evidence for the one that exists."""
    if any(lesson.rule == rule and lesson.status is not LessonStatus.RETIRED for lesson in own):
        _link(brain, run, own, rule, items)
        return []
    lesson_id = brain.add_candidate_lesson(
        run,
        statement,
        scope=f"sender:{sender}",
        produced_by=LESSON_SOURCE,
        run_ids=[*(c.triage_run_id for c in items), *(c.run_id for c in items)],
        rule=rule,
    )
    _link_ids(brain, run, lesson_id, items)
    return [lesson_id]


def _retire(brain: Brain, run: Run, own: Sequence[Lesson], *, never_spam: bool) -> None:
    for lesson in own:
        is_never_spam = (lesson.rule or {}).get("type") == SENDER_NEVER_SPAM
        if lesson.status is LessonStatus.CANDIDATE and is_never_spam == never_spam:
            brain.retire_lesson(
                run, lesson.id, actor=Actor.CODE, why="the owner's corrections now disagree"
            )


def _counts(current: Sequence[Correction]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for c in current:
        counts[c.label if c.label is not None else f"not {c.not_label}"] += 1
    return dict(sorted(counts.items()))


def _found_in_spam(brain: Brain, correction: Correction) -> bool:
    row = brain.conn.execute(
        "SELECT in_spam FROM messages WHERE folder = ? AND uidvalidity = ? AND uid = ?",
        (correction.folder, correction.uidvalidity, correction.uid),
    ).fetchone()
    return row is not None and row[0] == 1


def provenance(brain: Brain, lesson_id: int) -> Provenance:
    rows = brain.conn.execute(
        "SELECT c.id, c.run_id, c.triage_run_id, c.message_id FROM lesson_corrections lc "
        "JOIN corrections c ON c.id = lc.correction_id WHERE lc.lesson_id = ? ORDER BY c.id",
        (lesson_id,),
    ).fetchall()
    runs = dict.fromkeys(run for row in rows for run in (row[2], row[1]))
    return Provenance(
        corrections=tuple(int(row[0]) for row in rows),
        runs=tuple(runs),
        message_ids=tuple(str(row[3]) for row in rows if row[3]),
    )


def latest_replay(brain: Brain, lesson_id: int) -> dict[str, Any] | None:
    row = brain.conn.execute(
        "SELECT * FROM lesson_replays WHERE lesson_id = ? ORDER BY id DESC LIMIT 1", (lesson_id,)
    ).fetchone()
    return None if row is None else dict(row)


def promote(brain: Brain, run: Run, lesson_id: int, *, skill: str, skill_version: int) -> None:
    """The owner promotes a candidate, which needs a passing replay for this skill version."""
    passed = brain.conn.execute(
        "SELECT 1 FROM lesson_replays WHERE lesson_id = ? AND skill = ? AND skill_version = ? "
        "AND gate_passed = 1 LIMIT 1",
        (lesson_id, skill, skill_version),
    ).fetchone()
    if passed is None:
        raise BrainError(
            f"lesson {lesson_id} has no replay that passed the gate for {skill} "
            f"v{skill_version}: run hugo lesson replay {lesson_id} first"
        )
    brain.promote_lesson(run, lesson_id, approved_by=Actor.OWNER)


def prunable(brain: Brain) -> list[Lesson]:
    """Promoted lessons that never fired, oldest promotion first."""
    found = [
        lesson
        for lesson in brain.lessons(statuses=[LessonStatus.PROMOTED])
        if lesson.fired_count == 0
    ]
    return sorted(found, key=lambda lesson: (lesson.promoted_at or "", lesson.id))


def _lessons_for(brain: Brain, sender: str) -> list[Lesson]:
    return [lesson for lesson in brain.lessons() if lesson.scope == f"sender:{sender}"]


def _link(
    brain: Brain,
    run: Run,
    own: Sequence[Lesson],
    rule: dict[str, str],
    items: Sequence[Correction],
) -> None:
    for lesson in own:
        if lesson.rule == rule and lesson.status is not LessonStatus.RETIRED:
            _link_ids(brain, run, lesson.id, items)


def _link_ids(brain: Brain, run: Run, lesson_id: int, items: Sequence[Correction]) -> None:
    """Record the corrections behind a lesson, and log the ones that are new."""
    known = {
        int(row[0])
        for row in brain.conn.execute(
            "SELECT correction_id FROM lesson_corrections WHERE lesson_id = ?", (lesson_id,)
        )
    }
    new = [c.id for c in items if c.id not in known]
    if not new:
        return
    with brain.transaction():
        brain.conn.executemany(
            "INSERT INTO lesson_corrections (lesson_id, correction_id) VALUES (?, ?)",
            [(lesson_id, correction_id) for correction_id in new],
        )
        brain.log(
            run,
            LogKind.MEMORY_CHANGE,
            Actor.CODE,
            item_ref=f"lesson:{lesson_id}",
            data={"change": "lesson_evidence", "corrections": new},
        )
