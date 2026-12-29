"""Home: the day in one line, the morning brief once it is written, then a bento grid of what
waits, money, mail, jobs, dates, and the system. Every figure is counted by code from
`views.Hub`, and every sentence is code's own words with code's own numbers: the headline
never repeats a sender, subject, or company, because those came from email. Stored values that
do show (a sender in a preview, a company in a date) are escaped in `page._e`.

Charts and bars are inline SVG with classes and attributes only, because the board's CSP
allows no inline style. They simply appear: nothing counts up or draws on load.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from hugo.board.desk import desk_state, last_done, needs_list, state_badge
from hugo.board.money import TOTAL, _short, _thin, headline_row
from hugo.board.page import (
    LABEL_NAMES,
    MARK,
    STAGE_NAMES,
    Context,
    _due,
    _e,
    _icon,
    _plural,
    _run_title,
    clock,
    shell,
    soon,
)
from hugo.board.views import RESCUED, Decision, Hub, Job
from hugo.brief.store import MorningBrief
from hugo.money.view import ALL, MoneyPage, cash_label, dollars, percent
from hugo.screens.catalog import MAX_QUESTION

BIG_MOVE = 0.02  # a day's portfolio change, as a share, that leads the headline
PREVIEWS = 4  # items "Waiting on you" shows in full
DESTINATIONS = 3  # move destinations listed by name before "Other moves"
DUE_ON_HOME = 5
BRIEF_MAIL = 6  # overnight emails the brief shows in full
MATCHES = 6  # new screen matches it names
RECENT_DAYS = 7  # an application counts as recently updated within this many days
SPARK_POINTS = 120
SPARK_W, SPARK_H = 480, 96
LABEL_KEYS = 4  # labels named under the email bar; the rest are counted together


@dataclass(frozen=True)
class Headline:
    """The top of Home: the date, the greeting with the one fact that matters most, and a
    quieter line with the rest."""

    day: str
    greeting: str
    fact: str
    rest: str


def _greeting(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning."
    if 12 <= hour < 18:
        return "Good afternoon."
    return "Good evening."


def _kinds(decisions: list[Decision]) -> Counter[str]:
    """Decisions by kind: rescue, move, label, stuck."""
    return Counter(
        ("rescue" if d.target == RESCUED else "move") if d.kind == "move" else d.kind
        for d in decisions
    )


def day_move(page: MoneyPage) -> float | None:
    """The portfolio's change at the newest close, as a share: the morning brief's, else All
    accounts' own."""
    if page.brief is not None and page.brief.day_return is not None:
        return page.brief.day_return
    scope = page.scopes.get(ALL)
    return scope.day_return if scope is not None else None


def headline(data: Hub, ctx: Context) -> Headline:
    """The fact that leads, by fixed rules in this order: emails that may need rescuing from
    spam, overdue job steps, an interview today, a big move in the portfolio, else a calm
    line. The quieter line says the rest, in counts."""
    local = ctx.now.astimezone(ctx.zone)
    kinds = _kinds(data.decisions)
    overdue = len(data.jobs.overdue)
    interview = any(j.stage == "interviewing" and j.days_to_next == 0 for j in data.jobs.open)
    move = day_move(data.money)
    big = move is not None and abs(move) >= BIG_MOVE
    rest: list[str] = []
    if kinds["rescue"]:
        n = kinds["rescue"]
        fact = f"{_plural(n, 'email')} may need rescuing from spam."
        lead = "rescue"
    elif overdue:
        fact = f"{_plural(overdue, 'job step')} {'is' if overdue == 1 else 'are'} overdue."
        lead = "overdue"
    elif interview:
        fact, lead = "You have an interview today.", "interview"
    elif big and move is not None:
        fact = f"Your portfolio {'rose' if move > 0 else 'fell'} {percent(abs(move))} at the close."
        lead = "money"
    elif data.decisions:
        n = len(data.decisions)
        fact = f"{_plural(n, 'decision')} {'is' if n == 1 else 'are'} waiting on you."
        lead = "calm"
    else:
        fact, lead = "Nothing needs you right now.", "calm"
    if kinds["move"]:
        other = "other " if lead == "rescue" else ""
        rest.append(f"{kinds['move']} {other}proposed move{'s' if kinds['move'] != 1 else ''}")
    if kinds["label"]:
        rest.append(f"{kinds['label']} to label")
    if kinds["stuck"]:
        rest.append(_plural(kinds["stuck"], "stuck job"))
    if lead != "overdue":
        rest.append(f"{overdue} overdue")
    if interview and lead != "interview":
        rest.append("an interview today")
    rest.append(_money_words(data.money, said=lead == "money"))
    text = ", ".join(part for part in rest if part)
    return Headline(
        day=local.strftime("%A, %B %-d"),
        greeting=_greeting(local.hour),
        fact=fact,
        rest=text[:1].upper() + text[1:],
    )


