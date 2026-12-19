"""The Hub's HTML, built by code from `views.Hub`. Every stored value is escaped here, in `_e`,
because senders, subjects, and company names come from email and are untrusted.

The page loads only `/board.css` and `/board.js` from this server: no inline script or style,
no font, image, or anything else from another origin. Icons are inline SVG symbols.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from html import escape
from zoneinfo import ZoneInfo

from hugo.board import money
from hugo.board.views import (
    JOB_NAMES,
    RESCUED,
    Decision,
    Hub,
    Job,
    Jobs,
    MailRow,
    TriageRun,
    Waiting,
    sender_label,
    sender_parts,
)
from hugo.runtime.clock import parse_iso
from hugo.screens.catalog import MAX_QUESTION
from hugo.screens.render import answer_html, card_html, card_title, reply_text
from hugo.screens.store import Conversation, Question
from hugo.voice.files import DEFAULT_VOICE, Voice

LABEL_NAMES = {
    "important": "Important",
    "personal": "Personal",
    "receipts_bills": "Receipts and bills",
    "newsletter": "Newsletters",
    "notification": "Notifications",
    "social": "Social",
    "promo": "Promo",
    "cold_outreach": "Cold outreach",
    "spam": "Spam",
}
LABEL_WORDS = {  # as a tag in a table, in Hugo's own lower-case words
    "important": "important",
    "personal": "personal",
    "receipts_bills": "receipt or bill",
    "newsletter": "newsletter",
    "notification": "notification",
    "social": "social",
    "promo": "promo",
    "cold_outreach": "cold outreach",
    "spam": "spam",
}
STAGE_NAMES = {
    "applied": "applied",
    "screening": "screening",
    "interviewing": "interviewing",
    "offer": "offer",
}
FIXED_QUESTIONS = {
    "today": "What needs me today",
    "sort": "Show last night's sort",
    "overdue": "Anything overdue",
}
LATER_AREAS = (
    ("car", "Car", "Service and insurance"),
    ("house", "House", "Bills and repairs"),
    ("pulse", "Health", "Appointments"),
)
WAITING_ON_HOME = 4
DUE_ON_HOME = 5
ASK_REFRESH = 2  # seconds between looks while the worker answers a free question

ICONS = {
    "home": '<path d="M3 10.5 12 3l9 7.5V21a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>',
    "cards": '<rect x="3" y="7" width="14" height="14" rx="2"/>'
    '<path d="M7 3h12a2 2 0 0 1 2 2v12"/>',
    "chat": '<path d="M21 12a8 8 0 0 1-11.7 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
    "brief": '<rect x="3" y="7" width="18" height="13" rx="2"/>'
    '<path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M3 13h18"/>',
    "wallet": '<path d="M19 7V5a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 '
    '4h3v2a1 1 0 0 1-1 1H5a2 2 0 0 1-2-2V6"/>',
    "car": '<path d="M5 17h14M3 13l2-6h14l2 6v4H3z"/><circle cx="7.5" cy="17" r="1.5"/>'
    '<circle cx="16.5" cy="17" r="1.5"/>',
    "house": '<path d="M4 11 12 4l8 7M6 9.5V20h12V9.5"/>',
    "pulse": '<path d="M3 12h4l2-5 4 10 2-5h6"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    "left": '<path d="m15 6-6 6 6 6"/>',
    "right": '<path d="m9 6 6 6-6 6"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 '
    "1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 "
    "0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 "
    "0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 "
    "2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 "
    "1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 "
    '1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
    "up": '<path d="M12 19V5M6 11l6-6 6 6"/>',
    "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "phone": '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 '
    '3 6a2 2 0 0 1 2-2"/>',
    "out": '<path d="M15 4h4a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-4M10 16l4-4-4-4M14 12H4"/>',
    "lines": '<path d="M4 7h16M4 12h16M4 17h10"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/>'
    '<path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
    "x": '<path d="M6 6l12 12M18 6 6 18"/>',
}
# Hugo's small mark beside a reply: the lantern's outline and its two eyes.
MARK = (
    '<svg class="mk" viewBox="0 0 16 16" aria-hidden="true">'
    '<path d="M5 2.5h6l3 5.5-3 5.5H5L2 8z" fill="none" stroke="currentColor" stroke-width="1.3"/>'
    '<rect x="6" y="6.4" width="1.2" height="3.2" rx=".6" fill="currentColor"/>'
    '<rect x="8.8" y="6.4" width="1.2" height="3.2" rx=".6" fill="currentColor"/></svg>'
)


@dataclass(frozen=True)
class Context:
    """What every page needs besides the data: the owner's clock, the session's CSRF token,
    and the settings the page reports."""

    zone: ZoneInfo
    now: datetime
    csrf: str
    allow_moves: bool
    model: str
    flash: tuple[str, str] | None = None


def _e(value: object) -> str:
    return escape(str(value), quote=True)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _icon(name: str) -> str:
    return f'<svg class="i" aria-hidden="true"><use href="#{name}"/></svg>'


def _local(text: str, zone: ZoneInfo) -> datetime | None:
    try:
        return parse_iso(text).astimezone(zone)
    except ValueError:
        return None


def clock(text: str, ctx: Context) -> str:
    """A stored time as a logbook stamp: "02:31" today, else "Dec 14"."""
    if len(text) == 10:  # a bare date, such as a job's next step
        try:
            return datetime.fromisoformat(text).strftime("%b %-d")
        except ValueError:
            return text
    local = _local(text, ctx.zone)
    if local is None:
        return text
    if local.date() == ctx.now.astimezone(ctx.zone).date():
        return local.strftime("%H:%M")
    return local.strftime("%b %-d")


def soon(text: str, ctx: Context) -> str:
    """A time coming up: "02:30" within a day, else "Dec 18 02:30"."""
    local = _local(text, ctx.zone)
    if local is None:
        return text
    if (local - ctx.now.astimezone(ctx.zone)).total_seconds() < 86400:
        return local.strftime("%H:%M")
    return local.strftime("%b %-d %H:%M")


def day(text: str, zone: ZoneInfo) -> str:
    local = _local(text, zone)
    return local.strftime("%b %-d") if local is not None else text


def _duration(seconds: int) -> str:
    minutes, rest = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


# --- the frame --------------------------------------------------------------------------------


def _sprite() -> str:
    symbols = "".join(
        f'<symbol id="{name}" viewBox="0 0 24 24">{path}</symbol>' for name, path in ICONS.items()
    )
    return f'<svg class="sprite" aria-hidden="true">{symbols}</svg>'


def document(
    title: str, body: str, *, page: str, refresh: int | None = None, scripted: bool = False
) -> str:
    """A whole page. `refresh` reloads it every so many seconds; with `scripted`, only when
    scripts are off, because board.js looks for the change itself."""
    again = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh else ""
    if again and scripted:
        again = f"<noscript>{again}</noscript>"
    return (
        "<!doctype html>\n"
        '<html lang="en" data-theme="dark"><head><meta charset="utf-8">'
        f"{again}"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="same-origin">'
        '<meta name="color-scheme" content="dark light">'
        f"<title>{_e(title)}</title>"
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
        '<link rel="stylesheet" href="/board.css">'
        '<script src="/board.js"></script></head>'
        f'<body data-page="{_e(page)}">{_sprite()}{body}</body></html>'
    )


def _nav_link(href: str, icon: str, text: str, *, on: bool, count: str = "") -> str:
    current = ' aria-current="page"' if on else ""
    return (
        f'<a href="{href}" class="{"on" if on else ""}"{current}>'
        f'{_icon(icon)}<span class="label">{text}</span>{count}</a>'
    )


def _count(n: int, *, hot: bool = False) -> str:
    if not n:
        return ""
    return f'<span class="count{" hot" if hot else ""}">{n}</span>'


def shell(
    title: str,
    active: str,
    data: Hub,
    ctx: Context,
    main: str,
    *,
    refresh: int | None = None,
    status: str = "",
) -> str:
    nav = (
        '<nav aria-label="The Hub">'
        f'<a class="word" href="/">{MARK}The Hub</a>'
        '<div class="nav">'
        + _nav_link("/", "home", "Home", on=active == "home")
        + _nav_link(
            "/decisions",
            "cards",
            "Decisions",
            on=active == "decisions",
            count=_count(len(data.decisions), hot=True),
        )
        + _nav_link("/ask", "chat", "Ask Hugo", on=active == "ask")
        + '</div><div class="group">Areas</div><div class="nav">'
        + _nav_link("/email", "mail", "Email", on=active == "email", count=_count(data.needs_you))
        + _nav_link(
            "/jobs", "brief", "Jobs", on=active == "jobs", count=_count(len(data.jobs.attention))
        )
        + _nav_link("/money", "wallet", "Money", on=active == "money")
        + '</div><div class="group">Later</div><div class="nav later-areas">'
        + "".join(
            f'<span class="off" aria-disabled="true">{_icon(icon)}{name}</span>'
            for icon, name, _ in LATER_AREAS
        )
        + '</div><div class="nav settings">'
        + _nav_link("/settings", "gear", "Settings", on=active == "settings")
        + "</div>"
        f'<div class="foot">{_icon("lock")}Runs on this PC only</div>'
        "</nav>"
    )
    return document(
        title,
        f'<div class="app">{nav}<main id="main">{_top(data, ctx, status)}{_flash(ctx)}{main}'
        "</main></div>",
        page=active,
        refresh=refresh,
    )


def _top(data: Hub, ctx: Context, status: str = "") -> str:
    """The top bar: a page's own status (escaped by the caller), the worker, and sign out."""
    mode = "moves on approval" if ctx.allow_moves else "dry run"
    nxt = f" · next {_e(soon(data.next_triage, ctx))}" if data.next_triage else ""
    worker = "worker running" if data.worker_alive else "worker stopped"
    return (
        '<div class="top">'
        + (f'<div class="local"><span>{status}</span></div>' if status else "")
        + _model_off(data)
        + f'<div class="local" title="{worker}">'
        f'<span class="dot{" on" if data.worker_alive else ""}">'
        f"</span><span>{worker} · {mode}{nxt}</span></div>"
        '<form method="post" action="/logout">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        f'<button type="submit" class="btn quiet small">{_icon("out")}Sign out</button></form>'
        "</div>"
    )


