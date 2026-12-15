"""The owner's corrections of triage decisions: given with `hugo correct`, or seen in the mailbox.

A correction names one email Hugo decided in one triage run, and either the label it should have
had, or, for a move where only that is known, the label it should not have had. Each one is a
row in `corrections`, a `correction` entry in `raw_log` by the owner, and an episode. A
correction that agrees with Hugo is refused, and so is the same correction twice.

`hugo review` numbers a run's decisions in the order Hugo made them, so `hugo correct RUN N`
names an email without its address or subject.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from hugo.brain.db import BrainError
from hugo.brain.mailstate import message_record
from hugo.brain.store import Actor, Brain, LogKind, Run, now_iso
from hugo.triage.signals import LABELS

# The topics the owner sorts important mail by, as in the eval set's `topic` column.
TOPICS = ("work", "orders", "recruiting", "personal", "general")
TRIAGE_SKILL = "yahoo-triage"


class CorrectionError(BrainError):
    """A correction was refused: unknown run or email, a bad label or topic, or no change."""


@dataclass(frozen=True)
class ReviewItem:
    """One decision of a triage run, as `hugo review` shows it. Never a body."""

    number: int
    item_ref: str
    sender: str
    subject: str
    label: str | None  # None: the model could not decide
    status: str
    planned_folder: str | None
    message_id: str
    authenticated: bool | None


@dataclass(frozen=True)
class Correction:
    id: int
    at: str
    run_id: str
    triage_run_id: str
    source: str  # owner (hugo correct) or detected (a move in the mailbox)
    sender: str
    message_id: str
    folder: str
    uidvalidity: int
    uid: int
    hugo_label: str | None
    label: str | None
    not_label: str | None
    topic: str | None

    @property
    def verdict(self) -> tuple[str, str]:
        """("label", X) or ("not_label", X): what this correction says about the sender's mail."""
        if self.label is not None:
            return ("label", self.label)
        return ("not_label", str(self.not_label))

    @property
    def email_key(self) -> str:
        """One email, wherever it was: its Message-ID, or its place when it has none."""
        return self.message_id or f"{self.folder}:{self.uidvalidity}:{self.uid}"

    def describe(self) -> str:
        said = self.hugo_label or "undecided"
        if self.label is not None:
            right = self.label + (f" ({self.topic})" if self.topic else "")
            return f"{said} -> {right}"
        return f"{said}, not {self.not_label}"


def latest_triage_run(brain: Brain) -> str:
    """The newest dry-run triage run that decided anything."""
    row = brain.conn.execute(
        "SELECT r.id FROM runs r WHERE r.skill = ? AND r.dry_run = 1 AND EXISTS "
        "(SELECT 1 FROM raw_log l WHERE l.run_id = r.id AND l.kind = 'action') "
        "ORDER BY r.started_at DESC, r.rowid DESC LIMIT 1",
        (TRIAGE_SKILL,),
    ).fetchone()
    if row is None:
        raise CorrectionError("no dry-run triage run has decided anything yet: run hugo triage")
    return str(row[0])