def _money_words(page: MoneyPage, *, said: bool) -> str:
    if page.empty or said:
        return ""
    if page.stale:
        return "prices not updated"
    if page.prices_day:
        return f"portfolio at the {datetime.fromisoformat(page.prices_day[:10]):%b %-d} close"
    return "portfolio waiting for prices"


# --- the page --------------------------------------------------------------------------------


def home_page(data: Hub, ctx: Context, brief: MorningBrief | None = None) -> str:
    head = headline(data, ctx)
    primary, secondary = ("/decisions", "Review decisions"), ("/ask", "Ask Hugo")
    if not data.decisions:
        primary, secondary = secondary, primary
    hello = (
        '<section class="hello" aria-labelledby="hello-h">'
        f'<p class="date">{_e(head.day)}</p>'
        f'<h1 id="hello-h"><span class="greet">{_e(head.greeting)}</span> {_e(head.fact)}</h1>'
        f'<p class="rest">{_e(head.rest)}</p>'
        '<div class="hello-actions">'
        f'<a class="btn primary big-btn" href="{primary[0]}">{primary[1]}</a>'
        f'<a class="btn big-btn" href="{secondary[0]}">{secondary[1]}</a></div></section>'
    )
    grid = (
        '<div class="bento">'
        f"{_waiting_card(data, ctx)}{_portfolio_card(data, ctx)}{_email_card(data, ctx)}"
        f"{_jobs_card(data, ctx)}{_due_card(data, ctx)}{_system_card(data, ctx)}</div>"
    )
    morning = brief_card(brief, ctx) if brief is not None else ""
    main = f'<div class="home">{hello}{morning}{grid}</div>{_dock(ctx)}'
    return shell("The Hub", "home", data, ctx, main)


# --- the morning brief -------------------------------------------------------------------------


def brief_card(brief: MorningBrief, ctx: Context) -> str:
    """Today's brief: Hugo's opening line, then the night's important mail beside the money.
    Senders, subjects, and headlines are other people's words, escaped in their own rows."""
    late = (
        ""
        if brief.sorted_ok
        else '<p class="warn-line">Last night\'s sort had not finished, so an email may be '
        "missing here.</p>"
    )
    return (
        '<section class="card c-brief" aria-labelledby="brief-h">'
        '<div class="card-h"><h2 id="brief-h">Morning brief</h2>'
        f'<span class="brief-at">{_e(clock(brief.created_at, ctx))}</span></div>'
        f'<p class="brief-say">{_e(brief.opening)}</p>{late}'
        f'<div class="brief-cols"><div>{_brief_mail(brief, ctx)}{_brief_steps(brief)}</div>'
        f"<div>{_brief_money(brief)}</div></div></section>"
    )


