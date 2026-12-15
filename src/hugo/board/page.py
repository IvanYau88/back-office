"""The board's HTML, built by code from `views.Board`. Every stored value is escaped here, in
`_e`, because senders and subjects come from email headers and are untrusted. The page uses
no script, no external asset, and no font or image from anywhere but this server."""

from datetime import datetime
from email.utils import parseaddr
from html import escape
from zoneinfo import ZoneInfo

from hugo.board.views import Board, Email, RunLine, Waiting

LABEL_NAMES = {
    "important": "Important",
    "promo": "Promo",
    "newsletter": "Newsletters",
    "social": "Social",
    "notification": "Notifications",
    "receipts_bills": "Receipts and bills",
    "spam": "Spam",
}
JOB_NAMES = {
    "triage_nightly": "Nightly triage",
    "new_mail": "New-mail check",
    "action_approved": "Approved move",
    "discord_reaction": "Discord reaction",
}


COUNT_NAMES = {
    "emails": ("email", "emails"),
    "actions_proposed": ("move proposed", "moves proposed"),
    "skipped": ("skipped", "skipped"),
    "moved": ("moved", "moved"),
    "stale": ("stale", "stale"),
    "acked": ("acknowledged", "acknowledged"),
    "snoozed": ("snoozed", "snoozed"),
}


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _sender(text: str) -> str:
    """The sender's name in bold and the address beside it, both escaped."""
    name, address = parseaddr(text)
    if name and address and name != address:
        return (
            f'<p class="from"><span class="who">{_e(name)}</span> '
            f'<span class="addr">{_e(address)}</span></p>'
        )
    return f'<p class="from"><span class="who">{_e(text)}</span></p>'


def when(text: str, zone: ZoneInfo, *, now: datetime) -> str:
    """A stored time as the owner reads it: "4:32 PM" today, else "Dec 14, 4:32 PM"."""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        return text
    local = moment.astimezone(zone)
    clock = local.strftime("%I:%M %p").lstrip("0")
    if local.date() == now.astimezone(zone).date():
        return clock
    day = local.strftime("%b %d").replace(" 0", " ")
    if local.year != now.astimezone(zone).year:
        day += local.strftime(", %Y")
    return f"{day}, {clock}"


def page(title: str, body: str, *, signed_in: bool, csrf: str = "") -> str:
    signout = (
        f'<form method="post" action="/logout" class="signout">'
        f'<input type="hidden" name="csrf" value="{_e(csrf)}">'
        f'<button type="submit" class="link">Sign out</button></form>'
        if signed_in
        else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="same-origin">'
        '<meta name="color-scheme" content="light">'
        f"<title>{_e(title)}</title>"
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
        '<link rel="stylesheet" href="/board.css"></head><body>'
        '<header class="top"><div class="wrap top-row">'
        '<div class="brand"><span class="mark" aria-hidden="true">H</span>'
        '<span class="name">Hugo</span></div>'
        f"{signout}</div></header>"
        f'<main class="wrap">{body}</main>'
        '<footer class="wrap foot">Served from this PC only. Nothing on this page leaves it.'
        "</footer></body></html>"
    )


def login_page(*, error: str | None) -> str:
    problem = f'<p class="flash bad" role="alert">{_e(error)}</p>' if error else ""
    body = (
        '<section class="login card">'
        "<h1>Sign in</h1>"
        '<p class="muted">Enter the board token. It is <code>HUGO_BOARD_TOKEN</code> in '
        "Hugo's <code>.env</code> file.</p>"
        f"{problem}"
        '<form method="post" action="/login">'
        '<label for="token">Board token</label>'
        '<input id="token" name="token" type="password" autocomplete="current-password" '
        "required autofocus>"
        '<button type="submit" class="primary wide">Sign in</button>'
        "</form></section>"
    )
    return page("Sign in - Hugo", body, signed_in=False)


