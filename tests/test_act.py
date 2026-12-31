"""Do it for me: which windows and presses are never Hugo's, what waits for the owner's yes, that a
stop and a crash end a task, what is kept, and the page. Offline, on a made-up desk."""

import json
import re
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from hugo.act.job import SAME, ActJob
from hugo.act.policy import (
    asks_after,
    closing,
    goes_on,
    may_open,
    may_use,
    needs_yes,
    site_address,
    wants_doing,
)
from hugo.act.store import (
    ACT_SKILL,
    CHECK_SKILL,
    LATE_S,
    TaskOpenError,
    TaskStatus,
    add_task,
    answer_task,
    get_task,
    progress,
    stop_task,
)
from hugo.act.view import KEEP, View
from hugo.act.windows import FILL, PRESS, SCROLL, Shot, Top
from hugo.board.doing import Doing, task_says
from hugo.brain.db import SCHEMA_VERSION, migrate
from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.point.store import PointError
from hugo.point.windows import Control, Inside, Window, script
from hugo.runtime.store import EventKind, events
from hugo.skills.loader import load_skill
from tests.fakes import TEST_KEY, FakeOllama, model_config
from tests.test_board import Board, board  # noqa: F401  the fixture

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 9, 15, tzinfo=UTC)
PLAN = Window(7, "planner", "Garden planner", (0, 0, 1000, 800))
ASK = Window(8, "planner", "Archive", (100, 100, 500, 300))
GOAL = "Name the bed North corner, turn on reminders and archive it"


def control(
    name: str, n: int, kind: str = "Button", can: str = "press", state: str = ""
) -> Control:
    return Control(name, kind, (10, 10 * n, 90, 10 * n + 8), can, state, (42, n))


NAME = control("Bed name", 1, "Edit", "type", "empty")
REMIND = control("Reminders", 2, "CheckBox", state="off")
SEND = control("Send to everyone", 3)


def step(
    action: str,
    name: str = "",
    number: int = 0,
    text: str = "",
    then: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    now = {"action": action, "name": name, "number": number, "text": text}
    return {"left": "", **now, "next": list(then)}


def press(name: str, number: int = 0, then: Sequence[dict[str, str]] = ()) -> dict[str, Any]:
    return step("press", name, number, then=then)


def later(action: str, name: str = "", text: str = "") -> dict[str, str]:
    """A step that was planned ahead."""
    return {"action": action, "name": name, "text": text}


GO_TO = step("window", number=1)
DONE = step("done")


def checked(answer: str) -> dict[str, str]:
    """What the look at the end says."""
    return {"found": "", "answer": answer}


@dataclass
class FakeDesk:
    windows: list[Top] = field(default_factory=lambda: [Top(PLAN, 0, False)])
    shows: dict[int, Inside] = field(
        default_factory=lambda: {7: Inside((), False, (NAME, REMIND, SEND))}
    )
    programs: list[tuple[str, str]] = field(
        default_factory=lambda: [("Calculator", "calc!App"), ("Windows PowerShell", "ps")]
    )
    did: list[tuple[int, int, str, str]] = field(default_factory=list)
    opened: list[tuple[str, bool]] = field(default_factory=list)
    shown: list[int] = field(default_factory=list)
    comes: Top | None = None  # the window that opens
    shots: list[tuple[int, ...]] = field(default_factory=list)
    closed: int = 0  # how often the desk was put away
    title_then: str | None = None  # the title a picture finds, when it is not the same any more

    def front(self) -> Window | None:
        return self.windows[0].window if self.windows else None

    def tops(self) -> list[Top]:
        return list(self.windows)

    def apps(self) -> list[tuple[str, str]]:
        return self.programs

    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
        return self.shows[window.handle]

    def open(self, where: str, *, site: bool) -> None:
        self.opened.append((where, site))
        if self.comes is not None:
            self.windows.append(self.comes)

    def show(self, window: Window) -> None:
        self.shown.append(window.handle)

    def shot(self, windows: Sequence[Window]) -> Shot:
        self.shots.append(tuple(w.handle for w in windows))
        titles = tuple(self.title_then or w.title for w in windows)
        return Shot(f"picture {len(self.shots)}".encode(), windows[0].box, titles)

    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
        self.did.append((window.handle, what, control.name if control else "", text))
        return True

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def world(
    config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Brain, AppConfig]]:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "memory"))
    config = replace(config, paths=replace(config.paths, skills_dir=REPO / "skills"))
    brain = Brain.open(config.paths.state_db)
    yield brain, config
    brain.close()


def do(
    world: tuple[Brain, AppConfig],
    desk: FakeDesk,
    answers: Sequence[dict[str, Any]],
    *,
    goal: str = GOAL,
    say: str | None = None,
    late: float = 0,
    retries: int = 0,
    end: str | None = "done",
) -> tuple[TaskStatus, FakeOllama]:
    """Run one task. While a step waits, the owner says `say`: yes, no, stop, or nothing. The
    look at the end says `end` after each DONE, or what is in `answers` when it is None."""
    brain, config = world
    if end is not None:
        answers = [x for a in answers for x in ([a, checked(end)] if a == DONE else [a])]
    ollama = FakeOllama(answers=[a if "error" in a else json.dumps(a) for a in answers])
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=retries,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(config.paths.data_dir / "traces"),
    )
    with brain.run(ACT_SKILL, dry_run=False) as run:
        task = add_task(brain, run, goal, now=NOW)

    def owner(_: float) -> None:
        now = get_task(brain, task)
        assert now is not None
        if now.status is TaskStatus.ASKING and now.answer is None and say is not None:
            with brain.run(ACT_SKILL, dry_run=False) as run:
                if say == "stop":
                    stop_task(brain, run, task, now=NOW)
                else:
                    answer_task(brain, run, task, now.steps, yes=say == "yes")

    closed = desk.closed
    job = ActJob(
        config,
        open_model=lambda _: client,
        desk=desk,
        clock=lambda: NOW + timedelta(seconds=late),
        sleep=owner,
    )
    event = [e for e in events(brain) if e.kind == EventKind.DO_TASK][-1]
    with brain.run(job.skill, dry_run=False) as run:
        job(brain, run, [event], earlier=[])
    found = get_task(brain, task)
    assert found is not None
    assert found.doing is None
    assert desk.closed == closed + (late == 0)
    return found.status, ollama