def _brief_mail(brief: MorningBrief, ctx: Context) -> str:
    rows = "".join(
        f'<li><a class="pv" href="/email?m={m.id}">'
        f'<span class="chip {"warn" if m.undecided else "key"}">'
        f"{'Unsure' if m.undecided else 'Important'}</span>"
        f'<span class="t">{_e(m.sender_name or m.sender or "(no sender)")}</span>'
        f'<span class="tm">{_e(clock(m.at, ctx))}</span>'
        f'<span class="s">{_e(m.subject or "(no subject)")}</span>'
        + (f'<span class="x">{_e(m.excerpt)}</span>' if m.excerpt else "")
        + "</a></li>"
        for m in brief.mail[:BRIEF_MAIL]
    )
    body = (
        f'<ul class="previews">{rows}</ul>'
        if rows
        else '<p class="calm">No important email came in overnight.</p>'
    )
    more = len(brief.mail) - BRIEF_MAIL
    left = [f"{more} more like these"] if more > 0 else []
    left.append(f"{_plural(brief.other_mail, 'other email')} sorted")
    return (
        f'<h3 class="sub-h">Overnight email</h3>{body}'
        f'<p class="brief-foot"><a class="more-link" href="/email">{_e(", ".join(left))}</a></p>'
    )


def _brief_steps(brief: MorningBrief) -> str:
    if not brief.steps:
        return ""
    rows = "".join(
        f'<li><a class="pv" href="/jobs"><span class="chip {"bad" if s.due < brief.day else ""}">'
        f"{'Overdue' if s.due < brief.day else 'Interview' if s.interview else 'Next step'}</span>"
        f'<span class="t">{_e(s.company)}</span>'
        f'<span class="tm">{datetime.fromisoformat(s.due):%b %-d}</span></a></li>'
        for s in brief.steps[:DUE_ON_HOME]
    )
    return f'<h3 class="sub-h">Job steps</h3><ul class="previews">{rows}</ul>'


def _brief_money(brief: MorningBrief) -> str:
    if brief.value is None or brief.close_day is None:
        return (
            '<h3 class="sub-h">Money</h3>'
            '<p class="calm">No portfolio value yet. It shows after the first close.</p>'
        )
    change = ""
    if brief.day_change is not None and brief.day_return is not None:
        tone = "good" if brief.day_change > 0 else "bad" if brief.day_change < 0 else ""
        change = (
            f'<p class="chg {tone}">{_secret(_e(dollars(brief.day_change, sign=True)), "$•••")}'
            f'<span class="pct">{_e(percent(brief.day_return, places=2, sign=True))}</span>'
            f'<span class="when">on {_e(_short(brief.close_day))}</span></p>'
        )
    stale = (
        '<p class="warn-line">Prices not updated: the last fetch failed.</p>'
        if brief.prices_stale
        else ""
    )
    news = "".join(headline_row(h) for h in brief.news)
    found = (
        f"New screen matches: {', '.join(brief.matches[:MATCHES])}"
        if brief.matches
        else "No new screen matches"
    )
    return (
        f'<h3 class="sub-h">{TOTAL}</h3>'
        f'<div class="big">{_secret(_count(dollars(brief.value)))}'
        f"</div>{change}{stale}"
        '<h3 class="sub-h">Headlines on your holdings</h3>'
        + (
            f'<ul class="newslist">{news}</ul>'
            if news
            else '<p class="calm">No headline matters today.</p>'
        )
        + f'<p class="brief-foot"><a class="more-link" href="/money">{_e(found)}</a></p>'
    )


GO = "\N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}"  # a desk name's "open" arrow


def _card(
    key: str,
    title: str,
    body: str,
    *,
    link: tuple[str, str] | None = None,
    desk: tuple[Hub, str, Context] | None = None,
) -> str:
    """One glass card: a title row with at most one quiet link, then the body. A desk's card
    (`desk`: the data, the desk, the page's context) shows Hugo at work there beside its title,
    and the last thing Hugo did there at its foot."""
    more = f'<a class="more-link" href="{link[0]}">{link[1]}</a>' if link else ""
    heading = title
    badge = foot = ""
    if desk is not None:
        data, name, ctx = desk
        badge = state_badge(desk_state(data, name))
        foot = last_done(data, name, ctx)
        if link:  # a desk's name opens it, so the header has room for Hugo
            heading = (
                f'<a class="desk-link" href="{link[0]}" title="{link[1]}">'
                f'{title}<span class="go" aria-hidden="true">{GO}</span></a>'
            )
            more = ""
    return (
        f'<section class="card c-{key}" aria-labelledby="{key}-h">'
        f'<div class="card-h"><h2 id="{key}-h">{heading}</h2>{badge}{more}</div>{body}{foot}'
        "</section>"
    )


