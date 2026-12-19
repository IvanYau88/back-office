"""Hugo's workplace: the parts every desk page shares (docs/design/glass-redesign.md, "Hugo's
workplace"). A desk is an area where Hugo works (Email, Jobs, Money); its header shows Hugo
small, in the state code reads from the database, and under it come "What needs you" and
"What I did".

- `desk_state`: idle, working (with what, in code's words), or waiting on the owner, from the
  events the worker is running and what waits. Working wins: it is what Hugo is doing now.
- `needs`: a desk's "needs you" count (`Hub.needs`), the one number the rail's badge, the
  desk's header, and Home's card all show, so they never disagree.
- `needs_list` and `needs_section`: what waits at a desk, most pressing first.
- `did_list` and `did_section`: Hugo's own recent work there (`worklog.Done`), code's
  sentences with a stored name, when there is one, apart in its own column.

Every stored value is escaped (`page._e`); nothing here reads model text.
"""

from dataclasses import dataclass

from hugo.board.hugo_mark import hugo_mark
from hugo.board.page import Context, _e, _plural, clock
from hugo.board.views import RESCUED, Decision, Hub, Waiting, sender_parts
from hugo.board.worklog import Done

# A running event's kind: the desk Hugo works at, and what it is doing, in code's words.
WORK = {
    "triage_nightly": ("email", "Sorting"),
    "new_mail": ("email", "Sorting"),
    "action_approved": ("email", "Moving"),
    "application_followup": ("jobs", "Following up"),
    "money_daily": ("money", "Updating prices"),
    "money_brief": ("money", "Writing the brief"),
    "ask_question": ("ask", "Answering"),
}
DESK_AREAS = {"email": ("email",), "jobs": ("jobs",), "decisions": ("email", "jobs", "runtime")}


@dataclass(frozen=True)
class DeskState:
    """Hugo at one desk: its mood (`hugo_mark.MOODS`) and the short label beside it."""

    mood: str
    label: str


def needs(data: Hub, desk: str) -> int:
    return data.needs(desk)


def working(data: Hub, desk: str) -> str | None:
    """What Hugo is doing at a desk now, if the worker runs an event of that desk."""
    for kind in data.busy:
        place, words = WORK.get(kind, ("", ""))
        if place == desk:
            return words
    return None


def desk_state(data: Hub, desk: str) -> DeskState:
    doing = working(data, desk)
    if doing is not None:
        return DeskState("working", doing)
    n = needs(data, desk)
    if n:
        return DeskState("waiting", f"{n} need{'s' if n == 1 else ''} you")
    return DeskState("idle", "Idle")


def state_badge(state: DeskState) -> str:
    """Hugo small with its state, for a desk's or a card's header."""
    return (
        f'<span class="desk-hugo {state.mood}">{hugo_mark(state.mood)}'
        f'<span class="dh-l">{_e(state.label)}</span></span>'
    )


def desk_head(title: str, state: DeskState, *, heading_id: str) -> str:
    """A desk page's header: its name, and Hugo at work there."""
    return (
        f'<header class="desk-head"><h1 id="{_e(heading_id)}">{_e(title)}</h1>'
        f"{state_badge(state)}</header>"
    )


# --- What needs you ----------------------------------------------------------------------------

# Most pressing first: what may be lost, what only the owner can answer, what broke, what is
# late, then what can wait.
PRIORITY = ("rescue", "label", "stuck", "late", "move", "quiet")
CHIPS = {
    "rescue": ("Rescue", "warn"),
    "label": ("Label", "key"),
    "stuck": ("Stuck", "bad"),
    "late": ("Overdue", "bad"),
    "move": ("Move", ""),
    "quiet": ("Quiet", ""),
}


def _card_of(item: Waiting, cards: dict[str, Decision]) -> Decision | None:
    return cards.get(item.href.partition("d=")[2]) if "/decisions" in item.href else None


def waiting_kind(item: Waiting, cards: dict[str, Decision]) -> str:
    if item.area == "jobs":
        return "late" if "overdue" in item.action else "quiet"
    card = _card_of(item, cards)
    if card is None:
        return "move"
    return ("rescue" if card.target == RESCUED else "move") if card.kind == "move" else card.kind