def board_page(
    data: Board,
    *,
    zone: ZoneInfo,
    now: datetime,
    csrf: str,
    allow_moves: bool,
    flash: tuple[str, str] | None,
) -> str:
    today = now.astimezone(zone).strftime("%A, %B %d").replace(" 0", " ")
    note = ""
    if flash is not None:
        tone, text = flash
        role = "alert" if tone == "bad" else "status"
        note = f'<p class="flash {_e(tone)}" role="{role}">{_e(text)}</p>'
    body = (
        f'<div class="intro"><h1>{_e(today)}</h1>'
        f'<p class="muted">{_summary(data)}</p></div>'
        f"{note}"
        f"{_needs_you(data, zone, now, csrf)}"
        f"{_waiting(data, zone, now, csrf, allow_moves)}"
        f"{_recent(data, zone, now)}"
    )
    return page("Hugo", body, signed_in=True, csrf=csrf)


def _summary(data: Board) -> str:
    needs = len(data.emails) + len(data.jobs)
    parts = [
        "Nothing needs you" if not needs else f"{needs} thing{'s' if needs != 1 else ''} need you",
        f"{len(data.waiting)} move{'s' if len(data.waiting) != 1 else ''} waiting for approval",
    ]
    return _e(", ".join(parts) + ".")


def _section(ident: str, title: str, count: int | None, inner: str) -> str:
    badge = f'<span class="count">{count}</span>' if count is not None else ""
    return (
        f'<section class="block" aria-labelledby="{ident}">'
        f'<h2 id="{ident}">{_e(title)}{badge}</h2>{inner}</section>'
    )


def _empty(text: str) -> str:
    return f'<p class="empty">{_e(text)}</p>'


def _email_card(item: Email, zone: ZoneInfo, now: datetime) -> str:
    label = f" · {_e(LABEL_NAMES.get(item.label, item.label))}" if item.label else ""
    date = f" · {_e(when(item.when, zone, now=now))}" if item.when else ""
    return (
        '<li class="card">'
        f"{_sender(item.sender)}"
        f'<p class="subject">{_e(item.subject)}</p>'
        f'<p class="meta">{_e(item.folder)}{date}{label}</p>'
        f'<p class="why">{_e(item.why)}</p></li>'
    )


def _needs_you(data: Board, zone: ZoneInfo, now: datetime, csrf: str) -> str:
    cards = [_email_card(item, zone, now) for item in data.emails]
    for job in data.jobs:
        error = f", last error {job.error}" if job.error else ""
        cards.append(
            '<li class="card">'
            f'<p class="from"><span class="who">{_e(JOB_NAMES.get(job.kind, job.kind))} kept '
            "failing</span></p>"
            f'<p class="meta">Tried {job.attempts} times{_e(error)} · since '
            f"{_e(when(job.since, zone, now=now))}</p>"
            '<p class="why">Run <code>hugo runtime status</code> on the PC to see it.</p></li>'
        )
    inner = f'<ul class="cards">{"".join(cards)}</ul>' if cards else _empty("Nothing needs you.")
    if data.unseen:
        inner += (
            '<form method="post" action="/outbox/seen" class="unseen">'
            f'<input type="hidden" name="csrf" value="{_e(csrf)}">'
            f"<span>{data.unseen} notification{'s' if data.unseen != 1 else ''} not yet "
            "acknowledged.</span>"
            '<button type="submit" class="quiet">Mark seen</button></form>'
        )
    return _section("needs", "Needs you", len(data.emails) + len(data.jobs), inner)


def _waiting(data: Board, zone: ZoneInfo, now: datetime, csrf: str, allow_moves: bool) -> str:
    notice = (
        ""
        if allow_moves
        else '<p class="notice">Live moves are off (<code>allow_moves = false</code>), so '
        "moves cannot be approved yet. Rejecting still works.</p>"
    )
    if not data.waiting:
        return _section("waiting", "Waiting for approval", 0, _empty("No moves waiting."))
    cards = "".join(_waiting_card(item, zone, now, csrf, allow_moves) for item in data.waiting)
    return _section(
        "waiting",
        "Waiting for approval",
        len(data.waiting),
        f'{notice}<ul class="cards">{cards}</ul>',
    )