def _count(text: str) -> str:
    """A card's big figure."""
    return f'<span class="num">{_e(text)}</span>'


def _bar(segments: list[tuple[str, int, str]], label: str) -> str:
    """A stacked bar of (class, count, name) segments, as SVG with percent geometry."""
    total = sum(n for _, n, _ in segments)
    if not total:
        return '<div class="sbar empty" aria-hidden="true"></div>'
    rects, x = [], 0.0
    for cls, n, name in segments:
        if not n:
            continue
        width = 100 * n / total
        rects.append(
            f'<rect class="{cls}" x="{x:.3f}%" width="{max(width - 0.6, 0.4):.3f}%" '
            f'height="100%" rx="3"><title>{_e(name)}: {n}</title></rect>'
        )
        x += width
    return f'<svg class="sbar" role="img" aria-label="{_e(label)}">{"".join(rects)}</svg>'


def _keys(segments: list[tuple[str, int, str]]) -> str:
    return (
        '<ul class="keys">'
        + "".join(
            f'<li><i class="{cls}"></i><span class="k">{_e(name)}</span>'
            f'<span class="n">{n}</span></li>'
            for cls, n, name in segments
            if n
        )
        + "</ul>"
    )


# --- Waiting on you ----------------------------------------------------------------------------


def _waiting_card(data: Hub, ctx: Context) -> str:
    total = len(data.waiting)
    kinds = _kinds(data.decisions)
    late = len(data.jobs.overdue)
    quiet = len(data.jobs.attention) - late
    if not total:
        body = (
            f'<div class="big">{_count("0")}</div>'
            '<p class="calm">Nothing is waiting on you. New decisions show up here.</p>'
        )
        return _card("wait", "Waiting on you", body)
    split = [_plural(len(data.decisions), "decision")]
    if data.jobs.attention:
        split.append(_plural(len(data.jobs.attention), "job follow-up"))
    places = Counter(d.target for d in data.decisions if d.kind == "move" and d.target != RESCUED)
    named = places.most_common(DESTINATIONS)
    others = sum(places.values()) - sum(n for _, n in named)
    segments = [("k-rescue", kinds["rescue"], "Rescues from spam")]
    segments += [
        (f"k-move{n}", count, f"Moves to {place}") for n, (place, count) in enumerate(named)
    ]
    segments += [
        ("k-move9", others, "Other moves"),
        ("k-label", kinds["label"], "Emails to label"),
        ("k-stuck", kinds["stuck"], "Stuck jobs"),
        ("k-late", late, "Overdue job steps"),
        ("k-quiet", quiet, "Quiet applications"),
    ]
    previews = needs_list(data, ctx, limit=PREVIEWS)
    unseen = ""
    if data.unseen:
        unseen = (
            '<form method="post" action="/outbox/seen" class="unseen">'
            f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
            f'<span class="note">{_plural(data.unseen, "notification")} unseen</span>'
            '<button type="submit" class="btn quiet small">Mark seen</button></form>'
        )
    review = (
        f'<a class="more-link" href="/decisions">Review all {len(data.decisions)}</a>'
        if data.decisions
        else ""
    )
    body = (
        f'<div class="big">{_count(str(total))}'
        f'<span class="unit">{"thing" if total == 1 else "things"}</span></div>'
        f'<p class="note">{_e(" and ".join(split))}</p>'
        f"{_bar(segments, f'{total} things waiting, by kind')}{_keys(segments)}"
        f'<h3 class="sub-h">First up</h3>{previews}'
        f'<div class="card-f">{unseen}{review}</div>'
    )
    return _card("wait", "Waiting on you", body)


# --- Portfolio ---------------------------------------------------------------------------------


def _secret(text: str, mask: str = "$•••••") -> str:
    """A dollar figure the hide-balances toggle covers; the mask is fixed text."""
    return (
        f'<span class="secret"><span class="real">{text}</span>'
        f'<span class="mask" aria-hidden="true">{mask}</span></span>'
    )


