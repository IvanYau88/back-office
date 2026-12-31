"""The Notes page: lines Hugo proposes, for the owner to keep or dismiss, and the kept notes
with their links. Titles and lines may be a sender's words, so everything is escaped, each line
says where it came from, and an email's sentence stands in quotes until the owner edits it."""

from collections.abc import Mapping, Sequence

from hugo.board.page import Context, _e, _plural, day, shell
from hugo.board.views import Hub
from hugo.notes.store import KINDS, MAX_TEXT, MAX_TITLE, Line, Note, linked

KIND_NAMES = {"person": "Person", "project": "Project", "plan": "Plan"}


def notes_page(
    data: Hub, ctx: Context, found: Sequence[Note], *, picked: int | None, mail: Mapping[str, int]
) -> str:
    """`mail` is the ledger id of each email a line came from, by its source pointer."""
    kept = [n for n in found if n.kept]
    waiting = [(n, line) for n in found for line in n.proposed]
    lead = _plural(len(kept), "note")
    if waiting:
        lead += f", {_plural(len(waiting), 'line')} to check"
    note = next((n for n in kept if n.id == picked), kept[0] if kept else None)
    main = (
        f'<h1>Notes</h1><p class="lead">{_e(lead)}</p>'
        + (_proposals(waiting, ctx, mail) if waiting else "")
        + (
            f'<div class="dgrid">{_list(kept, note)}{_record(note, kept, ctx, mail)}</div>'
            if note is not None
            else '<p class="empty">No notes yet. Keep a line Hugo proposes, or write one.</p>'
        )
        + _new(ctx)
    )
    return shell("Notes - The Hub", "notes", data, ctx, main)


def _proposals(waiting: Sequence[tuple[Note, Line]], ctx: Context, mail: Mapping[str, int]) -> str:
    rows = "".join(
        f'<li><div class="nl"><span class="chip">{_e(KIND_NAMES[note.kind])}</span>'
        f'<span class="t">{_e(note.title)}</span>{_words(line)}{_source(line, ctx, mail)}</div>'
        f'<div class="actions">{_button(line, "keep", "Keep", ctx, "small")}'
        f"{_button(line, 'delete', 'Dismiss', ctx, 'quiet small')}</div></li>"
        for note, line in waiting
    )
    return (
        '<section class="sheet note-props first" aria-labelledby="props-h"><div class="sheet-head">'
        '<h2 id="props-h">Worth keeping?</h2>'
        '<span class="note">Used once you keep it</span></div>'
        f'<ul class="nlines">{rows}</ul></section>'
    )


def _list(kept: Sequence[Note], picked: Note | None) -> str:
    groups: list[str] = []
    for kind in KINDS:
        members = [n for n in kept if n.kind == kind]
        if not members:
            continue
        rows = "".join(
            f'<a class="q{" on" if picked and n.id == picked.id else ""}" href="/notes?n={n.id}"'
            f"{' aria-current="true"' if picked and n.id == picked.id else ''}>"
            f'<span class="t">{_e(n.title)}</span>'
            f'<span class="stamp">{_plural(len(n.kept), "line")}</span></a>'
            for n in members
        )
        name = {"person": "People", "project": "Projects", "plan": "Plans"}[kind]
        ruled = " ruled" if groups else ""
        groups.append(
            f'<div class="sheet-head{ruled}"><h2>{name}</h2>'
            f'<span class="note">{len(members)}</span></div><div class="qlist">{rows}</div>'
        )
    return f'<section class="sheet queue notes" aria-label="Your notes">{"".join(groups)}</section>'