def review_items(brain: Brain, run_id: str) -> list[ReviewItem]:
    """Every email `run_id` decided, numbered from 1 in the order it decided them."""
    run = brain.conn.execute("SELECT skill FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None or run[0] != TRIAGE_SKILL:
        raise CorrectionError(f"{run_id} is not a triage run")
    refs = [
        str(row[0])
        for row in brain.conn.execute(
            "SELECT item_ref FROM raw_log WHERE run_id = ? AND kind = 'action' ORDER BY id",
            (run_id,),
        )
    ]
    items = []
    for number, ref in enumerate(refs, 1):
        label, status = _decided_label(brain, run_id, ref)
        planned = _planned_folder(brain, run_id, ref)
        place = _place(ref)
        row = brain.conn.execute(
            "SELECT * FROM messages WHERE folder = ? AND uidvalidity = ? AND uid = ?", place
        ).fetchone()
        record = message_record(row) if row is not None else None
        items.append(
            ReviewItem(
                number=number,
                item_ref=ref,
                sender=record.sender if record else "",
                subject=record.subject if record else "",
                label=label,
                status=status,
                planned_folder=planned,
                message_id=record.message_id if record else "",
                authenticated=record.authenticated if record else None,
            )
        )
    return items


def parse_batch(words: Sequence[str]) -> list[tuple[int, str, str | None]]:
    """ "3 important orders, 7 promo" as [(3, "important", "orders"), (7, "promo", None)].

    Commas are optional between corrections; each starts with an email number.
    """
    tokens = [word for word in re.split(r"[\s,]+", " ".join(words)) if word]
    parsed: list[tuple[int, str, str | None]] = []
    index = 0
    while index < len(tokens):
        if not tokens[index].isdigit():
            raise CorrectionError(f"expected an email number, not {tokens[index]!r}")
        number = int(tokens[index])
        if index + 1 >= len(tokens):
            raise CorrectionError(f"email {number} has no label")
        label = tokens[index + 1].lower()
        index += 2
        topic = None
        if index < len(tokens) and not tokens[index].isdigit():
            topic = tokens[index].lower()
            index += 1
        parsed.append((number, label, topic))
    if not parsed:
        raise CorrectionError("no corrections given")
    return parsed


def check_label(label: str, topic: str | None) -> None:
    if label not in LABELS:
        raise CorrectionError(f"{label!r} is not a label: use one of {', '.join(LABELS)}")
    if topic is not None:
        if label != "important":
            raise CorrectionError("only an important email has a topic")
        if topic not in TOPICS:
            raise CorrectionError(f"{topic!r} is not a topic: use one of {', '.join(TOPICS)}")


def correct(
    brain: Brain,
    run: Run,
    item: ReviewItem,
    *,
    triage_run_id: str,
    label: str,
    topic: str | None = None,
) -> Correction:
    """Record the owner's label for one reviewed email."""
    check_label(label, topic)
    if label == item.label:
        raise CorrectionError(f"email {item.number}: Hugo already said {label}, so nothing to fix")
    folder, uidvalidity, uid = _place(item.item_ref)
    return record_correction(
        brain,
        run,
        source="owner",
        triage_run_id=triage_run_id,
        sender=item.sender,
        message_id=item.message_id,
        place=(folder, uidvalidity, uid),
        hugo_label=item.label,
        label=label,
        topic=topic,
    )


def record_correction(
    brain: Brain,
    run: Run,
    *,
    source: str,
    triage_run_id: str,
    sender: str,
    message_id: str,
    place: tuple[str, int, int],
    hugo_label: str | None,
    label: str | None = None,
    not_label: str | None = None,
    topic: str | None = None,
) -> Correction:
    """Write one correction to `corrections`, `raw_log` (by the owner), and the episodes."""
    if (label is None) == (not_label is None):
        raise CorrectionError("a correction gives a label or a label that was wrong")
    if label is not None:
        check_label(label, topic)
        if label == hugo_label:
            raise CorrectionError(f"Hugo already said {label}, so nothing to fix")
    elif not_label not in LABELS:
        raise CorrectionError(f"{not_label!r} is not a label")
    if not sender:
        raise CorrectionError("the email's sender is unknown, so a correction could teach nothing")
    folder, uidvalidity, uid = place
    if _already(brain, sender, message_id, place, label=label, not_label=not_label):
        raise CorrectionError("that correction is already recorded")
    at = now_iso()
    with brain.transaction():
        log_id = brain.log(
            run,
            LogKind.CORRECTION,
            Actor.OWNER,
            item_ref=f"yahoo:{folder}:{uidvalidity}:{uid}",
            data={
                "source": source,
                "triage_run": triage_run_id,
                "hugo_label": hugo_label,
                "label": label,
                "not_label": not_label,
                "topic": topic,
            },
        )
        cursor = brain.conn.execute(
            "INSERT INTO corrections (at, run_id, triage_run_id, log_id, source, sender, "
            "message_id, folder, uidvalidity, uid, hugo_label, label, not_label, topic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                at,
                run.id,
                triage_run_id,
                log_id,
                source,
                sender,
                message_id,
                folder,
                uidvalidity,
                uid,
                hugo_label,
                label,
                not_label,
                topic,
            ),
        )
        correction = correction_by_id(brain, int(cursor.lastrowid or 0))
        who = "moved" if source == "detected" else "corrected"
        brain.add_episode(
            run,
            "correction",
            f"The owner {who} an email from {sender}: {correction.describe()}",
            scopes=[f"sender:{sender}"],
            at=at,
            log_id=log_id,
        )
    return correction


def corrections(brain: Brain, *, sender: str | None = None) -> list[Correction]:
    if sender is None:
        rows = brain.conn.execute("SELECT * FROM corrections ORDER BY id").fetchall()
    else:
        rows = brain.conn.execute(
            "SELECT * FROM corrections WHERE sender = ? ORDER BY id", (sender,)
        ).fetchall()
    return [_correction(row) for row in rows]


def correction_by_id(brain: Brain, correction_id: int) -> Correction:
    row = brain.conn.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchone()
    if row is None:
        raise CorrectionError(f"no correction {correction_id}")
    return _correction(row)


def owner_label_for(brain: Brain, message_id: str) -> str | None:
    """The label the owner last gave this email, if any."""
    if not message_id:
        return None
    row = brain.conn.execute(
        "SELECT label FROM corrections WHERE message_id = ? AND label IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (message_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def _already(
    brain: Brain,
    sender: str,
    message_id: str,
    place: tuple[str, int, int],
    *,
    label: str | None,
    not_label: str | None,
) -> bool:
    key = message_id or "{}:{}:{}".format(*place)
    return any(
        old.email_key == key and old.label == label and old.not_label == not_label
        for old in corrections(brain, sender=sender)
    )


def _decided_label(brain: Brain, run_id: str, ref: str) -> tuple[str | None, str]:
    """The label `run_id` ended with for `ref`, and the email's status."""
    rows = brain.conn.execute(
        "SELECT kind, data FROM raw_log WHERE run_id = ? AND item_ref = ? "
        "AND kind IN ('decision', 'needs_owner') ORDER BY id",
        (run_id, ref),
    ).fetchall()
    label: str | None = None
    status = "model_error"
    for kind, data in rows:
        if kind == "needs_owner":
            label, status = None, "needs_owner"
            continue
        values = json.loads(data)
        found = values.get("label")
        if found is None and isinstance(values.get("output"), dict):
            found = values["output"].get("label")
        if found is not None:
            label, status = str(found), "labelled"
    return label, status


def _planned_folder(brain: Brain, run_id: str, ref: str) -> str | None:
    row = brain.conn.execute(
        "SELECT data FROM raw_log WHERE run_id = ? AND item_ref = ? AND kind = 'action' "
        "ORDER BY id DESC LIMIT 1",
        (run_id, ref),
    ).fetchone()
    planned = json.loads(row[0]).get("planned_folder") if row is not None else None
    return None if planned is None else str(planned)


def _place(ref: str) -> tuple[str, int, int]:
    """("INBOX", 1717, 101) from "yahoo:INBOX:1717:101"; folder names may hold colons."""
    _, rest = ref.split(":", 1)
    folder, uidvalidity, uid = rest.rsplit(":", 2)
    return folder, int(uidvalidity), int(uid)


def _correction(row: object) -> Correction:
    return Correction(**{key: row[key] for key in Correction.__dataclass_fields__})  # type: ignore[index]
