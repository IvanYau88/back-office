"""The owner's linked notes in `state.db`: a note per person, project, or plan, and its lines.

A line is the owner's own words, a sentence code copied from an email, or a job application's
state in code's words. Anything not from the owner waits as a proposal until the owner keeps it
in The Hub, and the schema holds that too. Dismissing or deleting a line removes its text for
good; `note_sources` keeps only its pointer, so it is never proposed again. raw_log gets ids
and counts, never a title or a line.
"""

import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from hugo.brain.db import BrainError
from hugo.brain.store import Actor, Brain, LogKind, Run
from hugo.runtime.clock import iso

NOTE_SKILL = "note-line"  # the skill, and the name of every run that changes notes
KINDS = ("person", "project", "plan")
MAX_TITLE = 80
MAX_TEXT = 300
MIN_LINK = 4  # a shorter title would link by accident


class NotesError(BrainError):
    """A note or line that is not there, or text that may not be stored. For people to read."""


@dataclass(frozen=True)
class Line:
    id: int
    note_id: int
    text: str  # the owner's words, or the sender's: `source` says which
    detail: str  # code's words
    source: str  # owner, email, or application
    source_ref: str | None
    status: str  # proposed or kept
    edited: bool
    said_at: str


@dataclass(frozen=True)
class Note:
    id: int
    kind: str
    title: str
    lines: list[Line] = field(default_factory=list)

    @property
    def kept(self) -> list[Line]:
        return [line for line in self.lines if line.status == "kept"]

    @property
    def proposed(self) -> list[Line]:
        return [line for line in self.lines if line.status == "proposed"]


def notes(brain: Brain) -> list[Note]:
    """Every note with its lines, newest line first, by title."""
    lines: dict[int, list[Line]] = {}
    for row in brain.conn.execute("SELECT * FROM note_lines ORDER BY said_at DESC, id DESC"):
        lines.setdefault(row["note_id"], []).append(
            Line(
                row["id"],
                row["note_id"],
                row["text"],
                row["detail"],
                row["source"],
                row["source_ref"],
                row["status"],
                bool(row["edited"]),
                row["said_at"],
            )
        )
    rows = brain.conn.execute("SELECT * FROM notes ORDER BY title, id").fetchall()
    return [Note(r["id"], r["kind"], r["title"], lines.get(r["id"], [])) for r in rows]


def note_mail(brain: Brain) -> dict[str, int]:
    """The ledger id of each email a line came from, by the line's source pointer."""
    rows = brain.conn.execute(
        "SELECT l.source_ref, min(m.id) FROM note_lines l JOIN messages m "
        "ON l.source_ref = substr('mail:' || m.message_id, 1, 200) "
        "WHERE l.source = 'email' GROUP BY l.source_ref"
    ).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def proposals(brain: Brain) -> int:
    row = brain.conn.execute("SELECT count(*) FROM note_lines WHERE status = 'proposed'").fetchone()
    return int(row[0])


def linked(note: Note, others: Sequence[Note]) -> list[Note]:
    """The kept notes that this one names or that name it, by title as whole words."""
    return [
        o for o in others if o.id != note.id and o.kept and (_names(note, o) or _names(o, note))
    ]


def _names(note: Note, other: Note) -> bool:
    if len(other.title) < MIN_LINK:
        return False
    said = " ".join([note.title, *(line.text for line in note.kept)])
    return re.search(rf"(?<!\w){re.escape(other.title)}(?!\w)", said, re.IGNORECASE) is not None


def clean(text: str, limit: int, what: str) -> str:
    """One line of plain text, with nothing invisible in it."""
    kept = "".join(" " if c.isspace() else c for c in text)
    kept = "".join(c for c in kept if unicodedata.category(c) not in {"Cc", "Cf", "Co", "Cs"})
    kept = " ".join(kept.split())
    if not kept:
        raise NotesError(f"write the {what} first")
    if len(kept) > limit:
        raise NotesError(f"keep the {what} under {limit} characters")
    return kept


# --- what the owner does --------------------------------------------------------------------


def owner_line(brain: Brain, run: Run, *, title: str, kind: str, text: str, now: datetime) -> int:
    """The owner's own line, on the note with that title or a new one. Returns the note's id."""
    if kind not in KINDS:
        raise NotesError("choose a person, a project, or a plan")
    title, text = clean(title, MAX_TITLE, "title"), clean(text, MAX_TEXT, "note")
    with brain.transaction():
        note_id = note_for(brain, title, kind, now=now)
        line_id = _insert(brain, run, note_id, text=text, source="owner", said_at=iso(now), now=now)
        _log(brain, run, line_id, "added")
    return note_id


