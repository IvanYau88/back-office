"""Do it for me: the owner gives Hugo a task, watches its steps, answers the one that waits for a
yes, and can stop it at any time. The worker does the steps; the board only asks."""

from collections.abc import Sequence

from hugo.act.policy import asks
from hugo.act.store import MAX_TASK, OPEN, Task, TaskStatus
from hugo.board.page import Context, _e, clock, shell
from hugo.board.views import Hub

ENDED = {
    TaskStatus.PENDING: "Starting",
    TaskStatus.WORKING: "Working",
    TaskStatus.ASKING: "Waiting for you",
    TaskStatus.FINISHED: "I think it is done, please check",
    TaskStatus.STUCK: "I got stuck",
    TaskStatus.BLOCKED: "Stopped at a window I do not use",
    TaskStatus.STOPPED: "Stopped",
    TaskStatus.FAILED: "Something went wrong, so I stopped",
}


def task_page(data: Hub, ctx: Context, asked: Sequence[Task]) -> str:
    current = next((t for t in asked if t.status in OPEN), None)
    past = "".join(
        f'<li><div class="nl"><p class="w">{_e(t.goal)}</p>'
        f'<span class="stamp">{_e(ENDED[t.status])} · {_steps(t.steps)} · '
        f"{_e(clock(t.created_at, ctx))}</span></div></li>"
        for t in asked
        if t is not current and not asks(t.goal)  # a question about a task is no task
    )
    main = (
        "<h1>Do it for me</h1>"
        '<p class="lead">Give me a task in the programs on your PC. I press the buttons and fill '
        "the fields myself, without your mouse or keyboard.</p>"
        + (_ask(ctx) if current is None else _now(current, ctx))
        + (
            '<section class="sheet note-new" aria-labelledby="did-h"><div class="sheet-head">'
            f'<h2 id="did-h">Lately</h2></div><ul class="nlines">{past}</ul></section>'
            if past
            else ""
        )
    )
    return shell("Do it for me - The Hub", "ask", data, ctx, main, refresh=2 if current else None)


def _steps(n: int) -> str:
    return "1 step" if n == 1 else f"{n} steps"


def _ask(ctx: Context) -> str:
    return (
        '<section class="sheet" aria-label="Ask"><div class="sheet-body">'
        '<form method="post" action="/do" class="mform wide">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        '<label class="grow"><span>What should I do?</span><input name="goal" required '
        f'maxlength="{MAX_TASK}" autocomplete="off" '
        'placeholder="Open Calculator and work out 12 times 7"></label>'
        '<button class="btn primary" type="submit">Do it</button>'
        '<p class="hint">I ask you here before I send, buy, delete, save, or close anything, and '
        "I type only words from your task. I do not use The Hub, email, banking, password, "
        "file, or command windows.</p></form></div></section>"
    )


def _now(task: Task, ctx: Context) -> str:
    asking = task.status is TaskStatus.ASKING and task.answer is None
    hidden = (
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        f'<input type="hidden" name="task" value="{task.id}">'
    )
    answer = (
        f'<form method="post" action="/do/answer">{hidden}'
        f'<input type="hidden" name="step" value="{task.steps}">'
        '<button class="btn primary" type="submit" name="say" value="yes">Yes, do it</button>'
        "</form>"
        if asking
        else ""
    )
    question = "<p>May I do this? I wait three minutes for your answer.</p>" if asking else ""
    return (
        '<section class="sheet" aria-labelledby="now-h"><div class="sheet-head">'
        f'<h2 id="now-h">{_e(ENDED[task.status])}</h2></div><div class="sheet-body task-now">'
        f'<p class="w">{_e(task.goal)}</p>'
        f'<p role="status">{_e(task.doing or "Waiting for my turn")}'
        f' <span class="stamp">{_steps(task.steps)}</span></p>{question}'
        f'<div class="task-do">{answer}<form method="post" action="/do/stop">{hidden}'
        f'<button class="btn" type="submit">{"No, stop" if asking else "Stop"}</button></form>'
        "</div></div></section>"
    )
