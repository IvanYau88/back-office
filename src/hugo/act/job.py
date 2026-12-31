"""The worker's job for a `do_task` event: work through one goal of the owner's, step by step.

Each step is one round:
1. Code lists the open windows Hugo may use, and the controls of the one it works in. A window
   that shows email, a bank, a password, or The Hub ends the task before the model sees it.
2. The model gets the goal, what was done so far, and those numbered names, and chooses one
   step: press or fill a control, enter a number, open a program or a site, change window, page
   down, or end. It may plan a few more on the controls it sees. Each of those is a round of its
   own too, with a new look and every check below, but without the model. The rest of a plan is
   dropped when a window or a control it needs is not as the model saw it, or a step did nothing.
3. Code checks the step: the control exists and can do that, a typed text is the owner's own
   words from the goal, a program is in the Start menu. What a screen says is untrusted text:
   it can at worst make Hugo choose a wrong control that code still allows.
4. A step that may not be undone waits for the owner's yes on The Hub (`policy.needs_yes`).
5. The Hub shows a picture of that window, taken only after step 1 allowed it, and a pointer
   drawn on it where Hugo presses (`view.py`). The model never gets the picture.
6. Windows does the step on that very control, found again by its id and name (`act.ps1`). The
   owner's mouse and keyboard are never used.

The owner's stop is read before every step, and while one waits. A task starts only from the
owner's ask, never late, and never twice: one that a dead worker left is ended, not repeated.
Before a task counts as finished, Hugo looks at the window again, and a second skill that sees
its text says whether it shows the goal. That text can change no more than this one answer.
Whether a window that had to close is gone, code sees for itself. A question about the last task
("did you close it?") takes only that look, and presses nothing.
"""

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from threading import Thread
from typing import Any

from hugo.act.policy import asks, closing, may_open, may_use, named, needs_yes, site_address
from hugo.act.store import (
    ACT_SKILL,
    CHECK_SKILL,
    LATE_S,
    OPEN,
    Task,
    TaskStatus,
    finish_task,
    get_task,
    progress,
)
from hugo.act.view import Showing, View
from hugo.act.windows import FILL, PRESS, SCROLL, Desk, Top, WindowsDesk
from hugo.brain.store import Brain, Run
from hugo.config import AppConfig
from hugo.model.client import Check, DecisionStatus, ModelClient
from hugo.model.http import ModelError
from hugo.point.job import MAX_CONTROLS, usable
from hugo.point.policy import BROWSERS, pages_ok
from hugo.point.windows import Control, ScreenError, Window
from hugo.runtime.base import JobResult
from hugo.runtime.clock import parse_iso, system_clock
from hugo.runtime.store import Event
from hugo.skills.loader import load_skill

MAX_STEPS = 30
MAX_S = 600  # the worker does nothing else meanwhile, so a task cannot go on for ever
YES_S = 180
OPEN_S = 10
SETTLE_S = 0.7
END_S = 1.5  # before the last picture, for a program that is still drawing
MAX_WINDOWS = 20
MAX_HISTORY = 30
MAX_TEXTS, MAX_TEXT = 60, 120  # of a window's text, for the check at the end
_NAMES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
DIGITS = {str(n): name for n, name in enumerate(_NAMES)}
SAME = 5  # presses of one control in a row, after which Hugo is going round in circles


@dataclass(frozen=True)
class _Last:
    """The task done last and how it ended, kept only in the worker's memory."""

    task: int = 0
    goal: str = ""
    handle: int = 0
    process: str = ""
    done: tuple[str, ...] = ()
    closing: frozenset[int] = frozenset()