def spark(series: list[tuple[str, float, float]]) -> str:
    """The value line at every stored close, with a soft fill: a small chart, no axes."""
    points = _thin(series, SPARK_POINTS)
    if len(points) < 2:
        return '<p class="calm">The chart starts after two closes.</p>'
    values = [v for _, v, _ in points]
    low, high = min(values), max(values)
    span = (high - low) or max(high * 0.01, 1.0)
    top, bottom = 6, SPARK_H - 4

    def at(i: int, v: float) -> str:
        x = SPARK_W * i / (len(points) - 1)
        return f"{x:.1f},{top + (bottom - top) * (1 - (v - low) / span):.1f}"

    line = " ".join(at(i, v) for i, v in enumerate(values))
    end = at(len(values) - 1, values[-1]).split(",")
    first = datetime.fromisoformat(points[0][0][:10])
    last = datetime.fromisoformat(points[-1][0][:10])
    return (
        f'<svg class="spark" viewBox="0 0 {SPARK_W} {SPARK_H}" preserveAspectRatio="none" '
        f'role="img" aria-label="Value at each close from {first:%b %-d, %Y} to '
        f'{last:%b %-d, %Y}"><defs><linearGradient id="pf-fill" x1="0" x2="0" y1="0" y2="1">'
        '<stop class="sp-top" offset="0"/><stop class="sp-end" offset="1"/></linearGradient>'
        f'</defs><polygon class="sp-area" points="0,{SPARK_H} {line} '
        f'{SPARK_W},{SPARK_H}"/><polyline class="sp-line" points="{line}" '
        'vector-effect="non-scaling-stroke"/>'
        f'<line class="sp-dot" x1="{end[0]}" y1="{end[1]}" x2="{end[0]}" y2="{end[1]}" '
        'vector-effect="non-scaling-stroke"/></svg>'
    )


def _portfolio_card(data: Hub, ctx: Context) -> str:
    page = data.money
    desk = (data, "money", ctx)
    toggle = (
        '<button type="button" class="icon-btn" id="hide-balances" aria-pressed="false" '
        f'aria-label="Hide balances" hidden>{_icon("eye")}{_icon("eye-off")}</button>'
    )
    if page.empty:
        body = '<p class="calm">No accounts yet. Add one on the Money page to start.</p>'
        return _card("money", "Total money", body, link=("/money", "Open Money"), desk=desk)
    if page.value is None:
        body = '<p class="calm">The accounts are in. Values show after the first close.</p>'
        return _card("money", "Total money", body, link=("/money", "Open Money"), desk=desk)
    scope = page.scopes.get(ALL)
    big = _secret(_count(dollars(page.value)))
    change = ""
    brief = page.brief
    move = day_move(page)
    if move is not None:
        tone = "good" if move > 0 else "bad" if move < 0 else ""
        cash = (
            _secret(_e(dollars(brief.day_change, sign=True)), "$•••")
            if brief is not None and brief.day_change is not None and brief.day_return == move
            else ""
        )
        change = (
            f'<p class="chg {tone}">{cash}<span class="pct">'
            f"{_e(percent(move, places=2, sign=True))}</span>"
            '<span class="when">at the last close</span></p>'
        )
    stale = (
        '<p class="warn-line">Prices not updated: the last fetch failed.</p>' if page.stale else ""
    )
    when = ""
    if page.prices_day:
        day = datetime.fromisoformat(page.prices_day[:10])
        when = f"{day:%b %-d} close · all accounts"
    split = ""
    if scope is not None and scope.cash > 0:
        split = (
            f'<p class="split">Invested <b>'
            f"{_secret(_e(dollars(page.value - scope.cash)), '$•••')}</b> "
            f"· <span>{_e(cash_label(page.accounts))} "
            f"<b>{_secret(_e(dollars(scope.cash)), '$•••')}</b></span></p>"
        )
    body = (
        f'<div class="big money-big">{big}{toggle}</div>{split}{change}{stale}'
        f"{spark(scope.series if scope is not None else page.series)}"
        f'<p class="meta">{_e(when)}</p>'
    )
    return _card("money", "Total money", body, link=("/money", "Open Money"), desk=desk)