def _waiting_card(
    item: Waiting, zone: ZoneInfo, now: datetime, csrf: str, allow_moves: bool
) -> str:
    approve = (
        f'<button type="submit" class="primary" formaction="/actions/{item.action_id}/approve">'
        "Approve</button>"
        if allow_moves
        else '<button type="button" class="primary" disabled title="Live moves are off">'
        "Approve</button>"
    )
    return (
        '<li class="card">'
        f"{_sender(item.sender or '(no sender)')}"
        f'<p class="subject">{_e(item.subject or "(no subject)")}</p>'
        '<p class="does"><span class="verb">Move</span> from '
        f'<span class="place">{_e(item.folder)}</span> to '
        f'<span class="place">{_e(item.target)}</span></p>'
        '<p class="meta">Only this one email moves. Nothing is deleted, answered, or '
        f"unsubscribed. Hugo labelled it {_e(LABEL_NAMES.get(item.label, item.label))}; "
        f"proposed {_e(when(item.proposed, zone, now=now))}, expires "
        f"{_e(when(item.expires, zone, now=now))}.</p>"
        f'<form method="post" class="decide" action="/actions/{item.action_id}/reject">'
        f'<input type="hidden" name="csrf" value="{_e(csrf)}">'
        f"{approve}"
        '<button type="submit" class="secondary">Reject</button>'
        "</form></li>"
    )


def _recent(data: Board, zone: ZoneInfo, now: datetime) -> str:
    sorted_total = sum(data.labels.values())
    chips = "".join(
        f'<li><span class="chip-name">{_e(LABEL_NAMES.get(label, label))}</span>'
        f'<span class="chip-n">{n}</span></li>'
        for label, n in data.labels.items()
    )
    stats = (
        '<dl class="stats">'
        f"<div><dt>Sorted</dt><dd>{sorted_total}</dd></div>"
        f"<div><dt>Moved</dt><dd>{data.moved}</dd></div>"
        f"<div><dt>Nudges</dt><dd>{data.nudges}</dd></div>"
        "</dl>"
    )
    labels = f'<ul class="chips" aria-label="Emails by label">{chips}</ul>' if chips else ""
    runs = (
        '<ul class="runs">' + "".join(_run_line(r, zone, now) for r in data.runs) + "</ul>"
        if data.runs
        else _empty("Hugo has not run today.")
    )
    unsure = (
        '<ul class="cards">'
        + "".join(_email_card(item, zone, now) for item in data.unsure)
        + "</ul>"
        if data.unsure
        else _empty("Nothing Hugo was unsure about today.")
    )
    inner = (
        '<p class="lede">So far today.</p>'
        f"{stats}{labels}"
        "<h3>Runs</h3>"
        f"{runs}"
        f'<h3>Unsure about<span class="count small">{len(data.unsure)}</span></h3>'
        f"{unsure}"
    )
    return _section("recent", "Recent", None, inner)


def _run_line(item: RunLine, zone: ZoneInfo, now: datetime) -> str:
    order = list(COUNT_NAMES)
    shown = sorted(
        ((k, v) for k, v in item.counts.items() if v and k in COUNT_NAMES),
        key=lambda kv: order.index(kv[0]),
    )
    counts = " · ".join(f"{v} {COUNT_NAMES[k][0 if v == 1 else 1]}" for k, v in shown)
    state = "" if item.status == "done" else f' <span class="tag">{_e(item.status)}</span>'
    return (
        f"<li><time>{_e(when(item.at, zone, now=now))}</time>"
        f'<span class="run-what">{_e(item.what)}{state}</span>'
        f'<span class="run-counts">{_e(counts)}</span></li>'
    )
