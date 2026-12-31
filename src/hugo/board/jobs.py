"""The Jobs page: a column per stage, a card per application, and ended ones folded away.

A card moves by dragging it (board.js), or from its own menu, which needs no script. Both send
the same form, and the move is the owner's edit, as `hugo jobs set` makes, so it wins over
tracking. A company and a role may be an email's words, so everything is escaped.
"""

from dataclasses import replace

from hugo.board.page import Context, _due, _e, _icon, _plural, day, shell
from hugo.board.views import Hub, Job, Jobs
from hugo.jobsearch.store import BOARD_STAGES, LEAD, OPEN_STAGES, STAGES
from hugo.screens.tools import STAGE_TITLES


def jobs_page(data: Hub, ctx: Context, *, moved: int | None = None) -> str:
    """`moved` is the application the owner just moved, which Undo puts back."""
    jobs = data.jobs
    lead = _plural(len(jobs.open), "open application")
    if jobs.leads:
        lead += f" and {_plural(len(jobs.leads), 'lead')}"
    if not jobs.open and not jobs.past and not jobs.leads:
        main = (
            "<h1>Jobs</h1>"
            f'<p class="lead">{_e(lead)}. Hugo adds applications from recruiting mail, or run '
            "<code>hugo jobs add</code>.</p>"
        )
        return shell("Jobs - The Hub", "jobs", data, ctx, main)
    # Leads come from CareerOps alone, so without any the board keeps its room for the rest.
    columns = _column(LEAD, jobs.leads, jobs, ctx) if jobs.leads else ""
    columns += "".join(
        _column(stage, [j for j in jobs.open if j.stage == stage], jobs, ctx)
        for stage in STAGES
        if stage in OPEN_STAGES
    )
    main = (
        f'<h1>Jobs</h1><p class="lead" id="jobs-lead">{_e(lead)}</p>'
        f'<div class="jb{" leads" if jobs.leads else ""}" id="jobs">'
        f"{columns}{_ended(jobs, ctx)}</div>"
        f'<div class="jsaid" id="jobs-said" role="status">{_said(ctx, moved)}</div>'
    )
    return shell("Jobs - The Hub", "jobs", data, replace(ctx, flash=None), main)


def _column(stage: str, cards: list[Job], jobs: Jobs, ctx: Context) -> str:
    title = STAGE_TITLES[stage]
    listed = "".join(_card(j, jobs, ctx) for j in cards)
    return (
        f'<section class="jcol{"" if cards else " none"}" data-stage="{stage}" '
        f'aria-labelledby="col-{stage}"><h2 id="col-{stage}">{title}'
        f'<span class="n">{len(cards)}</span></h2>'
        f"{f'<ul class="jlist">{listed}</ul>' if cards else ''}</section>"
    )


def _ended(jobs: Jobs, ctx: Context) -> str:
    """The ended ones, folded, and the three ways to end one, which show while a card is
    dragged."""
    ends = "".join(
        f'<li data-stage="{s}">{STAGE_TITLES[s]}</li>' for s in STAGES if s not in OPEN_STAGES
    )
    cards = "".join(_card(j, jobs, ctx) for j in jobs.past)
    return (
        '<section class="jcol end" aria-label="Ended">'
        f'<ul class="jdrop" aria-hidden="true">{ends}</ul>'
        f'<details><summary class="jh">Ended<span class="n">{len(jobs.past)}</span>'
        f'{_icon("right")}</summary><ul class="jlist">{cards}</ul></details></section>'
    )


def _card(job: Job, jobs: Jobs, ctx: Context) -> str:
    buttons = "".join(
        f'<button class="btn small" type="submit" name="stage" value="{s}">'
        f"{STAGE_TITLES[s]}</button>"
        for s in BOARD_STAGES
        if s != job.stage
    )
    role = f'<p class="role">{_e(job.role)}</p>' if job.role else ""
    # An ended card's stage sits on a list item of its own, so a drop on the same one is no move.
    ended = f' data-stage="{job.stage}"' if job.stage not in (*OPEN_STAGES, LEAD) else ""
    return (
        f'<li class="jcard" id="job-{job.id}"{ended}><div class="jtop">'
        f"<h3>{_e(job.company)}</h3>{role}{_when(job, jobs, ctx)}"
        f'<details class="jmove" name="jmove"><summary aria-label="Move {_e(job.company)}" '
        f'title="Move">{_icon("dots")}</summary>'
        f'<form method="post" action="/jobs/{job.id}" data-card="job-{job.id}">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}"><p>Move to</p>{buttons}</form>'
        f"</details>{_why(job, ctx)}</div></li>"
    )


def _why(job: Job, ctx: Context) -> str:
    """Why a card is where CareerOps put it: the question it answered, and Undo."""
    if job.reported is None:
        return ""
    before = job.reported.before
    did = f"From {STAGE_TITLES[before]}" if before else f"Found {day(job.first_seen, ctx.zone)}"
    return (
        f'<div class="why"><p>{did} by <a href="/ask?id={job.reported.question}">Career Ops</a>'
        f'</p><form method="post" action="/jobs/{job.id}/undo" data-card="job-{job.id}">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        f'<input type="hidden" name="report" value="{job.reported.question}">'
        f'<button type="submit" aria-label="Undo {_e(job.company)}">Undo</button></form></div>'
    )


def _when(job: Job, jobs: Jobs, ctx: Context) -> str:
    """The one line about time that matters most on a card."""
    days, tone = job.days_to_next, ""
    if job.reported is not None and job.reported.before is None:
        return ""  # `_why` says when it was found
    if job.stage == LEAD:
        words = f"Found {day(job.first_seen, ctx.zone)}"
    elif job.stage not in OPEN_STAGES:
        words = f"{STAGE_TITLES[job.stage]}, {day(job.last_activity, ctx.zone)}"
    elif days is not None and days < 0:
        words, tone = f"{_plural(-days, 'day')} overdue", " bad"
    elif days is not None:
        what = "Interview" if job.stage == "interviewing" else "Next step"
        words, tone = f"{what} {_due(job)}", " key"
    elif job.days_quiet >= jobs.quiet_days:
        words, tone = f"Quiet for {job.days_quiet} days", " warn"
    else:
        words = f"Last news {day(job.last_activity, ctx.zone)}"
    return f'<p class="when{tone}">{_e(words)}</p>'


def _said(ctx: Context, moved: int | None) -> str:
    if ctx.flash is None:
        return ""
    tone, text = ctx.flash
    undo = (
        f'<form method="post" action="/jobs/{moved}/undo" data-card="job-{moved}">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        '<button class="btn small" type="submit">Undo</button></form>'
        if moved is not None
        else ""
    )
    return f'<div class="{_e(tone)}"><p>{_e(text)}</p>{undo}</div>'