def _model_off(data: Hub) -> str:
    """While the last model check failed: "model unavailable", with its code-built cause."""
    if data.model is None or data.model.ok:
        return ""
    cause = data.model.cause or "the model server failed its check"
    return (
        f'<div class="local model-off" title="{_e(cause)}">'
        '<span class="dot off"></span><span>model unavailable</span></div>'
    )


def _flash(ctx: Context) -> str:
    if ctx.flash is None:
        return ""
    tone, text = ctx.flash
    role = "alert" if tone == "bad" else "status"
    return f'<p class="flash {_e(tone)}" role="{role}">{_e(text)}</p>'


def login_page(*, error: str | None) -> str:
    problem = f'<p class="flash bad" role="alert">{_e(error)}</p>' if error else ""
    body = (
        '<main class="login"><div class="panel">'
        f'<div class="word">{MARK}The Hub</div>'
        "<h1>Sign in</h1>"
        '<p class="lead">Enter the board token. It is <code>HUGO_BOARD_TOKEN</code> in '
        "Hugo's <code>.env</code> file.</p>"
        f"{problem}"
        '<form method="post" action="/login">'
        '<label for="token">Board token</label>'
        '<input id="token" name="token" type="password" autocomplete="current-password" '
        "required autofocus>"
        '<button type="submit" class="btn primary">Sign in</button>'
        "</form></div>"
        f'<p class="foot">{_icon("lock")}Runs on this PC only</p></main>'
    )
    return document("Sign in - The Hub", body, page="login")


# --- Home -------------------------------------------------------------------------------------


def home_page(data: Hub, ctx: Context) -> str:
    """The morning brief: a header with the day's numbers, what waits and what is due on the
    left, last night's sort and money on the right. Every figure is counted by code."""
    main = (
        f"{_brief_head(data, ctx)}"
        '<div class="home">'
        f'<div class="col">{_waiting_panel(data, ctx)}{_due_panel(data, ctx)}</div>'
        f'<div class="col">{_last_night(data.run, ctx)}'
        f"{money.brief_card(data.money.brief, stale=data.money.stale)}</div>"
        "</div>"
    )
    return shell("The Hub", "home", data, ctx, main)


def _stat(label: str, figure: str, line: str, *, tone: str = "") -> str:
    """One number in the header strip; the caller escapes `figure` and `line`."""
    return (
        f'<div class="stat"><span class="k">{label}</span>'
        f'<span class="v{" " + tone if tone else ""}">{figure}</span>'
        f'<span class="s">{line}</span></div>'
    )


def _brief_head(data: Hub, ctx: Context) -> str:
    today = ctx.now.astimezone(ctx.zone).strftime("%A, %B %-d")
    decisions = data.decisions
    oldest = min((d.at for d in decisions), default=None)
    week = [j for j in data.jobs.upcoming if (j.days_to_next or 0) <= 6]
    overdue = data.jobs.overdue
    if week:
        first = week[0]
        what = "interview" if first.stage == "interviewing" else "next step"
        week_line = f"next {_due(first)}, {what}"
    else:
        week_line = "nothing this week"
    stats = (
        _stat(
            "Decisions",
            str(len(decisions)),
            f"oldest {_e(clock(oldest, ctx))}" if oldest else "none waiting",
        )
        + _stat("Due this week", str(len(week)), _e(week_line))
        + _stat(
            "Overdue",
            str(len(overdue)),
            _e(_plural(len(overdue), "job step")) if overdue else "nothing late",
            tone="bad" if overdue else "",
        )
        + money.portfolio_stat(data.money)
    )
    button = '<a class="btn primary" href="/decisions">Open decisions</a>' if decisions else ""
    return (
        '<section class="sheet head" aria-labelledby="day-h"><div class="head-row"><div>'
        f'<p class="eyebrow">Morning brief</p><h1 id="day-h">{_e(today)}</h1>'
        f'<p class="lead">{_e(summary(data))}</p></div>{button}</div>'
        f'<div class="numbers">{stats}</div></section>'
    )


def summary(data: Hub) -> str:
    n = len(data.decisions)
    parts = [_plural(n, "decision") + " waiting" if n else "Nothing to decide"]
    week = [j for j in data.jobs.upcoming if (j.days_to_next or 0) <= 6]
    interviews = [j for j in week if j.stage == "interviewing"]
    if interviews:
        parts.append(_plural(len(interviews), "interview") + " this week")
    elif week:
        parts.append(_plural(len(week), "job step") + " this week")
    if data.jobs.overdue:
        parts.append(_plural(len(data.jobs.overdue), "job step") + " overdue")
    return ", ".join(parts)


def _run_title(run: TriageRun, ctx: Context) -> str:
    local = _local(run.started_at, ctx.zone)
    if local is None:
        return "Last sort"
    hours = (ctx.now - local).total_seconds() / 3600
    overnight = local.hour < 6 or local.hour >= 20
    return "Last night" if overnight and hours < 24 else "Last sort"


def _run_stamp(run: TriageRun, ctx: Context) -> str:
    parts = [clock(run.started_at, ctx), "dry run" if run.dry_run else "live"]
    if run.status == "running":
        parts.append("still running")
    elif run.seconds is not None:
        parts.append(_duration(run.seconds))
    if run.status == "failed":
        parts.append("failed")
    return " · ".join(parts)