def _record(note: Note, kept: Sequence[Note], ctx: Context, mail: Mapping[str, int]) -> str:
    lines = "".join(
        f'<li><div class="nl">{_words(line)}{_source(line, ctx, mail)}</div>'
        f'<div class="actions">{_edit(line, ctx)}'
        f"{_button(line, 'delete', 'Delete', ctx, 'quiet small')}</div></li>"
        for line in note.kept
    )
    links = linked(note, kept)
    shown = "".join(f'<a href="/notes?n={n.id}">{_e(n.title)}</a>' for n in links)
    return (
        '<section class="sheet record" aria-labelledby="note-h"><div class="record-head"><div>'
        f'<p class="eyebrow">{_e(KIND_NAMES[note.kind])}</p>'
        f'<h2 id="note-h">{_e(note.title)}</h2></div></div>'
        f'<ul class="nlines">{lines}</ul>'
        + (f'<p class="note-links"><span>Linked</span>{shown}</p>' if links else "")
        + f'<div class="sheet-body">{_add(ctx, note)}</div></section>'
    )


def _words(line: Line) -> str:
    text = _e(line.text)
    if line.source == "email" and not line.edited:
        text = f"\N{LEFT DOUBLE QUOTATION MARK}{text}\N{RIGHT DOUBLE QUOTATION MARK}"
    both = [f'<span class="d">{_e(line.detail)}</span>' if line.detail else "", text]
    return f'<p class="w">{"".join(p for p in both if p)}</p>'


def _source(line: Line, ctx: Context, mail: Mapping[str, int]) -> str:
    said = _e(day(line.said_at, ctx.zone))
    if line.source == "owner":
        where = "Your words"
    elif line.source == "application":
        where = '<a href="/jobs">Job tracking</a>'
    else:
        ledger = mail.get(line.source_ref or "")
        where = f'<a href="/email?m={ledger}">Email</a>' if ledger else "Email"
    edited = ", edited by you" if line.edited else ""
    return f'<span class="stamp">{where} · {said}{edited}</span>'


def _token(ctx: Context) -> str:
    return f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'


def _button(line: Line, do: str, name: str, ctx: Context, style: str) -> str:
    return (
        f'<form method="post" action="/notes/{line.id}">{_token(ctx)}'
        f'<button class="btn {style}" name="do" value="{do}" type="submit">{name}</button></form>'
    )


def _edit(line: Line, ctx: Context) -> str:
    if not line.text:
        return ""
    return (
        '<details class="fix"><summary class="btn quiet small">Edit</summary>'
        f'<form method="post" action="/notes/{line.id}" class="mform">{_token(ctx)}'
        f'<label><span>What it should say</span><input name="text" required '
        f'maxlength="{MAX_TEXT}" autocomplete="off" value="{_e(line.text)}"></label>'
        '<button class="btn small" name="do" value="edit" type="submit">Save</button></form>'
        "</details>"
    )


def _add(ctx: Context, note: Note) -> str:
    return (
        f'<form method="post" action="/notes/add" class="mform">{_token(ctx)}'
        f'<input type="hidden" name="title" value="{_e(note.title)}">'
        f'<input type="hidden" name="kind" value="{_e(note.kind)}">'
        '<label><span>Add a line</span><input name="text" required '
        f'maxlength="{MAX_TEXT}" autocomplete="off"></label>'
        '<button class="btn small" type="submit">Add line</button></form>'
    )


def _new(ctx: Context) -> str:
    kinds = "".join(f'<option value="{k}">{KIND_NAMES[k]}</option>' for k in KINDS)
    return (
        '<section class="sheet note-new last" aria-labelledby="new-h"><div class="sheet-head">'
        '<h2 id="new-h">Write a note</h2></div><div class="sheet-body">'
        f'<form method="post" action="/notes/add" class="mform wide">{_token(ctx)}'
        f'<label><span>About</span><input name="title" required maxlength="{MAX_TITLE}" '
        'autocomplete="off" placeholder="A person, project, or plan"></label>'
        f'<label><span>Kind</span><select name="kind">{kinds}</select></label>'
        '<label class="grow"><span>What to remember</span><input name="text" required '
        f'maxlength="{MAX_TEXT}" autocomplete="off"></label>'
        '<button class="btn small" type="submit">Save note</button></form></div></section>'
    )