# --- Email ------------------------------------------------------------------------------------


def _email_card(data: Hub, ctx: Context) -> str:
    run = data.run
    desk = (data, "email", ctx)
    if run is None:
        body = '<p class="calm">I have not sorted any mail yet. The nightly run fills this in.</p>'
        return _card("mail", "Email", body, link=("/email", "Open Email"), desk=desk)
    labels = run.labels
    total = len(run.rows)
    ranked = sorted(
        ((label, n) for label, n in labels.items() if label != "important"),
        key=lambda item: (-item[1], list(LABEL_NAMES).index(item[0])),
    )
    named = ranked[: LABEL_KEYS - 1]
    others = sum(n for _, n in ranked[LABEL_KEYS - 1 :])
    segments = [("k-important", labels.get("important", 0), "Important")]
    segments += [
        (f"k-step{n}", count, LABEL_NAMES[label]) for n, (label, count) in enumerate(named)
    ]
    segments += [("k-step9", others, "Other labels"), ("k-unsure", run.sent_to_owner, "Unsure")]
    mode = "dry run" if run.dry_run else "live"
    state = {"running": " · still running", "failed": " · failed"}.get(run.status, "")
    # The foot's "What I did" line says when this run happened; say it here only when the foot
    # is about something else.
    last = next((e for e in data.done if e.desk == "email"), None)
    told = last is not None and last.at == (run.finished_at or run.started_at)
    note = (
        ""
        if told and not state
        else f'<p class="meta">{_e(_run_title(run, ctx))} at '
        f'<span class="mono-v">{_e(clock(run.started_at, ctx))}</span>{_e(state)}</p>'
    )
    body = (
        f'<div class="big">{_count(str(total))}'
        f'<span class="unit">{"email" if total == 1 else "emails"} sorted</span>'
        f'<span class="pill">{mode}</span></div>'
        '<dl class="facts">'
        f"<div><dt>Important</dt><dd>{labels.get('important', 0)}</dd></div>"
        f"<div><dt>Needs review</dt><dd>{run.sent_to_owner}</dd></div></dl>"
        f"{_bar(segments, f'{total} emails by label')}{_keys(segments)}"
        f"{note}"
    )
    return _card("mail", "Email", body, link=("/email", "Open Email"), desk=desk)


# --- Jobs -------------------------------------------------------------------------------------

STAGE_CLASSES = {
    "applied": "k-step2",
    "screening": "k-step1",
    "interviewing": "k-important",
    "offer": "k-good",
}


def _jobs_card(data: Hub, ctx: Context) -> str:
    jobs = data.jobs
    desk = (data, "jobs", ctx)
    if not jobs.open:
        ended = f" {_plural(jobs.ended, 'application')} ended." if jobs.ended else ""
        body = (
            f'<p class="calm">No active applications.{_e(ended)} Hugo adds them from recruiting '
            "mail.</p>"
        )
        return _card("jobs", "Jobs", body, link=("/jobs", "Open Jobs"), desk=desk)
    stages = Counter(j.stage for j in jobs.open)
    recent = sum(1 for j in jobs.open if j.days_quiet <= RECENT_DAYS)
    segments = [
        (STAGE_CLASSES[stage], stages[stage], STAGE_NAMES[stage].capitalize())
        for stage in STAGE_NAMES
    ]
    nxt = _next_step(jobs.upcoming[0]) if jobs.upcoming else '<p class="meta">No next step set</p>'
    body = (
        f'<div class="big">{_count(str(len(jobs.open)))}'
        f'<span class="unit">active</span></div>'
        '<dl class="facts">'
        f"<div><dt>Updated this week</dt><dd>{recent}</dd></div>"
        f"<div><dt>Ended</dt><dd>{jobs.ended}</dd></div></dl>"
        f"{_bar(segments, f'{len(jobs.open)} active applications by stage')}{_keys(segments)}"
        f"{nxt}"
    )
    return _card("jobs", "Jobs", body, link=("/jobs", "Open Jobs"), desk=desk)


