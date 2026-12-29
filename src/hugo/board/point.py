"""Show me where: the owner says what they want to do, brings that window to the front, and
Hugo draws rings around the control to press. The worker looks; the board only asks."""

from collections.abc import Sequence

from hugo.board.page import Context, _e, clock, shell
from hugo.board.views import Hub
from hugo.point.store import MAX_GOAL, Point, PointStatus

ENDED = {
    PointStatus.PENDING: "Looking",
    PointStatus.SHOWN: "Shown on your screen",
    PointStatus.NOT_THERE: "I could not find it in that window",
    PointStatus.BLOCKED: "I do not look at that window",
    PointStatus.FAILED: "I could not look. The window changed, or I started too late",
}
_WAITING = (
    '<p class="lead" role="status">Bring the window you need help with to the front now. '
    "I look at it in about five seconds.</p>"
)


def point_page(data: Hub, ctx: Context, asked: Sequence[Point]) -> str:
    waiting = any(p.status is PointStatus.PENDING for p in asked)
    rows = "".join(
        f'<li><div class="nl"><p class="w">{_e(p.goal)}</p>'
        f'<span class="stamp">{_e(ENDED[p.status])} · {_e(clock(p.created_at, ctx))}</span>'
        "</div></li>"
        for p in asked
    )
    main = (
        "<h1>Show me where</h1>"
        + (
            _WAITING
            if waiting
            else '<p class="lead">Say what you want to do in a program on your PC. '
            "I draw rings around what to press, and you press it.</p>"
        )
        + '<section class="sheet" aria-label="Ask"><div class="sheet-body">'
        f'<form method="post" action="/point" class="mform wide">'
        f'<input type="hidden" name="csrf" value="{_e(ctx.csrf)}">'
        '<label class="grow"><span>What do you want to do?</span><input name="goal" required '
        f'maxlength="{MAX_GOAL}" autocomplete="off" placeholder="Turn on dark mode"></label>'
        '<button class="btn primary" type="submit">Show me</button>'
        '<p class="hint">I look once at the window in front, and only when you ask. '
        "Nothing I see is saved or leaves this PC. I never click or type, and I do not look at "
        "The Hub, email, banking, or password windows.</p></form></div></section>"
        + (
            '<section class="sheet note-new" aria-labelledby="asked-h"><div class="sheet-head">'
            f'<h2 id="asked-h">Lately</h2></div><ul class="nlines">{rows}</ul></section>'
            if rows
            else ""
        )
    )
    return shell("Show me where - The Hub", "ask", data, ctx, main, refresh=2 if waiting else None)