def keep(brain: Brain, run: Run, line_id: int, *, now: datetime) -> int:
    """Keep a proposed line. An application's newer state replaces its older one."""
    with brain.transaction():
        row = _line(brain, line_id)
        brain.conn.execute(
            "UPDATE note_lines SET status = 'kept', decided_at = ? "
            "WHERE id = ? AND status = 'proposed'",
            (iso(now), line_id),
        )
        if row["source"] == "application":
            brain.conn.execute(
                "DELETE FROM note_lines WHERE source = 'application' AND id < ? "
                "AND source_ref GLOB ?",
                (line_id, _application_prefix(row["source_ref"]) + "*"),
            )
        _log(brain, run, line_id, "kept")
    return int(row["note_id"])


def edit(brain: Brain, run: Run, line_id: int, text: str) -> int:
    text = clean(text, MAX_TEXT, "note")
    with brain.transaction():
        row = _line(brain, line_id)
        brain.conn.execute(
            "UPDATE note_lines SET text = ?, edited = 1 WHERE id = ?", (text, line_id)
        )
        _log(brain, run, line_id, "edited")
    return int(row["note_id"])


def remove(brain: Brain, run: Run, line_id: int) -> int | None:
    """Dismiss or delete a line, and its note once it is empty. Returns the note if it stays."""
    with brain.transaction():
        note_id = int(_line(brain, line_id)["note_id"])
        brain.conn.execute("DELETE FROM note_lines WHERE id = ?", (line_id,))
        _log(brain, run, line_id, "removed")
        drop_empty(brain)
        left = brain.conn.execute("SELECT 1 FROM notes WHERE id = ?", (note_id,)).fetchone()
    return None if left is None else note_id


# --- what the nightly job does ----------------------------------------------------------------


def seen(brain: Brain, ref: str) -> bool:
    row = brain.conn.execute("SELECT 1 FROM note_sources WHERE ref = ?", (ref,)).fetchone()
    return row is not None


def mark_seen(brain: Brain, run: Run, ref: str) -> None:
    brain.conn.execute(
        "INSERT OR IGNORE INTO note_sources (ref, run_id) VALUES (?, ?)", (ref, run.id)
    )


def propose(
    brain: Brain,
    run: Run,
    *,
    title: str,
    kind: str,
    text: str,
    detail: str,
    source: str,
    ref: str,
    said_at: str,
    now: datetime,
) -> int:
    """A line for the owner to keep or dismiss. An application's newer state takes the place of
    an older one still waiting. The caller holds the transaction."""
    note_id = note_for(brain, clean(title, MAX_TITLE, "title"), kind, now=now)
    if source == "application":
        brain.conn.execute(
            "DELETE FROM note_lines WHERE source = 'application' AND status = 'proposed' "
            "AND source_ref GLOB ?",
            (_application_prefix(ref) + "*",),
        )
    line_id = _insert(
        brain,
        run,
        note_id,
        text=text,
        detail=detail,
        source=source,
        ref=ref,
        said_at=said_at,
        now=now,
    )
    drop_empty(brain)
    mark_seen(brain, run, ref)
    _log(brain, run, line_id, "proposed", actor=Actor.CODE)
    return line_id


def note_for(brain: Brain, title: str, kind: str, *, now: datetime) -> int:
    row = brain.conn.execute("SELECT id FROM notes WHERE title = ?", (title,)).fetchone()
    if row is not None:
        return int(row[0])
    cursor = brain.conn.execute(
        "INSERT INTO notes (kind, title, created_at) VALUES (?, ?, ?)", (kind, title, iso(now))
    )
    return int(cursor.lastrowid or 0)


def drop_empty(brain: Brain) -> None:
    brain.conn.execute("DELETE FROM notes WHERE id NOT IN (SELECT note_id FROM note_lines)")


def _application_prefix(ref: str) -> str:
    """ "application:<id>:" of an "application:<id>:<state>" ref."""
    return ":".join(ref.split(":")[:2]) + ":"


def _line(brain: Brain, line_id: int) -> sqlite3.Row:
    row: sqlite3.Row | None = brain.conn.execute(
        "SELECT * FROM note_lines WHERE id = ?", (line_id,)
    ).fetchone()
    if row is None:
        raise NotesError("that note line is gone")
    return row


def _insert(
    brain: Brain,
    run: Run,
    note_id: int,
    *,
    text: str,
    source: str,
    said_at: str,
    now: datetime,
    detail: str = "",
    ref: str | None = None,
) -> int:
    owner = source == "owner"
    cursor = brain.conn.execute(
        "INSERT INTO note_lines (note_id, text, detail, source, source_ref, status, said_at, "
        "run_id, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            note_id,
            text,
            detail,
            source,
            ref,
            "kept" if owner else "proposed",
            said_at,
            run.id,
            iso(now) if owner else None,
        ),
    )
    return int(cursor.lastrowid or 0)


def _log(brain: Brain, run: Run, line_id: int, did: str, *, actor: Actor = Actor.OWNER) -> None:
    brain.log(run, LogKind.MEMORY_CHANGE, actor, item_ref=f"note:{line_id}", data={"did": did})
