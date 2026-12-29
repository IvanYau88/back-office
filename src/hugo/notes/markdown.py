"""The kept notes as linked Markdown files in `data/notes/`, for reading in any notes app.

`state.db` is the source of truth, and The Hub is where notes change: the files are rebuilt
after every change. Only a file that starts with `MARK` is ever replaced or removed, so a file
the owner put in the folder is left alone.
"""

import os
import re
from collections.abc import Sequence
from pathlib import Path

from hugo.notes.store import Line, Note, linked

MARK = "<!-- Written by Hugo from The Hub. Edit it there: this file is rebuilt. -->"
SOURCES = {"owner": "you", "email": "an email", "application": "job tracking"}


def write_notes(found: Sequence[Note], folder: Path) -> int:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = [n for n in found if n.kept]
    names = {n.id: file_name(n) for n in kept}
    for note in kept:
        path = folder / f"{names[note.id]}.md"
        if path.exists() and not _ours(path):
            continue
        temp = folder / f".{names[note.id]}.tmp"
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
            file.write(render(note, linked(note, kept)))
        temp.replace(path)
    wanted = set(names.values())
    for path in folder.glob("*.md"):
        if path.stem not in wanted and _ours(path):
            path.unlink()
    return len(kept)


def file_name(note: Note) -> str:
    """The title as a safe file name; the id keeps two alike apart."""
    safe = re.sub(r"[^\w .-]", "", note.title).strip(" .")[:60]
    return f"{safe or 'Note'} ({note.id})"


def render(note: Note, links: Sequence[Note]) -> str:
    lines = [MARK, f"# {_plain(note.title)}", "", f"Kind: {note.kind}", ""]
    lines += [_line(line) for line in note.kept]
    if links:
        lines += ["", "Linked: " + ", ".join(f"[[{file_name(n)}]]" for n in links)]
    return "\n".join(lines) + "\n"


def _line(line: Line) -> str:
    said = _plain(line.text)
    if line.source == "email" and not line.edited:
        said = f'"{said}"'
    parts = ". ".join(p for p in (_plain(line.detail), said) if p)
    return f"- {parts} ({line.said_at[:10]}, from {SOURCES[line.source]})"


def _plain(text: str) -> str:
    """Text that stays text: no link, image, or HTML from a sender's words."""
    return re.sub(r"([\\`*_\[\]<>#!|])", r"\\\1", text)


def _ours(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8") as file:
            return file.readline().rstrip("\n") == MARK
    except OSError, UnicodeDecodeError:
        return False
