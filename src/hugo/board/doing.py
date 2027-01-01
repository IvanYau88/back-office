"""A task the owner typed to Ask Hugo, as the chat shows it: the line in the conversation, and
the card with the window Hugo works in, its pointer, and the step that waits for a yes.

Every word here is code's, but the step's own (`Task.doing`), which may name a control on the
screen and shows only while the task runs. board.js moves the pointer and swaps the pictures.
"""

from dataclasses import dataclass
from datetime import timedelta
from html import escape

from hugo.act.policy import asks
from hugo.act.store import LATE_S, OPEN, Task, TaskStatus
from hugo.runtime.clock import parse_iso

_SAYS = {
    TaskStatus.PENDING: "Starting on your PC…",
    TaskStatus.WORKING: "Working on your PC…",
    TaskStatus.ASKING: "I need your yes before the next step.",
    TaskStatus.FINISHED: "I think that's done, in {steps}.",
    TaskStatus.STUCK: "I got stuck after {steps}, so I stopped.",
    TaskStatus.BLOCKED: "I stopped at a window I don't use, such as email, a bank, a password, "
    "or The Hub. I kept no picture of it.",
    TaskStatus.STOPPED: "Stopped after {steps}.",
    TaskStatus.FAILED: "Something went wrong after {steps}, so I stopped.",
}
_LATE = "I was busy with something else and could not start in time. Ask me again."
_NOWHERE = (
    "I couldn't start on that: I found no program I may use for it. "
    "I leave email, banks, passwords, files, and terminals alone."
)
_LOOKED = {  # what a question about the last task gets
    TaskStatus.WORKING: "I'm looking at your PC again…",
    TaskStatus.FINISHED: "Yes. I looked again, and it's done.",
    TaskStatus.STUCK: "No. I looked again, and it isn't done yet.",
    TaskStatus.FAILED: "I looked again, but I can't tell whether it's done.",
}
_PICTURE = " This is how the window looks now."
_POINTER = (
    '<svg class="ptr" id="live-ptr" viewBox="0 0 24 24" aria-hidden="true">'
    '<path d="M4 2l15.5 11.2-7 1.1L8.8 21z"/></svg>'
)


@dataclass(frozen=True)
class Doing:
    task: Task
    picture: bool  # The Hub still has a picture of its window

    @property
    def open(self) -> bool:
        return self.task.status in OPEN


def task_state(task: Task) -> str:
    """What the card depends on: board.js asks for a fresh one when this changes."""
    waits = task.status is TaskStatus.ASKING and task.answer is None
    return f"asking-{task.steps}" if waits else "open" if task.status in OPEN else "ended"


def steps(n: int) -> str:
    return "1 step" if n == 1 else f"{n} steps"


def task_line(task: Task) -> str:
    """The step under way."""
    return f"{task.doing or 'Waiting for my turn'} · {steps(task.steps)}"


def task_says(doing: Doing) -> str:
    """Hugo's line in the chat."""
    task = doing.task
    if task.status is TaskStatus.FAILED and not task.steps and task.done_at is not None:
        waited = parse_iso(task.done_at) - parse_iso(task.created_at)
        if waited > timedelta(seconds=LATE_S):
            return _LATE
    looked = _LOOKED.get(task.status) if asks(task.goal) else None
    if task.status is TaskStatus.STUCK and not task.steps and looked is None:
        return _NOWHERE
    said = looked or _SAYS[task.status].format(steps=steps(task.steps))
    return said + (_PICTURE if doing.picture and not doing.open else "")


def task_picture(task: Task) -> str:
    """The newest picture, which opens in its full size."""
    where = f"/do/picture?task={task.id}"
    return (
        f'<a href="{where}" target="_blank" rel="noopener" title="Open it in full size">'
        f'<img id="live-img" src="{where}" alt="The window I work in on your PC"></a>'
    )


def task_card(doing: Doing, *, question: int, csrf: str, close: str) -> str:
    """The window Hugo works in, over Hugo; nothing for a task that left no picture."""
    task = doing.task
    if not doing.open and not doing.picture:
        return ""
    state = task_state(task)
    asking = state.startswith("asking")
    hidden = (
        f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
        f'<input type="hidden" name="task" value="{task.id}">'
        f'<input type="hidden" name="q" value="{question}">'
    )
    yes = (
        f'<form method="post" action="/do/answer">{hidden}'
        f'<input type="hidden" name="step" value="{task.steps}">'
        '<input type="hidden" name="say" value="yes">'
        '<button class="btn primary" type="submit">Yes, do it</button></form>'
        if asking
        else ""
    )
    buttons = (
        f'<div class="task-do">{yes}<form method="post" action="/do/stop">{hidden}'
        f'<button class="btn" type="submit">{"No, stop" if asking else "Stop"}</button></form>'
        "</div>"
        if doing.open
        else ""
    )
    line = task_line(task) if doing.open else "Click the picture to see it in full size."
    ask = '<p class="live-ask">May I do this? I wait three minutes.</p>' if asking else ""
    picture = task_picture(task) if doing.picture else ""
    empty = "" if doing.picture else '<p class="live-none">Looking for the window…</p>'
    return (
        f'<section class="rcard live" id="rcard" aria-labelledby="rcard-t" data-q="{question}" '
        f'data-task="{task.id}" data-state="{state}">'
        '<button class="x" type="button" id="rcard-x" aria-label="Close the card" '
        f'title="Close (Esc)">{close}</button>'
        f'<h2 id="rcard-t">{escape(task.goal)}</h2>'
        f'<div class="screen-of"><div class="shot" id="live-shot">{picture}'
        f"{_POINTER if doing.open else ''}</div>{empty}</div>"
        f'<div class="live-foot"><div><p id="live-line" role="status">{escape(line)}</p>{ask}</div>'
        f"{buttons}</div></section>"
    )