def _segments(run: TriageRun) -> list[tuple[str, str, int]]:
    """(label, colour class, count) for each label the run used, in a fixed order."""
    counts = run.labels
    return [
        (label, f"c-{label}", counts.get(label, 0))
        for label in LABEL_NAMES
        if counts.get(label) or label == "important"
    ]


def sort_figure(run: TriageRun, ctx: Context) -> str:
    """The run's total, its stacked bar, and the legend: Home and an Ask Hugo answer share it."""
    total = len(run.rows)
    moved = f"{run.moved} moved" if run.moved and not run.dry_run else "none moved"
    segments = _segments(run)
    sorted_total = sum(n for _, _, n in segments)
    rects, x = [], 0.0
    for label, colour, n in segments:
        if not n:
            continue
        width = 100 * n / sorted_total
        rects.append(
            f'<rect class="{colour}" x="{x:.3f}%" width="{max(width - 0.2, 0.1):.3f}%" '
            f'height="100%"><title>{_e(LABEL_NAMES[label])}: {n}</title></rect>'
        )
        x += width
    bar = (
        f'<svg class="bar" role="img" aria-label="{total} emails by label">{"".join(rects)}</svg>'
        if rects
        else '<div class="bar empty"></div>'
    )
    legend = "".join(
        f'<div class="{"key" if label == "important" else ""}">'
        f'<i class="{colour}"></i>{_e(LABEL_NAMES[label])}<span class="n">{n}</span></div>'
        for label, colour, n in segments
    )
    legend += f'<div>Unsure, sent to you<span class="n">{run.sent_to_owner}</span></div>'
    return (
        f'<div class="figure">{total}<small>{_e("email" if total == 1 else "emails")} sorted, '
        f"{_e(moved)}</small></div>"
        f'{bar}<div class="legend">{legend}</div>'
    )


def _sheet_head(heading_id: str, title: str, links: str = "") -> str:
    """A section's title row; `links` are the caller's own anchors."""
    return (
        f'<div class="sheet-head"><h2 id="{heading_id}">{title}</h2>'
        f'<div class="links">{links}</div></div>'
    )


def _last_night(run: TriageRun | None, ctx: Context) -> str:
    if run is None:
        body = (
            '<p class="empty">Hugo has not sorted any mail yet. The nightly run fills this in.</p>'
        )
        title = "Last night"
    else:
        title = _run_title(run, ctx)
        body = f'<p class="stamp">{_e(_run_stamp(run, ctx))}</p>{sort_figure(run, ctx)}'
    return (
        '<section class="sheet" aria-labelledby="run-h">'
        f"{_sheet_head('run-h', title, '<a href="/email">Email</a>')}"
        f'<div class="sheet-body">{body}</div></section>'
    )


def _waiting_row(item: Waiting, ctx: Context) -> str:
    return (
        "<tr>"
        f'<td class="what"><span class="t">{_e(item.title)}</span>'
        f'<span class="s">{_e(item.detail)}</span></td>'
        f'<td class="sub minor">{_e(item.area.capitalize())}</td>'
        f'<td class="stamp minor">{_e(clock(item.at, ctx))}</td>'
        f'<td class="go"><a class="btn small" href="{_e(item.href)}">Open</a></td>'
        "</tr>"
    )