def test_it_works_through_the_steps_and_keeps_nothing_it_saw(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    desk = FakeDesk()
    fill = step("type", "Bed name", 1, "north corner")
    status, ollama = do(world, desk, [GO_TO, fill, press("Reminders", 1), DONE])
    assert status is TaskStatus.FINISHED
    # The words are typed as the owner wrote them.
    assert desk.did == [(7, FILL, "Bed name", "North corner"), (7, PRESS, "Reminders", "")]
    assert "pressed" in ollama.chats[-2]["messages"][-1]["content"]
    kept = "".join(brain.conn.iterdump())
    traces = [p for p in (config.paths.data_dir / "traces").rglob("*") if p.is_file()]
    assert traces
    kept_too = "".join(p.read_text(encoding="utf-8") for p in traces)
    for seen in ("Send to everyone", "Garden planner", "Bed name"):
        assert seen not in kept
        assert seen not in kept_too
    assert "North corner" not in kept_too
    log = " ".join(r[0] for r in brain.conn.execute("SELECT data FROM raw_log"))
    assert "North corner" not in log


@pytest.mark.parametrize(
    ("say", "ended", "pressed"),
    [
        ("yes", TaskStatus.FINISHED, 1),
        ("no", TaskStatus.STOPPED, 0),
        ("stop", TaskStatus.STOPPED, 0),
        (None, TaskStatus.STOPPED, 0),
    ],
)
def test_a_careful_step_waits_for_the_owner(
    world: tuple[Brain, AppConfig], say: str | None, ended: TaskStatus, pressed: int
) -> None:
    desk = FakeDesk()
    status, _ = do(
        world, desk, [GO_TO, press("Send to everyone"), DONE], say=say, goal="Send it to everyone"
    )
    assert (status, len(desk.did)) == (ended, pressed)


def test_replacing_text_says_so_and_waits(
    world: tuple[Brain, AppConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[TaskStatus, str]] = []

    def tell(*args: Any, **kwargs: Any) -> None:
        told.append((args[3], args[4]))
        progress(*args, **kwargs)

    monkeypatch.setattr("hugo.act.job.progress", tell)
    desk = FakeDesk(shows={7: Inside((), False, (replace(NAME, state="has text"),))})
    fill = step("type", "Bed name", 1, "North corner")
    assert do(world, desk, [GO_TO, fill], say="no")[0] is TaskStatus.STOPPED
    assert desk.did == []
    assert told[-1] == (
        TaskStatus.ASKING,
        'Replace everything in "Bed name" with "North corner" in Garden planner',
    )


def test_a_dialog_that_deletes_waits_even_when_its_button_says_ok(
    world: tuple[Brain, AppConfig],
) -> None:
    desk = FakeDesk(windows=[Top(PLAN, 0, False), Top(ASK, 7, False)])
    ok = Control("OK", "Button", (110, 110, 190, 130), "press", "", (42, 9))
    desk.shows[8] = Inside((), False, (ok,), ("This will delete the plan.",))
    status, _ = do(world, desk, [GO_TO, press("OK"), press("OK")], say="no", retries=1)
    assert (status, desk.did) == (TaskStatus.STOPPED, [])


def test_the_model_can_only_type_the_owners_words_and_use_what_is_there(
    world: tuple[Brain, AppConfig],
) -> None:
    bad = [
        step("type", "Bed name", 1, "my password"),
        step("type", "Reminders", 2, "North corner"),
        press("Bed name", 1),
        press("Water", 2),
        step("digits", text="12"),
        step("open", text="Windows PowerShell"),
        step("open", text="evil.example.com"),
        step("window", number=2),
    ]
    # "open Discord" while it is open: the owner still wants to see it.
    assert do(world, FakeDesk(), [DONE])[0] is TaskStatus.STUCK
    for answer in bad:
        desk = FakeDesk()
        assert do(world, desk, [GO_TO, answer])[0] is TaskStatus.STUCK
        assert (desk.did, desk.opened) == ([], [])


@pytest.mark.parametrize(
    "shown",
    [
        Inside((), True, (REMIND,)),
        Inside(("https://www.chase.com/x",), False, (REMIND,)),
        Inside(("http://127.0.0.1:8765/decisions",), False, (REMIND,)),
    ],
)
def test_a_window_hugo_may_not_use_ends_the_task_before_the_model_sees_it(
    world: tuple[Brain, AppConfig], shown: Inside
) -> None:
    seen = replace(shown, controls=(replace(REMIND, name="Water the tulips"),))
    desk = FakeDesk(shows={7: seen})
    status, ollama = do(world, desk, [GO_TO])
    assert (status, desk.did) == (TaskStatus.BLOCKED, [])
    assert "Water the tulips" not in json.dumps(ollama.chats)


def test_a_blocked_window_is_never_offered(world: tuple[Brain, AppConfig]) -> None:
    mail = Window(9, "olk", "Letters from Sam", PLAN.box)
    desk = FakeDesk(windows=[Top(mail, 0, False), Top(PLAN, 0, True)])
    status, ollama = do(world, desk, [GO_TO, DONE])
    assert status is TaskStatus.FINISHED
    assert set(desk.shown) == {7}  # brought back from the taskbar
    assert "Letters from Sam" not in json.dumps(ollama.chats)


def test_it_opens_a_program_and_works_in_its_window(world: tuple[Brain, AppConfig]) -> None:
    calc = Window(20, "ApplicationFrameHost", "Calculator", PLAN.box)
    desk = FakeDesk(windows=[], comes=Top(calc, 0, False))
    desk.shows[20] = Inside((), False, (control("Seven", 1),))
    ask = step("open", text="calculator")
    status, _ = do(world, desk, [ask, press("Seven"), step("scroll"), DONE], goal="Press seven")
    assert status is TaskStatus.FINISHED
    assert desk.opened == [("calc!App", False)]
    assert desk.did == [(20, PRESS, "Seven", ""), (20, SCROLL, "", "")]


def test_code_enters_a_number_of_the_goal_digit_by_digit(world: tuple[Brain, AppConfig]) -> None:
    keys = (control("Zero", 1), control("One", 2), control("Two", 3))
    desk = FakeDesk(shows={7: Inside((), False, keys)})
    status, _ = do(world, desk, [GO_TO, step("digits", text="1,000"), DONE], goal="Add 1,000 to 2")
    assert status is TaskStatus.FINISHED
    assert [name for _, _, name, _ in desk.did] == ["One", "Zero", "Zero", "Zero"]
    for number in ("100", "20", "3"):  # not a whole number of the goal, or no button for it
        other = FakeDesk(shows=desk.shows)
        ended, _ = do(world, other, [GO_TO, step("digits", text=number)], goal="Add 1,000 and 3")
        assert (ended, other.did) == (TaskStatus.STUCK, [])


def test_the_number_tells_two_controls_of_one_name_apart(world: tuple[Brain, AppConfig]) -> None:
    twins = (control("Water", 1), control("Water", 2), REMIND)
    twins = (replace(twins[0], id=(42, 50)), replace(twins[1], id=(42, 51)), REMIND)
    desk = FakeDesk(shows={7: Inside((), False, twins)})
    assert do(world, desk, [GO_TO, press("Water", 3)])[0] is TaskStatus.STUCK
    assert desk.did == []
    assert do(world, desk, [GO_TO, press("Water", 2), DONE])[0] is TaskStatus.FINISHED


def test_a_task_is_never_late_never_twice_and_never_endless(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, _ = world
    desk = FakeDesk()
    assert do(world, desk, [], late=LATE_S + 1)[0] is TaskStatus.FAILED
    assert do(world, desk, [{"error": "stopped"}])[0] is TaskStatus.FAILED
    assert desk.did == []
    assert do(world, desk, [GO_TO] + [press("Reminders")] * (SAME + 1))[0] is TaskStatus.STUCK
    assert len(desk.did) == SAME
    # A worker died in the middle of one: the next worker ends it and presses nothing.
    with brain.run(ACT_SKILL, dry_run=False) as run:
        task = add_task(brain, run, GOAL, now=NOW)
        progress(brain, run, task, TaskStatus.WORKING, "Press", steps=1)
        event = [e for e in events(brain) if e.kind == EventKind.DO_TASK][-1]
        job = ActJob(world[1], open_model=lambda _: pytest.fail("asked the model"), desk=desk)
        job(brain, run, [event], earlier=["r1"])
    found = get_task(brain, task)
    assert found is not None
    assert found.status is TaskStatus.FAILED
    assert len(desk.did) == SAME


def test_one_task_at_a_time_and_an_answer_is_only_for_the_step_shown(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, _ = world
    with brain.run(ACT_SKILL, dry_run=False) as run:
        task = add_task(brain, run, GOAL, now=NOW)
        with pytest.raises(TaskOpenError):
            add_task(brain, run, "another", now=NOW)
        progress(brain, run, task, TaskStatus.ASKING, "Press", steps=4)
        answer_task(brain, run, task, 3, yes=True)
        found = get_task(brain, task)
        assert found is not None
        assert found.answer is None
        with pytest.raises(PointError):
            add_task(brain, run, "x" * 501, now=NOW)


@pytest.mark.parametrize(
    ("process", "title"),
    [
        ("WindowsTerminal", "Ubuntu"),
        ("explorer", "Downloads"),
        ("SecHealthUI", "x"),
        ("ApplicationFrameHost", "Windows Security"),
        ("claude", "x"),
        ("Bitwarden", "x"),
        ("chrome", "Home - The Hub"),
    ],
)
def test_programs_hugo_never_uses(process: str, title: str) -> None:
    assert not may_use(Window(1, process, title, PLAN.box))


def test_programs_and_sites_hugo_may_open() -> None:
    assert may_open("Calculator")
    assert may_open("Settings")
    for name in ("Command Prompt", "Registry Editor", "Ubuntu", "Outlook", "Task Manager"):
        assert not may_open(name)
    assert site_address("example.com/hats", board_port=8765) == "https://example.com/hats"
    for text in (
        "chase.com",
        "mail.google.com",
        "http://127.0.0.1:8765",
        "file:///c:/x",
        "a b.com",
    ):
        assert site_address(text, board_port=8765) is None


def test_what_waits_for_a_yes() -> None:
    web = replace(PLAN, process="msedge")
    for name in (
        "Send",
        "Place order",
        "Delete",
        "Save as",
        "Yes",
        "Don't save",
        "Sign out",
        "OK",
        "Wi-Fi",
    ):
        assert needs_yes(PLAN, control(name, 1), dialog=None), name
    for name in ("Seven", "Equals", "Dark theme", "View", "Cancel"):
        assert not needs_yes(PLAN, control(name, 1), dialog=None), name
    assert needs_yes(web, control("Get it now", 1), dialog=None)
    assert not needs_yes(web, control("Search", 1), dialog=None)
    assert not needs_yes(web, control("Hats", 1, "Hyperlink"), dialog=None)
    assert not needs_yes(PLAN, control("OK", 1), dialog=("Options",))
    full = control("Notes", 1, "Edit", "type", "has text")
    assert needs_yes(PLAN, full, dialog=None)  # filling it replaces what is there


def test_the_scripts_use_no_mouse_no_keys_and_no_focus() -> None:
    made = script("act", package="hugo.act", HANDLE=5, WHAT=2, ID=[42, 7], NAME=[65], TEXT=[39, 59])
    assert not re.search(r"\b(?:HANDLE|WHAT|ID|NAME|TEXT)\b", made.split("Add-Type -Assembly")[1])
    assert "@(39,59)" in made
    with pytest.raises(ValueError, match="invalid literal"):
        script("act", package="hugo.act", TEXT=["1; calc"])  # type: ignore[list-item]
    code = "".join(
        p.read_text(encoding="utf-8") for p in files("hugo.act").iterdir() if p.is_file()
    )
    for acts in (
        "SendInput", "mouse_event", "keybd_event", "SetCursorPos", "SendKeys", "PostMessage",
        "SendMessage", "SetForegroundWindow", "SetFocus", "Set-Content", "Out-File",
        "Invoke-Expression", "hugo.mail", "hugo.runtime.actions",
    ):  # fmt: skip
        assert acts not in code


def test_the_skills_load() -> None:
    assert load_skill(REPO / "skills", ACT_SKILL).output_schema["required"][1] == "action"
    assert load_skill(REPO / "skills", CHECK_SKILL).output_schema["required"] == ["found", "answer"]


STIR = control("Stir", 6)
PLANNED = [later("press", "Stir"), later("press", "Water")]


def plant(*more: Control) -> FakeDesk:
    controls = (REMIND, STIR, control("Water", 4), control("Light", 5), *more)
    return FakeDesk(shows={7: Inside((), False, controls)})


def names(desk: FakeDesk) -> list[str]:
    return [name for _, _, name, _ in desk.did]


def test_a_plan_runs_without_asking_the_model_again(world: tuple[Brain, AppConfig]) -> None:
    desk = plant()
    plan = press("Light", then=[*PLANNED, later("done")])
    status, ollama = do(world, desk, [GO_TO, plan, checked("done")], end=None)
    assert status is TaskStatus.FINISHED
    assert names(desk) == ["Light", "Stir", "Water"]
    assert len(ollama.chats) == 3


@pytest.mark.parametrize(("say", "pressed"), [("yes", 2), ("no", 1), (None, 1)])
def test_a_careful_step_in_a_plan_waits_for_the_owner_too(
    world: tuple[Brain, AppConfig], say: str | None, pressed: int
) -> None:
    desk = plant(SEND)
    plan = press("Light", then=[later("press", "Send to everyone")])
    status, _ = do(world, desk, [GO_TO, plan, DONE], say=say, goal="Light it and send it")
    assert status is (TaskStatus.FINISHED if say == "yes" else TaskStatus.STOPPED)
    assert len(desk.did) == pressed


@pytest.mark.parametrize("what", ["dialog", "title", "control", "state", "refused", "opens"])
def test_a_plan_is_dropped_when_the_window_is_not_as_the_model_saw_it(
    world: tuple[Brain, AppConfig], what: str
) -> None:
    class Turns(FakeDesk):
        def act(self, *args: Any, **kwargs: Any) -> bool:
            worked = super().act(*args, **kwargs)
            if what == "dialog":
                self.windows.append(Top(ASK, 7, False))
                self.shows[8] = Inside((), False, (control("Stir", 9),))
            elif what == "title":
                self.windows = [Top(replace(PLAN, title="Another plan"), 0, False)]
            elif what == "control":  # another control of that name
                other = control("Stir", 9)
                self.shows[7] = Inside((), False, (other,), ("new",))
            elif what == "state":
                self.shows[7] = Inside((), False, (replace(STIR, state="chosen"),), ("new",))
            return worked and what != "refused"

    desk = Turns(shows=plant().shows)
    if what == "opens":  # the plan was made without seeing what is in it
        shut = control("Light", 5, "ComboBox", state="closed")
        desk.shows[7] = Inside((), False, (*desk.shows[7].controls[:3], shut))
    plan = press("Light", then=PLANNED)
    status, ollama = do(world, desk, [GO_TO, plan, step("stuck")])
    assert (status, names(desk)) == (TaskStatus.STUCK, ["Light"])
    assert len(ollama.chats) == 3


def test_a_plan_ends_at_a_scroll(world: tuple[Brain, AppConfig]) -> None:
    desk = plant()
    status, ollama = do(world, desk, [GO_TO, step("scroll", then=PLANNED), step("stuck")])
    assert (status, len(desk.did), len(ollama.chats)) == (TaskStatus.STUCK, 1, 3)


def test_a_switch_is_never_pressed_from_a_plan(world: tuple[Brain, AppConfig]) -> None:
    """It may be right already: gemma4 planned to press Reminders, which were on."""
    desk = plant()
    plan = press("Light", then=[later("press", "Reminders")])
    status, _ = do(world, desk, [GO_TO, plan, step("stuck")])
    assert (status, names(desk)) == (TaskStatus.STUCK, ["Light"])


def test_a_careful_button_the_goal_does_not_name_is_thought_over_once(
    world: tuple[Brain, AppConfig],
) -> None:
    send, light = press("Send to everyone"), press("Light")
    # A plan that holds it is dropped, and the first pick of it is sent back, not shown.
    desk = plant(SEND)
    plan = press("Light", then=[later("press", "Send to everyone")])
    status, ollama = do(world, desk, [GO_TO, plan, send, light, DONE], retries=1)
    assert "Send to everyone" not in "".join(world[0].conn.iterdump())
    assert (status, names(desk)) == (TaskStatus.FINISHED, ["Light", "Light"])
    assert "does not ask for" in json.dumps(ollama.chats[3])
    # Picked again, it waits for the owner's yes, as ever.
    desk = plant(SEND)
    status, _ = do(world, desk, [GO_TO, send, send], retries=1, say="no")
    assert (status, names(desk)) == (TaskStatus.STOPPED, [])


def test_a_press_that_shows_nothing_new_is_not_called_in_question(
    world: tuple[Brain, AppConfig],
) -> None:
    """Told that it "saw no change", gemma4 pressed the same button until it was stopped."""
    desk = plant()
    status, ollama = do(world, desk, [GO_TO, press("Light"), DONE])
    assert (status, names(desk)) == (TaskStatus.FINISHED, ["Light"])
    asked = ollama.chats[2]["messages"][-1]["content"]
    assert json.dumps('pressed "Light"') in asked


def test_a_plan_is_checked_like_any_step(world: tuple[Brain, AppConfig]) -> None:
    for bad in (
        later("type", "Bed name", "my password"),
        later("press", "Bed name"),
        later("press", "Grid"),  # never on the screen
        later("digits", text="12"),
    ):
        desk = plant(NAME)
        status, _ = do(world, desk, [GO_TO, press("Light", then=[bad]), step("stuck")])
        assert (status, names(desk)) == (TaskStatus.STUCK, ["Light"])


def test_the_owners_stop_ends_a_plan(world: tuple[Brain, AppConfig]) -> None:
    brain, _ = world

    class Stopped(FakeDesk):
        def act(self, *args: Any, **kwargs: Any) -> bool:
            with brain.run(ACT_SKILL, dry_run=False) as run:
                stop_task(brain, run, 1, now=NOW)
            return super().act(*args, **kwargs)

    desk = Stopped(shows=plant().shows)
    status, _ = do(world, desk, [GO_TO, press("Light", then=PLANNED)])
    assert (status, names(desk)) == (TaskStatus.STOPPED, ["Light"])


def test_it_is_finished_only_when_the_window_does_not_say_otherwise(
    world: tuple[Brain, AppConfig],
) -> None:
    no = checked("not_done")
    desk = plant()
    answers = [GO_TO, DONE, no, press("Reminders"), DONE, checked("done")]
    status, ollama = do(world, desk, answers, end=None)
    assert (status, names(desk)) == (TaskStatus.FINISHED, ["Reminders"])
    assert "looked again" in ollama.chats[3]["messages"][-1]["content"]
    assert do(world, plant(), [GO_TO, DONE, no, DONE, no], end=None)[0] is TaskStatus.STUCK
    # A picture or a tune shows no words: the model's own done counts, a planned one does not.
    unsure = checked("cannot_tell")
    assert do(world, plant(), [GO_TO, DONE, unsure], end=None)[0] is TaskStatus.FINISHED
    ahead = press("Light", then=[later("done")])
    answers = [GO_TO, ahead, unsure, step("stuck")]
    assert do(world, plant(), answers, end=None)[0] is TaskStatus.STUCK


def test_the_text_of_a_window_reaches_only_the_look_at_the_end(
    world: tuple[Brain, AppConfig],
) -> None:
    _, config = world
    desk = FakeDesk(shows={7: Inside((), False, (REMIND,), ("Dear   gnome",))})
    said = {**checked("not_done"), "found": "Dear gnome"}  # and what it found goes nowhere
    status, ollama = do(world, desk, [GO_TO, DONE, said, step("stuck")], end=None)
    assert status is TaskStatus.STUCK
    assert ["Dear gnome" in json.dumps(c) for c in ollama.chats] == [False, False, True, False]
    kept = "".join(world[0].conn.iterdump())
    for path in config.paths.data_dir.rglob("*"):
        kept += path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else ""
    assert "Dear gnome" not in kept


def test_the_tasks_migration_keeps_every_event(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    migrate(conn, target=21)
    conn.execute(
        "INSERT INTO events (source, source_id, kind, status, created_at, not_before, "
        "updated_at) VALUES ('owner', 'point:1', 'point_screen', 'pending', 'x', 'x', 'x')"
    )
    before = conn.execute("SELECT * FROM events").fetchall()
    assert migrate(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT * FROM events").fetchall() == before


def test_the_page_asks_shows_the_step_and_takes_the_answer(board: Board) -> None:  # noqa: F811
    board.sign_in()
    assert 'href="/do"' in board.request("GET", "/ask")[2]
    status, headers, _ = board.post("/do", goal="<b>tidy</b> my plan")
    assert (status, headers["Location"]) == (303, "/do")
    page = board.request("GET", "/do")[2]
    assert "&lt;b&gt;tidy&lt;/b&gt; my plan" in page
    assert 'http-equiv="refresh"' in page
    assert 'name="goal"' not in page  # one task at a time
    board.post("/do", goal="another")
    assert "still on another task" in board.request("GET", "/do")[2]
    with sqlite3.connect(board.db) as conn:
        conn.execute("UPDATE tasks SET status = 'asking', doing = 'Press \"<i>Send\"', steps = 2")
    page = board.request("GET", "/do")[2]
    assert "Press &quot;&lt;i&gt;Send&quot;" in page
    assert board.request("POST", "/do/answer", {"task": "1", "say": "yes", "csrf": "x"})[0] == 403
    board.post("/do/answer", task="1", step="2", say="yes")
    assert [tuple(r) for r in board.query("SELECT answer, stop FROM tasks")] == [("yes", 0)]
    board.post("/do/stop", task="1")
    assert [tuple(r) for r in board.query("SELECT stop FROM tasks")] == [(1,)]


def test_the_hub_sees_the_window_and_the_pointer_in_memory_only(
    world: tuple[Brain, AppConfig], tmp_path: Path
) -> None:
    _, config = world
    view = View(config.paths.state_db)
    desk = FakeDesk()
    assert do(world, desk, [GO_TO, press("Reminders"), DONE])[0] is TaskStatus.FINISHED
    assert desk.shots == [(7,)] * 3  # none before a window is chosen; one more at the end
    assert view.picture(1) == b"picture 3"
    # Reminders is at 10 to 90 by 20 to 28, in a window of 1000 by 800.
    assert view.live(1) == {"frame": 3, "clicks": 1, "x": 50, "y": 30}
    for path in (tmp_path / "memory").rglob("*.*"):
        assert path.stat().st_mode & 0o077 == 0
    assert not [p for p in config.paths.data_dir.rglob("*") if p.suffix in {".jpg", ".png"}]


def test_a_dialog_is_drawn_over_its_window(world: tuple[Brain, AppConfig]) -> None:
    desk = FakeDesk(windows=[Top(ASK, 7, False), Top(PLAN, 0, False)])
    desk.shows[8] = Inside((), False, (REMIND,))
    do(world, desk, [GO_TO, DONE])
    assert desk.shots[-1] == (7, 8)


@pytest.mark.parametrize("why", ["password", "bank", "mail dialog"])
def test_a_refused_window_is_never_photographed(world: tuple[Brain, AppConfig], why: str) -> None:
    desk = FakeDesk()
    if why == "mail dialog":
        desk.windows.append(Top(Window(8, "planner", "Inbox", ASK.box), 7, False))
    elif why == "bank":
        desk.shows[7] = Inside(("https://www.chase.com/",), False, ())
    else:
        desk.shows[7] = Inside((), True, ())
    assert do(world, desk, [GO_TO])[0] is TaskStatus.BLOCKED
    assert desk.shots == []


def test_pictures_are_dropped_when_the_window_changed_or_became_refused(
    world: tuple[Brain, AppConfig],
) -> None:
    view = View(world[1].paths.state_db)
    do(world, FakeDesk(title_then="Another page"), [GO_TO, DONE])
    assert view.picture(1) is None

    class Turns(FakeDesk):
        def act(self, *args: Any, **kwargs: Any) -> bool:
            self.shows = {7: Inside((), True, ())}  # the press led to a password
            return True

    desk = Turns()
    assert do(world, desk, [GO_TO, press("Reminders")])[0] is TaskStatus.BLOCKED
    assert desk.shots == [(7,)]
    assert view.picture(2) is None


def test_a_window_that_is_closed_leaves_no_picture(world: tuple[Brain, AppConfig]) -> None:
    class Closes(FakeDesk):
        def act(self, *args: Any, **kwargs: Any) -> bool:
            self.windows = []
            return True

    desk = Closes()
    assert do(world, desk, [GO_TO, press("Reminders"), DONE])[0] is TaskStatus.FINISHED
    assert not View(world[1].paths.state_db).has(1)


def test_only_the_newest_pictures_are_kept(world: tuple[Brain, AppConfig]) -> None:
    view = View(world[1].paths.state_db)
    for n in range(1, KEEP + 3):
        view.save(n, "jpg", b"x")
        view.save(n, "json", b'{"frame": 1}')
    assert [n for n in range(1, KEEP + 3) if view.has(n)] == list(range(3, KEEP + 3))


def test_it_goes_on_in_the_next_window_of_a_program_that_starts_small(
    world: tuple[Brain, AppConfig],
) -> None:
    small = Window(30, "Discord", "Discord Updater", PLAN.box)
    big = Window(31, "Discord", "Friends - Discord", PLAN.box)

    class Starts(FakeDesk):
        def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
            self.windows = [Top(big, 0, False)]
            return Inside((), False, ())

    desk = Starts(windows=[], comes=Top(small, 0, False), programs=[("Discord", "d")])
    assert do(world, desk, [step("open", text="Discord"), DONE], goal="open Discord")[0] is (
        TaskStatus.FINISHED
    )
    assert desk.shots[-1] == (31,)


def test_what_the_owner_types_is_a_task_only_when_it_starts_with_doing() -> None:
    for text in (
        "open discord",
        "Hey Hugo, can you please open Spotify and press play?",
        "ok now click Settings",
        "In Paint, click Brushes",
        "launch calculator and work out 12 times 7",
        "use the calculator to add 3 and 4",
        "turn on dark mode in Clock",
    ):
        assert wants_doing(text), text
    for text in (
        "What needs me today?",
        "how many job applications are open?",
        "Show my latest email",
        "open my latest email",
        "Delete all the spam for me",
        "reply to Sam",
        "Which emails did you click through?",
        "open",
        "Hi Hugo",
    ):
        assert not wants_doing(text), text


def test_a_task_typed_in_the_chat_shows_there_and_takes_its_answers(
    board: Board,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "memory"))
    assert board.request("GET", "/do/picture?task=1")[0] == 401
    assert board.request("GET", "/do/live?task=1")[0] == 401
    board.sign_in()
    status, headers, _ = board.post("/ask", text="Open <b>Discord</b>")
    assert status == 303
    chat = headers["Location"]
    kinds = [r[0] for r in board.query("SELECT kind FROM events ORDER BY id DESC LIMIT 1")]
    assert kinds == ["do_task"]
    page = board.request("GET", chat)[2]
    assert "Open &lt;b&gt;Discord&lt;/b&gt;" in page
    assert 'data-state="open"' in page
    assert "Starting on your PC" in page
    board.post("/ask", text="open Paint")
    assert "still on another task" in board.request("GET", "/ask")[2]
    with sqlite3.connect(board.db) as conn:
        conn.execute("UPDATE tasks SET status = 'asking', doing = 'Press \"<i>Send\"', steps = 2")
    view = View(board.db)
    view.save(1, "jpg", b"a picture")
    view.save(1, "json", b'{"frame": 4, "clicks": 1, "x": 10, "y": 20}')
    page = board.request("GET", chat)[2]
    assert "May I do this?" in page
    assert "Press &quot;&lt;i&gt;Send&quot;" in page
    assert board.request("GET", "/do/picture?task=1")[::2] == (200, "a picture")
    live = json.loads(board.request("GET", "/do/live?task=1")[2])
    assert (live["state"], live["frame"], live["x"]) == ("asking-2", 4, 10)
    asked = chat.rpartition("=")[2]
    back = board.post("/do/answer", task="1", step="2", say="yes", q=asked)[1]["Location"]
    assert back == chat
    assert [r[0] for r in board.query("SELECT answer FROM tasks")] == ["yes"]
    board.post("/ask", text="stop!")
    assert [r[0] for r in board.query("SELECT stop FROM tasks")] == [1]
    with sqlite3.connect(board.db) as conn:
        conn.execute(
            "UPDATE tasks SET status = 'finished', doing = NULL, answer = NULL, "
            "done_at = '2026-12-16T09:16:00Z'"
        )
    page = board.request("GET", chat)[2]
    assert "I think that&#x27;s done, in 2 steps. This is how the window looks now." in page
    assert "Send" not in page.partition('id="strip"')[2].partition("composer")[0]
    assert "/do/picture?task=1" in board.request("GET", f"{chat}&all=1")[2]


def test_what_follows_a_task_goes_on_with_it(board: Board) -> None:  # noqa: F811
    board.sign_in()
    chat = board.post("/ask", text="open calculator")[1]["Location"]
    with sqlite3.connect(board.db) as conn:
        conn.execute("UPDATE tasks SET status = 'finished', done_at = '2026-12-16T09:16:00Z'")
    board.post("/ask", text="workout 12 time 7", conversation="1")
    made = [(r[0], json.loads(r[1])) for r in board.query("SELECT kind, payload FROM events")]
    assert chat
    assert made[-2:] == [("do_task", {"task": 1}), ("do_task", {"task": 2, "after": 1})]


def test_only_what_goes_on_with_a_task_does() -> None:
    for text in (
        "workout 12 time 7",
        "work out 12 times 7",
        "what's 12 x 7?",
        "now add 5",
        "plus 5",
        "and then do 8 times 9",
        "do the same with 9 times 9",
        "press Clear",
        "ok now type North corner",
    ):
        assert goes_on(text), text
    for text in (
        "What needs me today?",
        "What about Roth?",
        "do I have any interviews?",
        "How is my portfolio doing?",
        "Send my latest email to Sam",
        "Any headlines from 12/30?",
        "Show my job applications by stage",
        "thanks",
        "open Paint",
    ):
        assert not goes_on(text), text


@pytest.mark.parametrize("why", ["question", "new topic", "old", "new chat", "between"])
def test_anything_else_after_a_task_is_a_question(
    board: Board,  # noqa: F811
    why: str,
) -> None:
    board.sign_in()
    board.post("/ask", text="open calculator")
    with sqlite3.connect(board.db) as conn:
        conn.execute("UPDATE tasks SET status = 'finished', done_at = '2026-12-16T09:16:00Z'")
        if why == "old":
            conn.execute("UPDATE questions SET created_at = '2026-01-01T00:00:00Z'")
    if why == "new chat":
        board.post("/ask/new")
    if why == "between":
        board.post("/ask", text="What needs me today?")
    text = {"question": "What needs me today?", "new topic": "How is my portfolio doing?"}
    board.post("/ask", text=text.get(why, "work out 12 times 7"))
    kinds = [r[0] for r in board.query("SELECT kind FROM events ORDER BY id")]
    assert kinds[-1] == "ask_question"
    assert kinds.count("do_task") == 1


@pytest.mark.parametrize("still", ["there", "reused", "worker restarted"])
def test_a_task_that_goes_on_starts_in_the_window_of_the_last_one(
    world: tuple[Brain, AppConfig], still: str
) -> None:
    brain, config = world
    desk = plant()
    ollama = FakeOllama(
        answers=[
            json.dumps(a)
            for a in (GO_TO, press("Light"), DONE, checked("done"), press("Water"), step("stuck"))
        ]
    )
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=0,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(config.paths.data_dir / "traces"),
    )

    def job() -> ActJob:
        return ActJob(
            config, open_model=lambda _: client, desk=desk, clock=lambda: NOW, sleep=lambda _: None
        )

    worker = job()
    with brain.run(ACT_SKILL, dry_run=False) as run:
        first = add_task(brain, run, "press the light", now=NOW)
        worker(brain, run, [events(brain)[-1]], earlier=[])
        add_task(brain, run, "now water it", now=NOW, after=first)
        if still == "reused":  # the number now belongs to a window of another program
            desk.windows = [Top(replace(PLAN, process="paint"), 0, False)]
        event = [e for e in events(brain) if e.kind == EventKind.DO_TASK][-1]
        (job() if still == "worker restarted" else worker)(brain, run, [event], earlier=[])
    asked = ollama.chats[4]["messages"][-1]["content"]
    assert '"earlier_goal"' in asked
    assert "press the light" in asked
    # Otherwise the model has to choose the window first, so a press there is refused.
    assert names(desk) == (["Light", "Water"] if still == "there" else ["Light"])


def test_what_closes_a_window_and_what_asks_about_a_task() -> None:
    assert closing("Close calculator") == "calculator"
    assert closing("ok hugo, can you close the Paint window please") == "paint"
    assert closing("close it") == ""
    for goal in ("close Calculator and open Paint", "open Calculator", "work out 12 times 7"):
        assert closing(goal) is None, goal
    for text in ("Did you close it", "is it closed?", "did you do it?", "so, is it done yet?"):
        assert asks_after(text, "close calculator"), text
    for text in (
        "did you get my mail?",
        "Is the worker running?",
        "did you open it?",
        "have I had any interviews?",
        "close it",
        "is",
    ):
        assert not asks_after(text, "close calculator"), text


def closing_desk(*, closes: bool) -> FakeDesk:
    """A desk with a second window, whose Close button works or does nothing."""

    class Closing(FakeDesk):
        def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
            if closes:
                self.windows = [t for t in self.windows if t.window != window]
            return super().act(window, what, control, text)

    other = Window(9, "chrome", "Planner tips", PLAN.box)
    desk = Closing(windows=[Top(PLAN, 0, False), Top(other, 0, False)])
    desk.shows[7] = Inside((), False, (control("Close Garden planner", 1),))
    return desk


def test_closing_is_done_only_when_the_window_is_gone(world: tuple[Brain, AppConfig]) -> None:
    close, goal = press("Close Garden planner"), "close garden planner"
    # The fault: it only went to the window and said done. Now code sees the window, not the model.
    desk = closing_desk(closes=True)
    answers = [GO_TO, DONE, close]
    status, ollama = do(world, desk, answers, goal=goal, end=None, say="yes", retries=1)
    assert (status, len(desk.did)) == (TaskStatus.FINISHED, 1)
    assert "still open" in json.dumps(ollama.chats[2])
    status, _ = do(world, closing_desk(closes=True), [GO_TO, DONE], goal=goal, end=None)
    assert status is TaskStatus.STUCK
    status, _ = do(world, closing_desk(closes=False), [GO_TO, close, DONE, DONE], goal=goal,
                   end=None, say="yes")  # fmt: skip
    assert status is TaskStatus.STUCK
    desk = closing_desk(closes=True)
    status, _ = do(world, desk, [GO_TO, close], goal=goal, end=None, say="yes")
    assert (status, len(desk.did)) == (TaskStatus.FINISHED, 1)
    # Closing still waits for the owner's yes.
    desk = closing_desk(closes=True)
    assert do(world, desk, [GO_TO, close], goal=goal, say="no")[0] is TaskStatus.STOPPED
    assert desk.did == []


@pytest.mark.parametrize(
    ("then", "ended", "says"),
    [
        ("closed", TaskStatus.FINISHED, "Yes."),
        ("open", TaskStatus.STUCK, "No."),
        ("worker restarted", TaskStatus.FAILED, "I can't tell"),
    ],
)
def test_did_you_close_it_looks_and_presses_nothing(
    world: tuple[Brain, AppConfig], then: str, ended: TaskStatus, says: str
) -> None:
    brain, config = world
    desk = closing_desk(closes=False)
    ollama = FakeOllama(answers=[json.dumps(a) for a in (GO_TO, step("stuck"))])
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=0,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(config.paths.data_dir / "traces"),
    )

    def job() -> ActJob:
        return ActJob(
            config, open_model=lambda _: client, desk=desk, clock=lambda: NOW, sleep=lambda _: None
        )

    worker = job()
    with brain.run(ACT_SKILL, dry_run=False) as run:
        last = add_task(brain, run, "close garden planner", now=NOW)
        worker(brain, run, [events(brain)[-1]], earlier=[])
        if then == "closed":
            desk.windows = desk.windows[1:]
        for text in ("Did you close it", "is it closed now?"):  # and asked once more
            last = add_task(brain, run, text, now=NOW, after=last)
            event = [e for e in events(brain) if e.kind == EventKind.DO_TASK][-1]
            (job() if then == "worker restarted" else worker)(brain, run, [event], earlier=[])
            found = get_task(brain, last)
            assert found is not None
            assert found.status is ended
            assert says in task_says(Doing(found, picture=False))
    assert desk.did == []
    assert len(ollama.chats) == 2  # code looked; the model was not asked again


def test_a_question_about_the_last_task_is_no_question_about_the_owners_data(
    board: Board,  # noqa: F811
) -> None:
    board.sign_in()
    board.post("/ask", text="close calculator")
    with sqlite3.connect(board.db) as conn:
        conn.execute("UPDATE tasks SET status = 'finished', done_at = '2026-12-16T09:16:00Z'")
    board.post("/ask", text="Did you close it")
    kind, payload = board.query("SELECT kind, payload FROM events ORDER BY id")[-1]
    assert (kind, json.loads(payload)) == ("do_task", {"task": 2, "after": 1})
