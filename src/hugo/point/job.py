"""The worker's job for a `point_screen` event: look at the front window once, and draw rings
around the control the owner must press. The owner does the pressing.

1. Wait until `SWITCH_S` after the owner asked, so they can bring their window to the front. An
   ask older than `LATE_S` is dropped: Hugo never looks at a moment the owner does not expect.
2. Code checks the window's program and title, then the addresses of its pages and whether it
   shows a password field (`policy.py`). A blocked window stops here: its controls never reach
   the model, and no picture is taken.
3. The model gets the goal and the numbered names of the controls, and chooses one number.
4. Only if none fits, code takes a picture of that window alone and the model gives a place in
   it. The picture is in memory for this call only: no file, trace, or log entry holds it.
5. The front window must still be the same one, in the same place, showing the same title, before
   each step that reads it and before the rings are drawn.

What a window shows is untrusted text. The worst it can do is move the rings: this package has
no code that clicks or types.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from hugo.brain.store import Brain, Run
from hugo.config import AppConfig
from hugo.model.client import DecisionStatus, ModelClient
from hugo.model.http import ModelError
from hugo.point.policy import BROWSERS, pages_ok, window_ok
from hugo.point.store import POINT_SKILL, Point, PointStatus, finish, get_point
from hugo.point.windows import Control, Screen, ScreenError, Window, WindowsScreen
from hugo.runtime.base import JobResult
from hugo.runtime.clock import parse_iso, system_clock
from hugo.runtime.store import Event
from hugo.skills.loader import load_skill

PICTURE_SKILL = "point-picture"
SWITCH_S = 5
LATE_S = 45
RING_S = 7
MIN_RING, MAX_RING = 130, 420  # pixels across, with the space the moving ring needs
MAX_CONTROLS = 150
MAX_NAME = 80


class PointJob:
    skill = POINT_SKILL
    dry_run = False  # it writes how the look ended; it never touches mail

    def __init__(
        self,
        config: AppConfig,
        *,
        open_model: Callable[[Brain], ModelClient],
        screen: Screen | None = None,
        clock: Callable[[], datetime] = system_clock,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._open_model = open_model
        self._screen = screen or WindowsScreen()
        self._clock = clock
        self._sleep = sleep

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        found = [get_point(brain, int(str(e.payload["point"]))) for e in events]
        waiting = [p for p in found if p is not None and p.status is PointStatus.PENDING]
        counts = {"points": len(waiting), "shown": 0}
        for point in waiting:
            # Only the newest ask is looked at: an older one is for a window that is gone.
            status = self._show(brain, run, point) if point is waiting[-1] else PointStatus.FAILED
            finish(brain, run, point.id, status, now=self._clock())
            counts["shown"] += status is PointStatus.SHOWN
        return JobResult(counts=counts)

    def _show(self, brain: Brain, run: Run, point: Point) -> PointStatus:
        age = (self._clock() - parse_iso(point.created_at)).total_seconds()
        if age > LATE_S:
            return PointStatus.FAILED
        self._sleep(max(0.0, SWITCH_S - age))
        try:
            window = self._screen.front()
            if window is None:
                raise ScreenError("no window is in front")
            if not window_ok(window.process, window.title):
                raise BlockedError
            look = _Look(self._config, self._screen, window, brain, run, point)
            controls = look.controls(first=True)
            model = self._open_model(brain)
            place = look.from_list(model, controls) or look.from_picture(model)
            if place is None:
                return PointStatus.NOT_THERE
            return PointStatus.SHOWN if look.ring(place) else PointStatus.FAILED
        except BlockedError:
            return PointStatus.BLOCKED
        except ScreenError, ModelError:
            return PointStatus.FAILED


class BlockedError(Exception):
    """The window shows something Hugo never looks at."""


type Place = tuple[int, int, int]  # the middle, and how wide to draw


@dataclass(frozen=True)
class _Look:
    """One look at one window, for one goal."""

    config: AppConfig
    screen: Screen
    window: Window
    brain: Brain
    run: Run
    point: Point

    def controls(self, *, first: bool) -> list[Control]:
        """What the window shows, once code has checked its pages. Raises `BlockedError`."""
        process = self.window.process
        inside = self.screen.inside(self.window, browser=first and process.lower() in BROWSERS)
        port = self.config.board.port
        if inside.password or not pages_ok(process, inside.addresses, board_port=port):
            raise BlockedError
        return usable(inside.controls, self.window)

    def from_list(self, model: ModelClient, controls: list[Control]) -> Place | None:
        if not controls:
            return None
        names = {str(n): f"{c.name} ({c.kind})" for n, c in enumerate(controls, 1)}
        check = partial(_list_problems, len(controls))
        answer = self._ask(model, POINT_SKILL, {"goal": self.point.goal, "controls": names}, check)
        if answer is None or not answer["control"]:
            return None
        left, top, right, bottom = controls[int(answer["control"]) - 1].box
        # The still ring is 0.6 of the drawing across: it goes round the control's height, and
        # round a small control's width.
        across = max(bottom - top, min(right - left, 120)) + 30
        size = max(MIN_RING, min(MAX_RING, round(across / 0.6)))
        return (left + right) // 2, (top + bottom) // 2, size

    def from_picture(self, model: ModelClient) -> Place | None:
        self.controls(first=False)  # the page may have changed: check it again, right before
        self._same()
        png = self.screen.picture(self.window)
        answer = self._ask(model, PICTURE_SKILL, {"goal": self.point.goal}, picture=png)
        if answer is None or not answer["found"]:
            return None
        left, top, right, bottom = self.window.box
        x = left + (right - left) * int(answer["x"]) // 1000
        y = top + (bottom - top) * int(answer["y"]) // 1000
        return x, y, MIN_RING

    def ring(self, place: Place) -> bool:
        self._same()
        x, y, size = place
        return self.screen.ring(self.window, x, y, size=size, seconds=RING_S)

    def _same(self) -> None:
        if self.screen.front() != self.window:
            raise ScreenError("another window came to the front, or this one changed")

    def _ask(
        self,
        model: ModelClient,
        name: str,
        payload: Mapping[str, Any],
        check: Callable[[Mapping[str, Any]], Sequence[str]] | None = None,
        *,
        picture: str | None = None,
    ) -> Mapping[str, Any] | None:
        owner = self.brain.owner().display_name
        decision = model.decide(
            self.run,
            load_skill(self.config.paths.skills_dir, name, owner=owner),
            payload,
            checks=[check] if check else [],
            item_ref=f"point:{self.point.id}",
            log_output=False,
            picture=picture,
            trace_input=False,
        )
        if decision.status is DecisionStatus.MODEL_ERROR:
            raise ScreenError("the model could not be reached")
        return decision.output if decision.status is DecisionStatus.OK else None


def usable(controls: Sequence[Control], window: Window) -> list[Control]:
    """The controls whose middle is inside the window, each name and place once."""
    left, top, right, bottom = window.box
    kept: dict[tuple[str, object], Control] = {}
    for c in controls:
        x, y = (c.box[0] + c.box[2]) // 2, (c.box[1] + c.box[3]) // 2
        name = " ".join(c.name.split())[:MAX_NAME]
        if name and left <= x < right and top <= y < bottom:
            kept.setdefault((name, (x, y)), Control(name, c.kind, c.box))
    return list(kept.values())[:MAX_CONTROLS]


def _list_problems(top: int, output: Mapping[str, Any]) -> list[str]:
    if int(output["control"]) > top:
        return [f"control must be 0 to {top}: there are {top} controls"]
    return []