def _waiting_panel(data: Hub, ctx: Context) -> str:
    shown = data.waiting[:WAITING_ON_HOME]
    if shown:
        rows = "".join(_waiting_row(item, ctx) for item in shown)
        body = (
            '<table><thead><tr><th>What</th><th class="minor">Area</th><th class="minor">Since</th>'
            "<th></th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )
    else:
        body = '<p class="empty pad">Nothing is waiting on you.</p>'
    more = len(data.waiting) - WAITING_ON_HOME
    foot = f'<span class="note">and {more} more</span>' if more > 0 else ""
    if data.unseen:
        foot += (
            '<form method="post" action="/outbox/seen" class="unseen">'
            f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
            f'<span class="note">{_plural(data.unseen, "notification")} unseen</span>'
            '<button type="submit" class="btn quiet small">Mark seen</button></form>'
        )
    links = '<a href="/decisions">Decisions</a>' if data.decisions else ""
    return (
        '<section class="sheet" aria-labelledby="wait-h">'
        f"{_sheet_head('wait-h', 'Waiting on you', links)}{body}"
        + (f'<div class="sheet-foot">{foot}</div>' if foot else "")
        + "</section>"
    )


def _in_days(days: int) -> tuple[str, str]:
    """When a due date falls, in words, and its tone."""
    if days < 0:
        return f"{_plural(-days, 'day')} late", "bad"
    if days == 0:
        return "today", "key"
    if days == 1:
        return "tomorrow", ""
    return f"in {days} days", ""


def _due_panel(data: Hub, ctx: Context) -> str:
    """Everything with a due date, late first. Jobs are the only area with dates so far."""
    jobs = data.jobs
    items = (jobs.overdue + jobs.upcoming)[:DUE_ON_HOME]
    rows = []
    for job in items:
        if job.next_step_due is None or job.days_to_next is None:
            continue
        what = "Interview" if job.stage == "interviewing" else "Next step"
        when, tone = _in_days(job.days_to_next)
        due_on = datetime.fromisoformat(job.next_step_due).strftime("%b %-d")
        rows.append(
            "<tr>"
            f'<td class="what"><span class="t">{_e(job.company)}</span>'
            f'<span class="s">{what}{", " + _e(job.role) if job.role else ""}</span></td>'
            '<td class="sub minor">Jobs</td>'
            f'<td class="stamp">{_e(due_on)}</td>'
            f'<td class="num"><span class="tag {tone}">{_e(when)}</span></td>'
            "</tr>"
        )
    if rows:
        body = (
            '<table><thead><tr><th>Item</th><th class="minor">Area</th><th>Due</th>'
            f'<th class="num">When</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
        )
    else:
        body = '<p class="empty pad">Nothing has a due date yet.</p>'
    return (
        '<section class="sheet" aria-labelledby="due-h">'
        f"{_sheet_head('due-h', 'Due soon', '<a href="/jobs">Jobs</a>')}{body}</section>"
    )


def _jobs_line(jobs: Jobs) -> str:
    if not jobs.open:
        return "open, none yet"
    upcoming = jobs.upcoming
    if upcoming:
        job = upcoming[0]
        what = "interview" if job.stage == "interviewing" else "next step"
        return f"open, {what} {_due(job)}"
    return "open, no next step set"


def _due(job: Job) -> str:
    days = job.days_to_next
    if days is None or job.next_step_due is None:
        return ""
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    when = datetime.fromisoformat(job.next_step_due)
    return when.strftime("%a") if days < 7 else when.strftime("%b %-d")


# --- Decisions --------------------------------------------------------------------------------


def decisions_page(data: Hub, ctx: Context, *, selected: str | None, mailbox: str) -> str:
    """The queue of everything waiting on the owner beside the one picked: the queue only
    links, and every answer still posts the card's own form."""
    cards = data.decisions
    if not cards:
        main = (
            "<h1>Decisions</h1>"
            '<p class="lead">Nothing to decide. When Hugo proposes a move or cannot decide an '
            "email, it shows up here.</p>"
        )
        return shell("Decisions - The Hub", "decisions", data, ctx, main)
    keys = [c.key for c in cards]
    index = keys.index(selected) if selected in keys else 0
    main = (
        f'<h1>Decisions</h1><p class="lead">{_e(_deck_summary(cards, ctx))}</p>'
        f'<div class="dgrid">{_queue(cards, index, ctx)}'
        f"{_card(cards[index], keys, index, ctx, mailbox)}</div>"
    )
    return shell("Decisions - The Hub", "decisions", data, ctx, main)


def _kind(card: Decision) -> str:
    if card.kind == "move":
        return "rescue" if card.target == RESCUED else "move"
    return card.kind


def _deck_summary(cards: list[Decision], ctx: Context) -> str:
    kinds = [_kind(c) for c in cards]
    parts = [
        _plural(kinds.count("move"), "move"),
        _plural(kinds.count("rescue"), "rescue from spam", "rescues from spam"),
        _plural(kinds.count("label"), "label"),
        _plural(kinds.count("stuck"), "stuck job"),
    ]
    counts = ", ".join(part for part in parts if not part.startswith("0 "))
    tail = "Nothing moves until you approve it" if ctx.allow_moves else "Live moves are off"
    return f"{len(cards)} waiting: {counts}. {tail}"


def _queue_title(card: Decision) -> str:
    kind = _kind(card)
    if kind == "move":
        return f"Move to {card.target}"
    if kind == "rescue":
        return "Rescue from spam"
    if kind == "label":
        return "Choose a label"
    return f"{JOB_NAMES.get(card.status, card.status)} kept failing"


def _queue(cards: list[Decision], index: int, ctx: Context) -> str:
    rows = []
    for n, card in enumerate(cards):
        on = n == index
        who = (
            "A job on this PC"
            if card.kind == "stuck"
            else (sender_parts(card.sender_name, card.sender)[0] or card.sender)
        )
        what = "" if card.kind == "stuck" else (card.subject or "(no subject)")
        rows.append(
            f'<a class="q{" on" if on else ""}" href="/decisions?d={card.key}"'
            f"{' aria-current="true"' if on else ''}>"
            f'<span class="t">{_e(_queue_title(card))}</span>'
            f'<span class="stamp">{_e(clock(card.at, ctx))}</span>'
            f'<span class="s">{_e(who)}</span>'
            + (f'<span class="x">{_e(what)}</span>' if what else "")
            + "</a>"
        )
    return (
        '<section class="sheet queue" aria-labelledby="queue-h">'
        '<div class="sheet-head"><h2 id="queue-h">Queue</h2>'
        '<span class="note">oldest first</span></div>'
        f'<nav class="qlist" aria-label="Decisions">{"".join(rows)}</nav></section>'
    )


def _pager(keys: list[str], index: int) -> str:
    prev_key = keys[index - 1] if index > 0 else None
    next_key = keys[index + 1] if index + 1 < len(keys) else None

    def arrow(key: str | None, icon: str, label: str) -> str:
        if key is None:
            return f'<span class="arrow off" aria-hidden="true">{_icon(icon)}</span>'
        return f'<a class="arrow" href="/decisions?d={key}" aria-label="{label}">{_icon(icon)}</a>'

    return (
        '<div class="pager">'
        f"{arrow(prev_key, 'left', 'Previous')}{arrow(next_key, 'right', 'Next')}</div>"
    )


def _who_decided(card: Decision, ctx: Context) -> str:
    if card.decided_by == "model":
        return f"decided by {ctx.model} on this PC"
    if card.decided_by == "code":
        return "decided by code on this PC"
    return ""


def _from(name: str, address: str) -> str:
    """ "Name <address>", the address in a quieter tone, or the address alone; all escaped."""
    name, address = sender_parts(name, address)
    if name and address:
        return f'{_e(name)} <span class="addr">{_e(f"<{address}>")}</span>'
    return _e(sender_label(name, address))


def _mail_excerpt(card: Decision) -> str:
    return _paper(card.folder, card.sender_name, card.sender, card.subject, card.excerpt)


def _paper(folder: str, name: str, address: str, subject: str, excerpt: str | None) -> str:
    """The email as a sheet of paper: its headers, then the start of its visible text when the
    ledger kept one. Rows from before it did show the headers alone."""
    text = f"<p>{_e(excerpt)}</p>" if excerpt else ""
    return (
        '<div class="mail">'
        f'<span class="where">{_e(folder)}</span>'
        '<div class="hdr">'
        f"<span>From</span><b>{_from(name, address)}</b>"
        f"<span>Subject</span><b>{_e(subject or '(no subject)')}</b>"
        f"</div>{text}</div>"
    )


def _facts(facts: list[tuple[str, str, str]]) -> str:
    """The decision's three facts, each a label, a value, and a line under it; all escaped."""
    return (
        '<div class="numbers three">'
        + "".join(
            f'<div class="stat"><span class="k">{_e(k)}</span><span class="v">{_e(v)}</span>'
            f'<span class="s">{_e(line)}</span></div>'
            for k, v, line in facts
        )
        + "</div>"
    )


def _choice(value: str, text: str, *, pick: bool, required: bool = False) -> str:
    why = '<span class="why">Hugo\'s pick</span>' if pick else ""
    return (
        f'<label class="choice"><input type="radio" name="choice" value="{_e(value)}"'
        f"{' checked' if pick else ''}{' required' if required else ''}>"
        f"{_e(text)}{why}</label>"
    )


def _card(card: Decision, keys: list[str], index: int, ctx: Context, mailbox: str) -> str:
    """The picked decision: what Hugo asks, three facts code knows, the email on paper, and the
    choices with their buttons in one form."""
    kind = _kind(card)
    area = "runtime" if card.kind == "stuck" else "email"
    meta = (
        f'<p class="eyebrow">Decision {index + 1} of {len(keys)} · '
        f"{_e(clock(card.at, ctx))} · {area}</p>"
    )
    later = (
        '<button type="submit" name="do" value="later" class="btn" formnovalidate>Later</button>'
    )
    who = _who_decided(card, ctx)
    if card.kind == "move":
        label = LABEL_NAMES.get(card.label or "", card.label or "")
        rescue = kind == "rescue"
        title = "Rescue this email from spam?" if rescue else f"Move this email to {card.target}?"
        lead = (
            f"{mailbox} put it in {card.folder}. Hugo read it as {label.lower()}"
            if rescue
            else f"Hugo labelled it {label.lower()}"
        )
        facts = [
            ("Hugo said", label, who or "Hugo's answer"),
            ("Moves to", card.target, f"{'out of' if rescue else 'from'} {card.folder}"),
            ("Touches", "1 email", "never deletes, replies or unsubscribes"),
        ]
        choices = _choice("move", "Rescue it" if rescue else f"Move it to {card.target}", pick=True)
        choices += _choice("leave", f"Leave it in {'spam' if rescue else card.folder}", pick=False)
        if card.label != "important":
            choices += _choice(
                "label:important", "It's important: teach Hugo, move nothing", pick=False
            )
        note = (
            "Nothing moves until you approve"
            if ctx.allow_moves
            else "Live moves are off, so Approve is refused"
        )
        approve = (
            '<button type="submit" name="do" value="approve" class="btn primary">Approve</button>'
            if ctx.allow_moves
            else '<button type="submit" name="do" value="approve" class="btn" disabled>'
            "Approve</button>"
        )
        buttons = (
            '<button type="submit" name="do" value="reject" class="btn quiet" formnovalidate>'
            f"Reject</button>{later}{approve}"
        )
    elif card.kind == "label":
        title = "How should Hugo label this email?"
        unsure = card.status == "needs_owner"
        lead = (
            "Hugo couldn't decide after its checks, so it left the email where it is"
            if unsure
            else "The model could not be reached, so Hugo left the email where it is"
        )
        facts = [
            (
                "Hugo said",
                "Unsure" if unsure else "No answer",
                (
                    _plural(card.attempts, "try", "tries") + ", then you"
                    if card.attempts
                    else "after its checks"
                )
                if unsure
                else "the model was down",
            ),
            ("Stays in", card.folder, "nothing moves"),
            ("Your label", "Teaches Hugo", "a correction it learns from"),
        ]
        choices = "".join(
            _choice(f"label:{label}", name, pick=False, required=n == 0)
            for n, (label, name) in enumerate(LABEL_NAMES.items())
        )
        note = "Nothing moves, Hugo learns your label"
        buttons = (
            f'{later}<button type="submit" name="do" value="approve" class="btn primary">'
            "Save label</button>"
        )
    else:
        name = JOB_NAMES.get(card.status, card.status)
        title = f"{name} kept failing"
        error = f", last error {card.error}" if card.error else ""
        lead = f"Hugo tried it {_plural(card.attempts, 'time')}{error}"
        facts = [
            ("Tried", _plural(card.attempts, "time"), "then it stopped"),
            ("Look on the PC", "hugo runtime status", "often the model server or the mail login"),
            ("Then", "Hugo carries on", "the next run picks it up"),
        ]
        choices = ""
        note = "Nothing to approve here"
        buttons = later
    body = "" if card.kind == "stuck" else f'<h3 class="sub-h">Email</h3>{_mail_excerpt(card)}'
    if choices:
        legend = "Your label" if card.kind == "label" else "Your answer"
        body += (
            f'<fieldset class="choices{" grid" if card.kind == "label" else ""}">'
            f'<legend class="sub-h">{legend}</legend>{choices}</fieldset>'
        )
    return (
        '<section class="sheet record" aria-labelledby="card-h">'
        f'<div class="record-head"><div>{meta}<h2 id="card-h">{_e(title)}</h2>'
        f'<p class="lead">{_e(lead)}</p></div>{_pager(keys, index)}</div>'
        f"{_facts(facts)}"
        f'<form method="post" action="/decisions/{card.key}" class="decide">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        + (f'<div class="sheet-body">{body}</div>' if body else "")
        + f'<div class="sheet-foot actions"><span class="note">{_e(note)}</span>'
        f'<div class="btns">{buttons}</div></div></form></section>'
    )


# --- Ask Hugo ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class AskView:
    """The conversation Ask Hugo shows, oldest question first, and the past ones to reopen.
    `full` asks for the whole thread (History) instead of Hugo and the last exchanges."""

    conversation: int | None = None
    thread: Sequence[Question] = ()
    history: Sequence[Conversation] = ()
    full: bool = False


def ask_page(data: Hub, ctx: Context, *, question: str | None, view: AskView) -> str:
    if view.full or question in FIXED_QUESTIONS:
        return _thread_page(data, ctx, question=question, view=view)
    return _hugo_page(data, ctx, view)


def _thread_page(data: Hub, ctx: Context, *, question: str | None, view: AskView) -> str:
    """History: the whole conversation as a thread, past ones to reopen, and New chat."""
    refresh = None
    if question in FIXED_QUESTIONS:
        convo = (
            '<div class="msgs">'
            f'<div class="ask">{_e(FIXED_QUESTIONS[question])}</div>'
            f'<div class="answer">{answer(question, data, ctx)}'
            f'<span class="stamp src">from state.db on this PC · '
            f"{_e(ctx.now.astimezone(ctx.zone).strftime('%H:%M'))}</span></div></div>"
        )
    elif view.thread:
        convo, refresh = _thread(view.thread, data, ctx)
    else:
        convo = _stage(data)
    chips = "".join(
        f'<a href="/ask?q={key}" class="{"on" if key == question else ""}">{_e(text)}</a>'
        for key, text in FIXED_QUESTIONS.items()
    )
    composer = (
        '<div class="composer">'
        f'<nav class="chips" aria-label="Questions you can ask">{chips}</nav>'
        f"{_input(view, ctx)}{CALL_BAR}</div>"
    )
    main = f'<div class="chat"><div class="convo">{_askbar(view, ctx)}{convo}{composer}</div></div>'
    return shell("Ask Hugo - The Hub", "ask", data, ctx, main, refresh=refresh)


def _input(view: AskView, ctx: Context, *, talk: bool = False) -> str:
    """The question box: text, a call (tap to start, hold to talk), on Hugo's page a microphone
    to hold while asking, and send."""
    here = (
        f'<input type="hidden" name="conversation" value="{view.conversation}">'
        if view.conversation
        else ""
    )
    mic = (
        '<button class="talk" type="button" id="talk" aria-label="Hold to talk" '
        f'title="Hold to talk, let go to ask">{_icon("mic")}</button>'
        if talk
        else ""
    )
    return (
        '<form class="input" method="post" action="/ask" '
        f'data-conversation="{view.conversation or ""}">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">{here}'
        '<input name="text" placeholder="Ask Hugo" aria-label="Ask Hugo" '
        f'maxlength="{MAX_QUESTION}" '
        'autocomplete="off" required>'
        '<button class="call" type="button" id="call" aria-label="Call Hugo" '
        f'title="Call Hugo: tap to start, or hold to talk">{_icon("phone")}</button>{mic}'
        f'<button class="send" type="submit" aria-label="Send">{_icon("up")}</button>'
        "</form>"
    )


def _hugo_page(data: Hub, ctx: Context, view: AskView) -> str:
    """Ask Hugo: Hugo large in the middle with a line on what it is doing, the last two
    exchanges above the question box, and an answer's cards on a card over Hugo. While the
    worker answers, the reply line says so; board.js looks for the checked reply and shows it
    only once it is stored (with scripts off, the page reloads instead)."""
    last = view.thread[-1] if view.thread else None
    working = last is not None and last.status == "pending" and last.event_status != "needs_owner"
    mood = ""
    if working and not data.worker_alive:
        words = "waiting for the worker, which is not running"
    elif working:
        data = replace(data, running=max(data.running, 1))
        words, mood = "thinking · writing the reply", ' data-mood="thinking"'
    else:
        words = hugo_words(data)
    pending = f' data-pending="{last.id}"' if working and last is not None else ""
    shown = view.thread[-2:]
    strip = "".join(_exchange(q, ctx, old=n < len(shown) - 1) for n, q in enumerate(shown))
    card = _result_card(last, ctx) if last is not None and not working else ""
    body = (
        '<div class="hv">'
        f"{_hugo_top(data, ctx, view)}{_flash(ctx)}"
        '<div class="hfig">'
        f'<canvas id="hugo" width="960" height="600" role="img" aria-label="Hugo, {_e(words)}" '
        f'data-running="{data.running}" data-waiting="{len(data.waiting)}"{mood}></canvas></div>'
        f'<p class="hstate" id="hugo-state">{_e(words)}</p>'
        f'<div class="rslot" id="rcard-slot">{card}</div>'
        '<div class="hbottom">'
        f'<section class="strip" id="strip" aria-label="The last exchanges" aria-live="polite"'
        f"{pending}>{strip}</section>"
        f'<div class="composer">{_input(view, ctx, talk=True)}{CALL_BAR}</div></div></div>'
    )
    return document(
        "Ask Hugo - The Hub",
        body,
        page="ask",
        refresh=ASK_REFRESH if working else None,
        scripted=True,
    )


def hugo_words(data: Hub) -> str:
    """The line under Hugo when nothing is being asked: what it is running, what needs you.
    It counts what the top bar's "waiting on you" counts, so the two never disagree."""
    if data.running:
        return f"working · {data.running} running"
    n = len(data.waiting)
    return f"idle · {_plural(n, 'thing')} need{'s' if n == 1 else ''} you" if n else "idle"


def _hugo_top(data: Hub, ctx: Context, view: AskView) -> str:
    """Hugo's own top bar: the name (home), the run mode, History, what waits, and Settings."""
    mode = "moves on approval" if ctx.allow_moves else "dry run"
    nxt = f" · next {_e(soon(data.next_triage, ctx))}" if data.next_triage else ""
    worker = "worker running" if data.worker_alive else "worker stopped"
    where = f"&amp;c={view.conversation}" if view.conversation else ""
    waiting = len(data.waiting)
    return (
        '<header class="htop">'
        f'<div class="l"><a class="hw" href="/">Hugo</a>'
        f"<span>{worker} · {mode}{nxt}</span>{_model_off(data)}</div>"
        f'<div class="l"><a class="hist-link" id="hist-link" href="/ask?all=1{where}" '
        'aria-label="History" title="This conversation in full, and past ones">'
        f"{_icon('lines')}</a>"
        f'<a class="waiting" href="/">{waiting} waiting on you</a>'
        '<a href="/settings">Settings</a></div></header>'
    )


def _exchange(asked: Question, ctx: Context, *, old: bool) -> str:
    """One question and Hugo's reply line, as the strip above the question box shows them.
    Only a stored reply shows: checked by code, or written by it. While the worker answers,
    the line says so, and nothing the model wrote is shown until its checks pass."""
    me = f'<div class="r me"><span>{_e(asked.text)}</span></div>'
    work = ""
    if asked.status == "pending":
        failed = asked.event_status == "needs_owner"
        said = (
            "I couldn't answer: the local model did not reply after my retries. "
            "Ask again once the worker is running."
            if failed
            else "Working…"
        )
        work = "" if failed else " work"
        when = ""
    else:
        said = reply_text(asked)
        when = f' <span class="tm">{_e(clock(asked.answered_at or asked.created_at, ctx))}</span>'
    more = (
        '<button class="show-card" type="button" aria-controls="rcard">Show the card</button>'
        if not old and card_html(asked) is not None
        else ""
    )
    return (
        f'<div class="ex{" old" if old else ""}" data-q="{asked.id}">{me}'
        f'<div class="r hu{work}">{MARK}<p class="tx"><span class="rl">{_e(said)}</span>'
        f"{when}{more}</p></div></div>"
    )


def _result_card(asked: Question, ctx: Context) -> str:
    """The newest answer's blocks on a card over Hugo; an answer without blocks has none."""
    blocks = card_html(asked)
    if blocks is None:
        return ""
    when = clock(asked.answered_at or asked.created_at, ctx)
    return (
        f'<section class="rcard" id="rcard" aria-labelledby="rcard-t" data-q="{asked.id}">'
        '<button class="x" type="button" id="rcard-x" aria-label="Close the card" '
        f'title="Close (Esc)">{_icon("x")}</button>'
        f'<h2 id="rcard-t">{_e(card_title(asked))}</h2>'
        f'<p class="stamp">figures from state.db on this PC · {_e(when)}</p>'
        f"{blocks}</section>"
    )


def _askbar(view: AskView, ctx: Context) -> str:
    """History at the left, a fresh conversation at the right. The history opens without a
    script: a `details` element lists past conversations by first question and day."""
    rows = "".join(
        f'<a class="row{" on" if c.id == view.conversation else ""}" href="/ask?c={c.id}">'
        f'<span class="t">{_e(c.first)}</span>'
        f'<span class="stamp">{_e(clock(c.started_at, ctx))} · '
        f"{_plural(c.questions, 'question')}</span></a>"
        for c in view.history
    )
    listed = rows or '<p class="empty">Nothing asked yet.</p>'
    fresh = (
        '<form method="post" action="/ask/new">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        f'<button type="submit" class="btn quiet small">{_icon("plus")}New chat</button></form>'
        if view.thread
        else ""
    )
    return (
        '<div class="askbar">'
        '<details class="hist"><summary aria-label="History" title="History">'
        f"{_icon('menu')}</summary>"
        f'<nav class="hist-list" aria-label="Past conversations"><span class="stamp">History'
        f"</span>{listed}</nav></details>{fresh}</div>"
    )


# A call's controls, shown by board.js in place of the input while a call is on. Its words
# are fixed; board.js only switches `data-state` and the level meter's class.
CALL_BAR = (
    '<div class="callbar" id="callbar" data-state="idle" hidden>'
    '<span class="cdot" aria-hidden="true"></span>'
    '<span class="cword" id="call-word" aria-live="polite">Listening</span>'
    '<span class="level" id="call-level" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i>'
    "</span>"
    '<span class="chint" id="call-hint">Ask a question, then pause</span>'
    '<button type="button" class="hangup" id="hangup">'
    f"{_icon('phone')}<span>Hang up</span></button>"
    "</div>"
)


def _thread(thread: Sequence[Question], data: Hub, ctx: Context) -> tuple[str, int | None]:
    """The conversation, oldest first. While the worker answers the newest question, Hugo is
    at work under it and the page looks again shortly."""
    *earlier, last = thread
    working = last.status == "pending" and last.event_status != "needs_owner"
    turns = "".join(_turn(q, ctx, first=n == 0) for n, q in enumerate(earlier))
    if not working:
        return f'<div class="msgs">{turns}{_turn(last, ctx, first=not earlier)}</div>', None
    ask = f'<div class="ask">{_e(last.text)}</div>'
    if not data.worker_alive:
        words = "waiting for the worker, which is not running"
    else:
        data = replace(data, running=max(data.running, 1))
        words = "working on your question"
    if not turns:
        return f"{ask}{_stage(data, words=words)}", ASK_REFRESH
    stage = _stage(data, words=words, small=True)
    return f'<div class="msgs">{turns}{ask}</div>{stage}', ASK_REFRESH


def _turn(asked: Question, ctx: Context, *, first: bool) -> str:
    """One question and its answer; `first` when it opens the conversation."""
    ask = f'<div class="ask">{_e(asked.text)}</div>'
    if asked.status == "pending":
        failed = asked.event_status == "needs_owner"
        body = (
            "<p>I couldn't answer: the local model did not reply after my retries. "
            "Ask again once the worker is running.</p>"
            if failed
            else "<p>Still working on this one.</p>"
        )
    else:
        body = answer_html(asked, first=first)
    when = clock(asked.answered_at or asked.created_at, ctx)
    if asked.answer is not None and asked.answer.chat:
        source = "a reply written by code"
    elif asked.status == "answered":
        source = "planned by the local model, figures from state.db on this PC"
    else:
        source = "nothing was fetched"
    return (
        f'{ask}<div class="answer wide">{body}'
        f'<span class="stamp src">{_e(source)} · {_e(when)}</span></div>'
    )


def stage_words(data: Hub) -> str:
    waiting = len(data.waiting)
    parts = ["working" if data.running else "idle"]
    if data.running:
        parts.append(f"{data.running} running")
    parts.append(f"{waiting} waiting on you")
    return " · ".join(parts)


def _stage(data: Hub, *, words: str | None = None, small: bool = False) -> str:
    words = words or stage_words(data)
    return (
        f'<div class="stage{" small" if small else ""}">'
        f'<canvas id="hugo" width="960" height="600" role="img" aria-label="Hugo, {_e(words)}" '
        f'data-running="{data.running}" data-waiting="{len(data.waiting)}"></canvas>'
        f'<span class="stamp" id="hugo-state">{_e(words)}</span></div>'
    )


def answer(question: str, data: Hub, ctx: Context) -> str:
    """An answer card for one fixed question, built by code from the database."""
    if question == "today":
        n = len(data.waiting)
        if not n:
            return "<p>Nothing needs you today.</p>"
        rows = "".join(_waiting_row(item, ctx) for item in data.waiting[:6])
        more = f'<p class="more stamp">and {n - 6} more</p>' if n > 6 else ""
        lead = f"{_plural(n, 'thing')} {'is' if n == 1 else 'are'} waiting on you"
        if data.decisions:
            lead += f", {_plural(len(data.decisions), 'decision')} among them"
        return f'<p>{_e(lead)}</p><div class="box list">{rows}{more}</div>'
    if question == "sort":
        run = data.run
        if run is None:
            return "<p>I haven't sorted any mail yet.</p>"
        mode = "a dry run, so nothing moved" if run.dry_run else "a live run"
        lead = (
            f"{_run_title(run, ctx)} at {clock(run.started_at, ctx)}, I sorted "
            f"{_plural(len(run.rows), 'email')} in {mode}, "
            f"and sent {_plural(run.sent_to_owner, 'email')} to you."
        )
        return f'<p>{_e(lead)}</p><div class="box">{sort_figure(run, ctx)}</div>'
    late = data.jobs.overdue
    quiet = [j for j in data.jobs.quiet if j not in late]
    stuck = [d for d in data.decisions if d.kind == "stuck"]
    if not (late or quiet or stuck):
        return "<p>Nothing is overdue.</p>"
    rows = "".join(
        '<a class="row" href="/jobs"><span class="stamp">'
        f"due {_e(clock(j.next_step_due or '', ctx))}"
        f' · jobs</span><span class="t">{_e(j.company)}: next step '
        f"{_plural(-(j.days_to_next or 0), 'day')} overdue</span>"
        f'<span class="s">{_e(j.role or STAGE_NAMES[j.stage])}</span></a>'
        for j in late
    )
    rows += "".join(
        f'<a class="row" href="/jobs"><span class="stamp">{_e(day(j.last_activity, ctx.zone))}'
        f' · jobs</span><span class="t">{_e(j.company)} has been quiet for {j.days_quiet} days'
        f'</span><span class="s">{_e(j.role or STAGE_NAMES[j.stage])}</span></a>'
        for j in quiet
    )
    rows += "".join(
        f'<a class="row" href="/decisions?d={d.key}"><span class="stamp">'
        f"{_e(clock(d.at, ctx))} · runtime</span>"
        f'<span class="t">{_e(JOB_NAMES.get(d.status, d.status))} kept failing</span>'
        f'<span class="s">Tried {_plural(d.attempts, "time")}</span></a>'
        for d in stuck
    )
    count = len(late) + len(quiet) + len(stuck)
    lead = f"{_plural(count, 'thing')} {'is' if count == 1 else 'are'} late or gone quiet"
    return f'<p>{_e(lead)}</p><div class="box list">{rows}</div>'


# --- Email ------------------------------------------------------------------------------------


def _goes(row: MailRow) -> str:
    """Where the email went, or would go on a dry run."""
    if row.moved_to:
        return row.moved_to
    if row.planned_folder:
        return row.planned_folder
    return f"stays in {row.folder}"


def _sender_name(row: MailRow) -> str:
    return sender_parts(row.sender_name, row.sender)[0] or row.sender


def email_page(data: Hub, ctx: Context, *, selected: int | None) -> str:
    """Last night's sort as a list beside one email: what needs the owner first, then each
    label Hugo used, folded, with where its emails went. The picked email shows what Hugo
    said, where it is, and the start of its text, with one action."""
    run = data.run
    if run is None:
        main = (
            "<h1>Email</h1>"
            '<p class="lead">Hugo has not sorted any mail yet. The nightly run fills this in.</p>'
        )
        return shell("Email - The Hub", "email", data, ctx, main)
    rows = run.rows
    needs = [r for r in rows if r.needs_owner]
    picked = next((r for r in rows if r.id == selected), None)
    if picked is None:
        picked = needs[0] if needs else (rows[0] if rows else None)
    at = clock(run.started_at, ctx)
    if run.dry_run:
        lead = (
            f"{_run_title(run, ctx)}'s dry run sorted {_plural(len(rows), 'email')} at {at}. "
            "Nothing was moved"
        )
    else:
        lead = (
            f"{_run_title(run, ctx)}'s live run sorted {_plural(len(rows), 'email')} at {at}, "
            f"{_plural(run.moved, 'email')} moved"
        )
    record = _email_record(picked, ctx) if picked is not None else ""
    main = (
        f'<h1>Email</h1><p class="lead">{_e(lead)}</p>'
        f'<div class="dgrid">{_email_list(rows, needs, picked, ctx)}{record}</div>'
    )
    return shell("Email - The Hub", "email", data, ctx, main)


def _mail_item(row: MailRow, picked: MailRow | None, ctx: Context, why: str = "") -> str:
    on = picked is not None and row.id == picked.id
    return (
        f'<a class="q{" on" if on else ""}" href="/email?m={row.id}"'
        f"{' aria-current="true"' if on else ''}>"
        f'<span class="t">{_e(_sender_name(row))}</span>'
        f'<span class="stamp">{_e(clock(row.updated_at, ctx))}</span>'
        f'<span class="s">{_e(row.subject or "(no subject)")}</span>'
        + (f'<span class="x">{_e(why)}</span>' if why else "")
        + "</a>"
    )


def _email_list(
    rows: list[MailRow], needs: list[MailRow], picked: MailRow | None, ctx: Context
) -> str:
    need_rows = "".join(
        _mail_item(
            r,
            picked,
            ctx,
            "Hugo was unsure" if r.status == "needs_owner" else "the model was down",
        )
        for r in needs
    )
    need_block = (
        f'<div class="qlist">{need_rows}</div>'
        if need_rows
        else '<p class="empty pad">Nothing needs you.</p>'
    )
    groups = []
    sorted_rows = [r for r in rows if not r.needs_owner]
    for label, name in LABEL_NAMES.items():
        members = [r for r in sorted_rows if r.label == label]
        if not members:
            continue
        places = {_goes(r) for r in members}
        place = places.pop() if len(places) == 1 else "several places"
        opened = picked is not None and any(r.id == picked.id for r in members)
        items = "".join(_mail_item(r, picked, ctx) for r in members)
        groups.append(
            f'<details class="grp"{" open" if opened else ""}><summary>'
            f'<span class="t">{_e(name)}</span><span class="w">{_e(place)}</span>'
            f'<span class="n">{len(members)}</span>{_icon("right")}</summary>'
            f'<div class="qlist">{items}</div></details>'
        )
    return (
        '<section class="sheet queue" aria-labelledby="needs-h">'
        '<div class="sheet-head"><h2 id="needs-h">Needs you</h2>'
        f'<span class="note">{len(needs)}</span></div>{need_block}'
        '<div class="sheet-head ruled"><h2>Sorted</h2>'
        f'<span class="note">{len(sorted_rows)}</span></div>'
        f'<div class="groups">{"".join(groups)}</div></section>'
    )


def _email_record(row: MailRow, ctx: Context) -> str:
    when = day(row.updated_at, ctx.zone)
    if row.needs_owner:
        state = "Needs you"
        unsure = row.status == "needs_owner"
        facts = [
            (
                "Hugo said",
                "Unsure" if unsure else "No answer",
                "after its checks" if unsure else "the model was down",
            ),
            ("Where it is", row.folder, "nothing moved"),
            ("Waiting in", "Decisions", "your label teaches Hugo"),
        ]
        foot = (
            '<span class="note">Hugo needs your label for this one</span>'
            f'<a class="btn primary" href="/decisions?d=m{row.id}">Choose a label</a>'
        )
    else:
        state = "Sorted"
        said = LABEL_NAMES.get(row.label or "", row.label or "")
        if row.moved_to:
            where, line = row.moved_to, f"moved from {row.folder}"
        elif row.planned_folder:
            where, line = row.folder, f"would go to {row.planned_folder}"
        else:
            where, line = row.folder, "it stays where it is"
        who = {"model": f"{ctx.model}", "code": "code"}.get(row.decided_by, row.decided_by)
        facts = [
            ("Hugo said", said, "its checks passed"),
            ("Where it is", where, line),
            ("Decided by", who, "on this PC"),
        ]
        choices = "".join(
            _choice(f"label:{label}", name, pick=False, required=n == 0)
            for n, (label, name) in enumerate(
                (k, v) for k, v in LABEL_NAMES.items() if k != row.label
            )
        )
        foot = (
            '<details class="fix"><summary class="btn">Not right</summary>'
            f'<form method="post" action="/email/{row.id}" class="decide">'
            f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
            '<fieldset class="choices grid"><legend class="sub-h">The right label</legend>'
            f"{choices}</fieldset>"
            '<div class="actions"><span class="note">Nothing moves, Hugo learns your label</span>'
            '<button type="submit" class="btn primary">Save label</button></div></form>'
            "</details>"
            '<span class="note">Wrong label? Teach Hugo, nothing moves</span>'
        )
    return (
        '<section class="sheet record" aria-labelledby="mail-h">'
        f'<div class="record-head"><div><p class="eyebrow">{state} · {_e(when)} · '
        f"{_e(clock(row.updated_at, ctx))}</p>"
        f'<h2 id="mail-h">{_e(row.subject or "(no subject)")}</h2>'
        f'<p class="lead">From {_e(_sender_name(row))}</p></div></div>'
        f"{_facts(facts)}"
        '<div class="sheet-body"><h3 class="sub-h">Email</h3>'
        f"{_paper(row.folder, row.sender_name, row.sender, row.subject, row.excerpt)}"
        '<p class="fine">The first lines Hugo kept. Images are never loaded</p></div>'
        f'<div class="sheet-foot mail-foot">{foot}</div></section>'
    )


# --- Jobs -------------------------------------------------------------------------------------


def _next_cell(job: Job, jobs: Jobs) -> str:
    days = job.days_to_next
    if days is not None and days < 0:
        return f'<span class="tag bad">{_plural(-days, "day")} overdue</span>'
    if days is not None and job.next_step_due:
        when = _due(job)
        what = "Interview" if job.stage == "interviewing" else "Next step"
        return f'<span class="sub-t">{what} {_e(when)}</span>'
    if job.days_quiet >= jobs.quiet_days:
        return f'<span class="sub-t">Quiet for {job.days_quiet} days</span>'
    return '<span class="sub-t muted">None set</span>'


def jobs_page(data: Hub, ctx: Context) -> str:
    jobs = data.jobs
    lead = _plural(len(jobs.open), "open application")
    if jobs.ended:
        lead += f", {jobs.ended} ended"
    if not jobs.open:
        main = (
            "<h1>Jobs</h1>"
            f'<p class="lead">{_e(lead)}. Hugo adds applications from recruiting mail, or run '
            "<code>hugo jobs add</code>.</p>"
        )
        return shell("Jobs - The Hub", "jobs", data, ctx, main)
    stage_class = {"interviewing": "key", "offer": "good"}
    body = "".join(
        "<tr>"
        f"<td>{_e(j.company)}</td>"
        f'<td class="sub">{_e(j.role) if j.role else "<span class=muted>No role given</span>"}</td>'
        f'<td><span class="tag {stage_class.get(j.stage, "")}">'
        f"{_e(STAGE_NAMES[j.stage])}</span></td>"
        f'<td class="sub">{_next_cell(j, jobs)}</td>'
        f'<td class="stamp">{_e(day(j.last_activity, ctx.zone))}</td>'
        "</tr>"
        for j in jobs.open
    )
    main = (
        "<h1>Jobs</h1>"
        f'<p class="lead">{_e(lead)}</p>'
        '<div class="table"><table><thead><tr><th>Company</th><th>Role</th><th>Stage</th>'
        f"<th>Next</th><th>Last news</th></tr></thead><tbody>{body}</tbody></table></div>"
    )
    return shell("Jobs - The Hub", "jobs", data, ctx, main)


# --- Money ------------------------------------------------------------------------------------


def money_page(data: Hub, ctx: Context, *, account: str | None = None) -> str:
    today = ctx.now.astimezone(ctx.zone).date().isoformat()
    main = money.main(data.money, csrf=ctx.csrf, today=today, account=account)
    return shell("Money - The Hub", "money", data, ctx, main, status=_prices_status(data, ctx))


def _prices_status(data: Hub, ctx: Context) -> str:
    """The Money page's top bar: the newest close the prices are from, and the daily job's
    next run, both from code."""
    parts = []
    if data.money.prices_day:
        when = date.fromisoformat(data.money.prices_day[:10])
        same_year = when.year == ctx.now.astimezone(ctx.zone).year
        parts.append(
            f"prices at the {when.strftime('%b %-d' if same_year else '%b %-d, %Y')} close"
        )
    if data.next_money:
        parts.append(f"next update {soon(data.next_money, ctx)}")
    return _e(" · ".join(parts))


# --- Settings ---------------------------------------------------------------------------------

THEMES = (
    ("dark", "Dark", '<span class="pv pv-dark"><i></i><b></b><b></b><em></em></span>'),
    ("light", "Light", '<span class="pv pv-light"><i></i><b></b><b></b><em></em></span>'),
    (
        "system",
        "Match system",
        '<span class="pv split"><span class="half pv-dark"><b></b></span>'
        '<span class="half pv-light"><b></b></span></span>',
    ),
)


def settings_page(
    data: Hub,
    ctx: Context,
    *,
    owner: str | None,
    mailbox: str,
    voices: Sequence[tuple[Voice, bool]] = (),
    voice: str = DEFAULT_VOICE,
) -> str:
    name = _e(owner) if owner else '<span class="muted">Not set: run hugo setup</span>'
    access = "moves you approve" if ctx.allow_moves else "read-only"
    options = "".join(
        f'<button type="button" class="opt{" on" if key == "dark" else ""}" data-theme="{key}" '
        f'aria-pressed="{"true" if key == "dark" else "false"}">{preview}{text}</button>'
        for key, text, preview in THEMES
    )
    main = (
        "<h1>Settings</h1>"
        '<p class="lead">Stored on this PC</p>'
        '<div class="set">'
        '<section class="panel" aria-labelledby="profile-h"><h2 id="profile-h">Profile</h2>'
        f'<div class="field">Name<b>{name}</b></div>'
        f'<div class="field">Mailbox<b>{_e(mailbox)}, {access}</b></div>'
        f'<div class="field">Time zone<b>{_e(ctx.zone.key)}</b></div></section>'
        '<section class="panel" aria-labelledby="look-h"><h2 id="look-h">Appearance</h2>'
        '<p class="s">How The Hub looks in this browser</p>'
        f'<div class="opts" role="group" aria-label="Appearance">{options}</div></section>'
        f"{_voice_panel(ctx, voices, voice)}"
        "</div>"
    )
    return shell("Settings - The Hub", "settings", data, ctx, main)


def _voice_panel(ctx: Context, voices: Sequence[tuple[Voice, bool]], chosen: str) -> str:
    """The voice Hugo speaks in on a call: each installed voice, its engine and licence, and a
    sample of the same two sentences, served by fixed name (`/settings/voice/sample?v=`)."""
    if not voices:
        return (
            '<section class="panel" aria-labelledby="voice-h"><h2 id="voice-h">Voice</h2>'
            '<p class="s">No voices are installed: see docs/voice.md.</p></section>'
        )
    rows = "".join(
        f'<li class="voice{" on" if v.key == chosen else ""}">'
        f'<label><input type="radio" name="voice" value="{_e(v.key)}"'
        f"{' checked' if v.key == chosen else ''}>"
        f'<span class="t">{_e(v.name)}</span>'
        f'<span class="s">{_e(v.engine.capitalize())} · {_e(v.licence)} · {v.size_mb} MB</span>'
        "</label>"
        + (
            f'<audio controls preload="none" src="/settings/voice/sample?v={_e(v.key)}" '
            f'aria-label="Sample of {_e(v.name)}"></audio>'
            if sampled
            else '<span class="stamp">no sample yet: run hugo voice samples</span>'
        )
        + "</li>"
        for v, sampled in voices
    )
    return (
        '<section class="panel" aria-labelledby="voice-h"><h2 id="voice-h">Voice</h2>'
        '<p class="s">How I sound on a call. Every sample says the same two sentences.</p>'
        '<form method="post" action="/settings/voice">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        f'<ul class="voices">{rows}</ul>'
        '<div class="actions"><button type="submit" class="btn primary">Use this voice</button>'
        "</div></form></section>"
    )