def ranked(data: Hub, desk: str | None = None) -> list[Waiting]:
    """What waits at a desk (every desk with None), most pressing first; newest first within
    a kind, as `views.waiting` orders them."""
    cards = {d.key: d for d in data.decisions}
    areas = DESK_AREAS.get(desk or "decisions", ())
    items = [w for w in data.waiting if w.area in areas]
    return sorted(items, key=lambda w: PRIORITY.index(waiting_kind(w, cards)))


def _preview(item: Waiting, kind: str, card: Decision | None, ctx: Context) -> str:
    word, tone = CHIPS[kind]
    if card is not None and card.kind in ("move", "label"):
        who = sender_parts(card.sender_name, card.sender)[0] or card.sender
        what = card.subject or "(no subject)"
        if card.kind == "move":
            word = "Rescue" if kind == "rescue" else f"To {card.target.removeprefix('Hugo/')}"
    elif item.area == "jobs":
        who, what = item.company, item.action[:1].upper() + item.action[1:]
    else:
        who, what = item.title, item.detail
    return (
        f'<li><a class="pv" href="{_e(item.href)}">'
        f'<span class="chip {tone}">{_e(word)}</span>'
        f'<span class="t">{_e(who)}</span><span class="tm">{_e(clock(item.at, ctx))}</span>'
        f'<span class="s">{_e(what)}</span></a></li>'
    )


def needs_list(data: Hub, ctx: Context, *, desk: str | None = None, limit: int = 4) -> str:
    """The first `limit` things waiting at a desk, each a link to where it is answered."""
    cards = {d.key: d for d in data.decisions}
    rows = "".join(
        _preview(w, waiting_kind(w, cards), _card_of(w, cards), ctx)
        for w in ranked(data, desk)[:limit]
    )
    return f'<ul class="previews">{rows}</ul>' if rows else ""


def needs_section(data: Hub, ctx: Context, *, desk: str, limit: int = 6) -> str:
    """A desk's "What needs you": calm and short when nothing does."""
    total = len(ranked(data, desk))
    if not total:
        body = '<p class="calm">Nothing needs you here.</p>'
    else:
        more = (
            f'<p class="meta">{_e(_plural(total - limit, "more thing"))} after these</p>'
            if total > limit
            else ""
        )
        body = needs_list(data, ctx, desk=desk, limit=limit) + more
    count = f'<span class="n">{total}</span>' if total else ""
    return (
        f'<section class="desk-part needs" aria-labelledby="{desk}-needs-h">'
        f'<h2 id="{desk}-needs-h">What needs you{count}</h2>{body}</section>'
    )


# --- What I did --------------------------------------------------------------------------------


def did_row(entry: Done, ctx: Context) -> str:
    about = f'<span class="about">{_e(entry.about)}</span>' if entry.about else ""
    return (
        f'<li><span class="tm">{_e(clock(entry.at, ctx))}</span>'
        f'<a class="did-t" href="{_e(entry.href)}">{_e(entry.text)}</a>{about}</li>'
    )


def did_list(entries: list[Done], ctx: Context, *, limit: int = 5) -> str:
    rows = "".join(did_row(entry, ctx) for entry in entries[:limit])
    return f'<ol class="did">{rows}</ol>' if rows else ""


def did_section(data: Hub, ctx: Context, *, desk: str, limit: int = 5) -> str:
    """A desk's "What I did": Hugo's own recent work there, newest first."""
    mine = [entry for entry in data.done if entry.desk == desk]
    body = did_list(mine, ctx, limit=limit) or (
        '<p class="calm">Nothing yet. My work here shows up as I do it.</p>'
    )
    return (
        f'<section class="desk-part did-part" aria-labelledby="{desk}-did-h">'
        f'<h2 id="{desk}-did-h">What I did</h2>{body}</section>'
    )


def last_done(data: Hub, desk: str, ctx: Context) -> str:
    """The last thing Hugo did at a desk, as one line for Home's card."""
    entry = next((e for e in data.done if e.desk == desk), None)
    if entry is None:
        return ""
    return f'<ol class="did last">{did_row(entry, ctx)}</ol>'


__all__ = [
    "DeskState",
    "desk_head",
    "desk_state",
    "did_list",
    "did_section",
    "last_done",
    "needs",
    "needs_list",
    "needs_section",
    "ranked",
    "state_badge",
    "working",
]