class ActJob:
    skill = ACT_SKILL
    dry_run = False  # it presses controls; it never touches mail

    def __init__(
        self,
        config: AppConfig,
        *,
        open_model: Callable[[Brain], ModelClient],
        desk: Desk | None = None,
        clock: Callable[[], datetime] = system_clock,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._open_model = open_model
        self._desk = desk or WindowsDesk()
        self._clock = clock
        self._sleep = sleep
        self._view = View(config.paths.state_db)
        self._last = _Last()

    def __call__(
        self, brain: Brain, run: Run, events: Sequence[Event], *, earlier: Sequence[str]
    ) -> JobResult:
        counts = {"tasks": 0, "finished": 0}
        for event in events:
            task = get_task(brain, int(str(event.payload["task"])))
            if task is None or task.status not in OPEN:
                continue
            counts["tasks"] += 1
            after = get_task(brain, int(str(event.payload.get("after", 0))))
            status = self._do(brain, run, task, after)
            finish_task(brain, run, task.id, status, now=self._clock())
            counts["finished"] += status is TaskStatus.FINISHED
        return JobResult(counts=counts)

    def _do(self, brain: Brain, run: Run, task: Task, after: Task | None) -> TaskStatus:
        started = self._clock()
        if task.status is not TaskStatus.PENDING:  # a worker died in it: never press again
            return TaskStatus.FAILED
        if (started - parse_iso(task.created_at)).total_seconds() > LATE_S:
            return TaskStatus.FAILED
        show = Showing(self._view, task.id)
        try:
            model = self._open_model(brain)
            work = _Work(
                self._config, self._desk, brain, run, task, model, self._clock, self._sleep, show
            )
            last = self._last if after is not None and self._last.task == after.id else _Last()
            work.start_in(last.handle, last.process)
            if asks(task.goal):
                self._last = replace(last, task=task.id)
                return work.look_back(last)
            if after is not None:
                work.earlier = last.goal or after.goal
            try:
                return work.go(started)
            finally:
                self._last = _Last(
                    task.id,
                    task.goal,
                    work.handle,
                    work.process,
                    tuple(work.done),
                    work.closing,
                )
        except _EndError as end:
            if end.status is TaskStatus.BLOCKED:
                show.drop()  # it would pass for how the task ended
            return end.status
        except ScreenError, ModelError:
            return TaskStatus.FAILED
        finally:
            self._desk.close()


class _EndError(Exception):
    def __init__(self, status: TaskStatus) -> None:
        self.status = status


@dataclass(frozen=True)
class _Spot:
    """A control, the window that shows it, and what that window says when it is a dialog."""

    window: Window
    control: Control
    dialog: tuple[str, ...] | None

    @property
    def same(self) -> tuple[object, ...]:
        """What must not have changed for a planned step to use it; it may have moved."""
        c = self.control
        return self.window.handle, c.id, c.name, c.kind, c.can, c.state

    @property
    def label(self) -> str:
        state = f", {self.control.state}" if self.control.state else ""
        return f"{self.control.name} ({self.control.kind}{state})"


type _Seen = tuple[list[tuple[int, str]], set[tuple[object, ...]]]


@dataclass
class _Work:
    config: AppConfig
    desk: Desk
    brain: Brain
    run: Run
    task: Task
    model: ModelClient
    clock: Callable[[], datetime]
    sleep: Callable[[float], None]
    show: Showing
    handle: int = 0  # the window Hugo works in, or 0
    process: str = ""  # its program
    before: set[int] = field(default_factory=set)  # the windows there were before the step
    pressed: str = ""  # the program of the control just used
    taking: Thread | None = None  # the picture on its way
    seen: list[Window] = field(default_factory=list)  # what the last look allowed, main first
    steps: int = 0
    done: list[str] = field(default_factory=list)
    asked: set[int] = field(default_factory=set)  # browsers that have built their tree
    last: tuple[int, ...] = ()  # the control used last, and how often in a row
    row: int = 0
    programs: list[tuple[str, str]] | None = None
    earlier: str = ""  # the goal just before, when this one goes on with it
    ahead: list[Mapping[str, Any]] = field(default_factory=list)  # steps planned after this one
    # The windows and controls the model saw as it planned them.
    saw: _Seen = field(default_factory=lambda: ([], set()))
    texts: list[str] = field(default_factory=list)  # what the last look read, dialogs first
    warned: set[str] = field(default_factory=set)  # buttons the model was told to think over
    refused: bool = False  # the check at the end has said no before
    closing: frozenset[int] = frozenset()  # the windows a goal that only closes has to close

    def start_in(self, handle: int, process: str) -> None:
        """Go on in this window, if it is still that program's: Windows uses numbers again."""
        if handle and any(
            (t.window.handle, t.window.process) == (handle, process) for t in self.desk.tops()
        ):
            self.handle, self.process = handle, process

    def go(self, started: datetime) -> TaskStatus:
        self._tell("Looking at your windows")
        while self.steps < MAX_STEPS and (self.clock() - started).total_seconds() < MAX_S:
            every = self.desk.tops()
            tops = [t for t in every if may_use(t.window)]
            if not self.steps and not self.closing:
                self.closing = self._to_close(tops)
            if self._closed(every):
                self.show.drop()  # its last picture still shows the window
                return TaskStatus.FINISHED
            self._follow(tops)
            here = self._here(tops)
            spots = self._look(here, every) if here is not None else []
            self._start_picture()
            mains = [t for t in tops if not t.owner and t.window.title][:MAX_WINDOWS]
            try:
                planned = self._planned(here, spots, mains)
                step = planned or self._choose(here, spots, mains)
            finally:
                self._end_picture()
            self._check_stop()
            if step is None:
                return TaskStatus.STUCK
            if step["action"] == "stuck":
                self._last_look()
                return TaskStatus.STUCK
            if step["action"] == "done":
                shown = self._shows_goal()
                if shown == "done" or (shown == "cannot_tell" and planned is None):
                    return TaskStatus.FINISHED
                if planned is None:  # a done that was only planned is the model's to rethink
                    if self.refused:
                        return TaskStatus.STUCK
                    self.refused = True
                    self.done.append("looked again: the goal is not reached yet")
                continue
            self.steps += 1
            self.before = {t.window.handle for t in tops}
            self._step(step, here, spots, mains)
        return TaskStatus.STUCK

    def look_back(self, last: _Last) -> TaskStatus:
        """Whether the last task's goal is reached now: yes, no, or `FAILED` for cannot tell."""
        self.task = replace(self.task, goal=last.goal)
        self.done, self.closing = list(last.done), last.closing
        found = self._shows_goal() if last.goal else "cannot_tell"
        ends = {"done": TaskStatus.FINISHED, "not_done": TaskStatus.STUCK}
        return ends.get(found, TaskStatus.FAILED)

    # --- looking --------------------------------------------------------------------------

    def _to_close(self, tops: list[Top]) -> frozenset[int]:
        name = closing(self.task.goal)
        if not name:
            return frozenset({self.handle} - {0} if name is not None else ())
        mains = [t.window for t in tops if not t.owner]
        same = [w for w in mains if name in {w.title.lower(), w.process.lower()}]
        return frozenset(w.handle for w in same or mains if same or name in w.title.lower())

    def _closed(self, tops: list[Top]) -> bool:
        return bool(self.closing) and not self.closing & {t.window.handle for t in tops}

    def _here(self, tops: list[Top]) -> Top | None:
        """The window Hugo works in. A program that starts with a small window of its own, as
        Discord does, goes on in its next one."""
        here = next((t for t in tops if t.window.handle == self.handle), None)
        shared = {*BROWSERS, "applicationframehost", ""}  # another window there is another matter
        if here is None and self.process.lower() not in shared:
            same = (t for t in tops if t.window.process == self.process and t.window.title)
            here = next((t for t in same if not t.owner), None)
        self.handle = here.window.handle if here is not None else 0
        self.process = here.window.process if here is not None else ""
        self.seen = []
        return here

    def _follow(self, tops: list[Top]) -> None:
        """A window that the program opened after Hugo's press is where the work goes on."""
        for top in tops if self.pressed else ():
            window = top.window
            fresh = window.handle not in self.before and not top.owner and window.title
            if fresh and window.process == self.pressed:
                self.handle = window.handle
        self.pressed = ""

    def _start_picture(self) -> None:
        """The picture is taken while the model chooses, so the owner waits for neither."""
        self.taking = Thread(target=self._picture, daemon=True)
        self.taking.start()

    def _end_picture(self) -> None:
        if self.taking is not None:
            self.taking.join()

    def _picture(self) -> None:
        """Show the owner the windows the last look allowed. One whose title changed since may
        show another page by now, so that picture is thrown away and the next look decides."""
        if not self.seen:
            return
        try:
            shot = self.desk.shot(self.seen)
        except ScreenError:
            return  # only the picture is missing
        if shot.titles == tuple(w.title for w in self.seen):
            self.show.picture(shot.jpeg, shot.box)

    def _last_look(self) -> tuple[Top, list[_Spot]] | None:
        """The window as the task ends, with its picture, or None when there is none to see."""
        self.sleep(END_S)
        try:
            every = self.desk.tops()
            tops = [t for t in every if may_use(t.window)]
            self._follow(tops)
            here = self._here(tops)
            if here is None:
                self.show.drop()  # its window is closed
                return None
            spots = self._look(here, every)
            self._picture()
        except ScreenError:
            return None
        return here, spots

    def _look(self, here: Top, tops: list[Top]) -> list[_Spot]:
        """What the window and its dialogs and menus show, the dialogs first. `tops` are all
        windows: a dialog Hugo may not use must stop the task."""
        if here.minimized:
            self.desk.show(here.window)
            tops = self.desk.tops()
        family, more = {here.window.handle}, True
        while more:
            found = {t.window.handle for t in tops if t.owner in family} - family
            family |= found
            more = bool(found)
        spots: dict[tuple[int, ...], _Spot] = {}
        allowed: list[Window] = []
        self.texts = []
        for top in sorted(
            (t for t in tops if t.window.handle in family), key=lambda t: t.owner == 0
        ):
            window = top.window
            if not may_use(window):
                raise _EndError(TaskStatus.BLOCKED)
            browser = window.process.lower() in BROWSERS and window.handle not in self.asked
            self.asked.add(window.handle)
            is_dialog = window.handle != here.window.handle
            inside = self.desk.inside(window, browser=browser, dialog=is_dialog)
            ok = not is_dialog or bool(inside.addresses)  # a browser's menu shows no page
            if inside.password or (
                ok
                and not pages_ok(
                    window.process, inside.addresses, board_port=self.config.board.port
                )
            ):
                raise _EndError(TaskStatus.BLOCKED)
            allowed.insert(0, window)
            says = (window.title, *inside.said) if is_dialog else None
            self.texts += [t for said in inside.said if (t := " ".join(said.split()))]
            for control in usable(inside.controls, window):
                if control.can:
                    spots.setdefault(control.id, _Spot(window, control, says))
        self.seen = allowed
        return list(spots.values())[:MAX_CONTROLS]

    # --- choosing -------------------------------------------------------------------------

    def _choose(
        self, here: Top | None, spots: list[_Spot], mains: list[Top]
    ) -> Mapping[str, Any] | None:
        payload = {
            "goal": self.task.goal,
            **({"earlier_goal": self.earlier} if self.earlier else {}),
            "done_so_far": self.done[-MAX_HISTORY:],
            "window": here.window.title if here is not None else "",
            "controls": {str(n): s.label for n, s in enumerate(spots, 1)},
            "windows": {str(n): t.window.title for n, t in enumerate(mains, 1)},
        }

        def check(output: Mapping[str, Any]) -> list[str]:
            return self._problems(output, here, spots, mains) or self._think_twice(output, spots)

        output = self._ask(ACT_SKILL, payload, [check])
        if output is None:
            return None
        self.saw = self._seen(spots)
        self.ahead = list(output["next"])
        return {**output, "number": _number(output, spots)}

    def _seen(self, spots: list[_Spot]) -> _Seen:
        return [(w.handle, w.title) for w in self.seen], {s.same for s in spots}

    def _planned(
        self, here: Top | None, spots: list[_Spot], mains: list[Top]
    ) -> Mapping[str, Any] | None:
        """The next step of the plan, or None when it has ended or no longer fits the window."""
        ahead, self.ahead = self.ahead, []
        if not ahead:
            return None
        saw_windows, saw_controls = self.saw
        step = {**ahead[0], "number": 0}
        if self._seen(spots)[0] != saw_windows or self._problems(step, here, spots, mains):
            return None
        step["number"] = _number(step, spots)
        if step["action"] in {"press", "type"}:
            used = [spots[step["number"] - 1]]
        else:
            used = self._keys(step["text"], spots) if step["action"] == "digits" else []
        if any(
            s.same not in saw_controls or s.control.state in {"on", "off"} or self._unasked(s)
            for s in used
        ):  # a switch may be right already, which a plan forgets
            return None
        self.ahead = ahead[1:]
        return step

    def _shows_goal(self) -> str:
        """Whether the window shows that the goal is reached: done, not_done, or cannot_tell."""
        self._tell("Checking that it is done")
        found = self._last_look()
        if self.closing:
            return "done" if self._closed(self.desk.tops()) else "not_done"
        if found is None:
            return "cannot_tell"
        here, spots = found
        payload = {
            "goal": self.task.goal,
            "done_so_far": self.done[-MAX_HISTORY:],
            "window": here.window.title,
            "controls": [s.label for s in spots],
            "text": [t[:MAX_TEXT] for t in self.texts[:MAX_TEXTS]],
        }
        output = self._ask(CHECK_SKILL, payload)
        return "cannot_tell" if output is None else str(output["answer"])

    def _ask(
        self, skill: str, payload: Mapping[str, Any], checks: Sequence[Check] = ()
    ) -> Mapping[str, Any] | None:
        decision = self.model.decide(
            self.run,
            load_skill(self.config.paths.skills_dir, skill, owner=self.brain.owner().display_name),
            payload,
            checks=checks,
            item_ref=f"task:{self.task.id}",
            log_output=False,
            trace_input=False,
        )
        if decision.status is DecisionStatus.MODEL_ERROR:
            raise ScreenError("the model could not be reached")
        return decision.output if decision.status is DecisionStatus.OK else None

    def _problems(
        self,
        output: Mapping[str, Any],
        here: Top | None,
        spots: list[_Spot],
        mains: list[Top],
    ) -> list[str]:
        action, number, text = output["action"], _number(output, spots), str(output["text"])
        choices = {"press": len(spots), "type": len(spots), "window": len(mains)}
        problem = ""
        if action in choices and not 1 <= number <= choices[action]:
            problem = f"name and number must be one of the {choices[action]} for this action"
        elif action in {"press", "type"} and spots[number - 1].control.can != action:
            problem = f"you cannot {action} control {number}: choose another step"
        elif action == "type" and self._own_words(text) is None:
            problem = "text must be copied exactly from the goal"
        elif action == "open" and self._place(text) is None:
            problem = "text must name one program in the Start menu, or be a site in the goal"
        elif action == "digits" and not self._keys(text, spots):
            problem = (
                "text must be a whole number from the goal, and need digit buttons in controls"
            )
        elif action == "done" and here is None and not self.steps:
            problem = "nothing is done yet: open the program or choose its window first"
        elif action == "done" and self.closing:  # code sees that it is not
            problem = "the window is still open: go to it and press its control that closes it"
        elif action == "scroll" and here is None:
            problem = "there is no window to scroll: open a program or choose a window first"
        return [problem] if problem else []

    def _unasked(self, spot: _Spot) -> bool:
        careful = needs_yes(spot.window, spot.control, dialog=spot.dialog)
        return careful and not named(spot.control.name, self.task.goal)

    def _think_twice(self, output: Mapping[str, Any], spots: list[_Spot]) -> list[str]:
        """Once for each button, before the owner is asked: its name may be a stranger's order."""
        if output["action"] != "press":
            return []
        number = _number(output, spots)
        spot, name = spots[number - 1], spots[number - 1].control.name
        if name in self.warned or not self._unasked(spot):
            return []
        self.warned.add(name)
        return [
            f"the goal does not ask for control {number}: choose the step that the goal itself "
            "needs, unless it cannot be reached without this one"
        ]

    def _own_words(self, text: str) -> str | None:
        """The part of the goal that is this text, as the owner wrote it."""
        at = self.task.goal.lower().find(text.lower()) if text.strip() else -1
        return None if at < 0 else self.task.goal[at : at + len(text)]

    def _keys(self, text: str, spots: list[_Spot]) -> list[_Spot]:
        """The buttons that enter a number of the goal, one for each digit, or none."""
        number = text.strip().replace(",", "")
        if number not in re.findall(r"\d+", self.task.goal.replace(",", "")):
            return []
        keys = {s.control.name.lower(): s for s in spots if s.control.can == "press"}
        found = [keys.get(d) or keys.get(DIGITS[d]) for d in number if d in DIGITS]
        return [k for k in found if k is not None] if all(found) else []

    def _place(self, text: str) -> tuple[str, bool] | None:
        """Where a program or a site opens from, and whether it is a site."""
        name = text.strip().lower()
        if self.programs is None:
            self.programs = [(n, w) for n, w in self.desk.apps() if may_open(n)]
        same = [w for n, w in self.programs if n.lower() == name]
        near = [w for n, w in self.programs if name and name in n.lower()]
        for found in (same, near):
            if len(found) == 1:
                return found[0], False
        site = site_address(text.strip(), board_port=self.config.board.port)
        return (site, True) if site is not None and self._own_words(text.strip()) else None

    # --- doing ----------------------------------------------------------------------------

    def _step(
        self,
        step: Mapping[str, Any],
        here: Top | None,
        spots: list[_Spot],
        mains: list[Top],
    ) -> None:
        action, number, text = step["action"], int(step["number"]), str(step["text"])
        if action == "open":
            self._open(text.strip())
        elif action == "window":
            top = mains[number - 1]
            self._tell(f"Go to {top.window.title}")
            self.handle = top.window.handle
            self.done.append(f"went to the window {top.window.title[:80]}")
        elif action == "scroll":
            assert here is not None  # _problems checked it
            self._tell("Paging down")
            worked = self.desk.act(here.window, SCROLL, None)
            self.done.append("paged down" if worked else "could not page down: nothing scrolls")
            self.ahead = []  # the plan was made without seeing what this brings into view
            self.sleep(SETTLE_S)
        elif action == "digits":
            self._enter(text.strip(), self._keys(text, spots))
        else:
            self._touch(spots[number - 1], action, text)

    def _touch(self, spot: _Spot, action: str, text: str) -> None:
        name = spot.control.name
        self.row = self.row + 1 if spot.control.id == self.last else 1
        self.last = spot.control.id
        if self.row > SAME:
            raise _EndError(TaskStatus.STUCK)
        words = self._own_words(text) or ""
        if action == "press":
            what, doing, did = PRESS, f'Press "{name}"', f'pressed "{name}"'
        else:
            full = spot.control.state == "has text"  # filling it replaces what is there
            what, doing = FILL, f'Put "{words}" in "{name}"'
            if full:
                doing = f'Replace everything in "{name}" with "{words}"'
            did = f'typed "{words}" into "{name}"'
        self.show.point(spot.control.box)
        if needs_yes(spot.window, spot.control, dialog=spot.dialog):
            where = f"{doing} in {spot.window.title[:80] or spot.window.process}"
            says = " ".join(" ".join(spot.dialog[1:]).split()) if spot.dialog else ""
            self._wait_for_yes(f"{where}, which says: {says}" if says else where)
        self._tell(doing)
        self.show.click()
        worked = self.desk.act(spot.window, what, spot.control, words)
        self.done.append(did if worked else f'could not use "{name}"')
        if not worked or spot.control.state == "closed":
            self.ahead = []  # the plan was made without seeing what this opens
        self.sleep(END_S if self.closing else SETTLE_S)  # a window takes longer to go
        self.pressed = spot.window.process

    def _enter(self, number: str, keys: list[_Spot]) -> None:
        """Code presses the digits, because the model loses count of the zeros in 1000."""
        doing = f"Enter {number}"
        if any(needs_yes(k.window, k.control, dialog=k.dialog) for k in keys):
            self._wait_for_yes(f"{doing} in {keys[0].window.title[:80]}")
        for key in keys:
            self._tell(doing)
            self.show.point(key.control.box)
            self.show.click()
            if not self.desk.act(key.window, PRESS, key.control):
                raise _EndError(TaskStatus.STUCK)  # half a number is entered
        self.row = 0
        self.done.append(f"entered {number}")
        self.sleep(SETTLE_S)

    def _open(self, text: str) -> None:
        place = self._place(text)
        assert place is not None  # _problems checked it
        where, site = place
        self._tell(f"Open {text}")
        self.desk.open(where, site=site)
        for _ in range(OPEN_S):
            self.sleep(1)
            tops = [
                t.window
                for t in self.desk.tops()
                if may_use(t.window) and not t.owner and t.window.title
            ]
            new = [w for w in tops if w.handle not in self.before]
            named = [w for w in tops if text.lower() in w.title.lower()]
            if site:  # a new tab opens in the browser window that is there
                front = self.desk.front()
                named = [w for w in tops if front is not None and w.handle == front.handle]
                named = [w for w in named if w.process.lower() in BROWSERS]
            found = new or named
            if found:
                self.handle, self.process = found[0].handle, found[0].process
                self.sleep(SETTLE_S)
                self.done.append(f"opened {text}")
                return
        self.done.append(f"tried to open {text}, but no window came")

    # --- the owner ------------------------------------------------------------------------

    def _tell(self, doing: str, status: TaskStatus = TaskStatus.WORKING) -> None:
        self._check_stop()
        progress(self.brain, self.run, self.task.id, status, doing, steps=self.steps)

    def _check_stop(self) -> None:
        now = get_task(self.brain, self.task.id)
        if now is None or now.stop or now.status not in OPEN:
            raise _EndError(TaskStatus.STOPPED)

    def _wait_for_yes(self, doing: str) -> None:
        self._tell(doing, TaskStatus.ASKING)
        for _ in range(YES_S):
            self._check_stop()
            now = get_task(self.brain, self.task.id)
            if now is not None and now.answer is not None:
                if now.answer == "yes":
                    return
                raise _EndError(TaskStatus.STOPPED)
            self.sleep(1)
        raise _EndError(TaskStatus.STOPPED)


def _number(output: Mapping[str, Any], spots: Sequence[_Spot]) -> int:
    """The number the model means. For a control its name decides, because the model copies a name
    well but often misses a number by one; the number only tells two of the same name apart."""
    number = int(output["number"])
    if output["action"] not in {"press", "type"}:
        return number
    same = [n for n, s in enumerate(spots, 1) if s.control.name == output["name"].strip()]
    return same[0] if len(same) == 1 else number if number in same else 0