def _next_step(job: Job) -> str:
    what = "Interview" if job.stage == "interviewing" else "Next step"
    return (
        f'<p class="next"><span class="k">{what}</span>'
        f'<span class="mono-v">{_e(_due(job))}</span>'
        f'<span class="t">{_e(job.company)}</span></p>'
    )


# --- Due soon ---------------------------------------------------------------------------------


def _in_days(days: int) -> tuple[str, str]:
    """When a due date falls, in words, and its tone."""
    if days < 0:
        return f"{_plural(-days, 'day')} late", "bad"
    if days == 0:
        return "today", "key"
    if days == 1:
        return "tomorrow", ""
    return f"in {days} days", ""


def _due_card(data: Hub, ctx: Context) -> str:
    """Everything with a due date, late first, as a short timeline. Jobs are the only area
    with dates so far."""
    jobs = data.jobs
    rows = []
    for job in (jobs.overdue + jobs.upcoming)[:DUE_ON_HOME]:
        if job.next_step_due is None or job.days_to_next is None:
            continue
        what = "Interview" if job.stage == "interviewing" else "Next step"
        when, tone = _in_days(job.days_to_next)
        on = datetime.fromisoformat(job.next_step_due)
        rows.append(
            f'<li class="{tone}"><span class="d mono-v">{on:%b %-d}</span><i></i>'
            f'<span class="t">{_e(job.company)}</span><span class="tag {tone}">{_e(when)}</span>'
            f'<span class="s">{what}{", " + _e(job.role) if job.role else ""}</span></li>'
        )
    body = (
        f'<ol class="timeline">{"".join(rows)}</ol>'
        if rows
        else '<p class="calm">Nothing has a due date. Interviews and follow-ups land here.</p>'
    )
    return _card("due", "Due soon", body)


# --- System -----------------------------------------------------------------------------------


def _system_card(data: Hub, ctx: Context) -> str:
    """Secondary: the last run, the next one, the model, and what to look at."""
    run = data.run
    if run is None:
        last = "no sort yet"
    else:
        state = {"running": "still running", "failed": "failed"}.get(run.status, "finished")
        last = f"{clock(run.started_at, ctx)} · {state} · {'dry run' if run.dry_run else 'live'}"
    nxt = soon(data.next_triage, ctx) if data.next_triage else "not scheduled"
    down = data.model is not None and not data.model.ok
    model = f"{ctx.model} · {'unavailable' if down else 'available'}"
    look = []
    if not data.worker_alive:
        look.append("worker stopped")
    stuck = sum(1 for d in data.decisions if d.kind == "stuck")
    if stuck:
        look.append(_plural(stuck, "stuck job"))
    if data.money.stale:
        look.append("prices not updated")
    if down:
        look.append("model unavailable")
    items = (
        ("Last sort", last, ""),
        ("Next sort", nxt, ""),
        ("Model", model, "bad" if down else ""),
        ("To look at", ", ".join(look) or "nothing", "warn" if look else ""),
    )
    body = (
        '<dl class="sys">'
        + "".join(f'<div class="{tone}"><dt>{k}</dt><dd>{_e(v)}</dd></div>' for k, v, tone in items)
        + "</dl>"
    )
    return _card("sys", "System", body)


# --- the floating Ask bar ----------------------------------------------------------------------


def _dock(ctx: Context) -> str:
    """A question for Hugo from Home: it posts to /ask, like Ask Hugo's own box."""
    return (
        '<form class="dock" method="post" action="/ask">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">{MARK}'
        '<input name="text" placeholder="Ask Hugo" aria-label="Ask Hugo" '
        f'maxlength="{MAX_QUESTION}" autocomplete="off" required>'
        '<kbd class="dock-k" aria-hidden="true">Ctrl K</kbd>'
        f'<button class="dock-send" type="submit" aria-label="Ask">{_icon("up")}</button></form>'
    )


__all__ = ["brief_card", "day_move", "headline", "home_page", "spark"]
