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

from hugo.act.job import LATE_S, SAME, ActJob
from hugo.act.policy import may_open, may_use, needs_yes, site_address
from hugo.act.store import (
    ACT_SKILL,
    TaskOpenError,
    TaskStatus,
    add_task,
    answer_task,
    get_task,
    progress,
    stop_task,
)
from hugo.act.windows import FILL, PRESS, SCROLL, Top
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


def step(action: str, name: str = "", number: int = 0, text: str = "") -> dict[str, Any]:
    return {"left": "", "action": action, "name": name, "number": number, "text": text}


def press(name: str, number: int = 0) -> dict[str, Any]:
    return step("press", name, number)


GO_TO = step("window", number=1)
DONE = step("done")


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

    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
        self.did.append((window.handle, what, control.name if control else "", text))
        return True


@pytest.fixture
def world(config: AppConfig) -> Iterator[tuple[Brain, AppConfig]]:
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
) -> tuple[TaskStatus, FakeOllama]:
    """Run one task. While a step waits, the owner says `say`: yes, no, stop, or nothing."""
    brain, config = world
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
    assert "pressed" in ollama.chats[-1]["messages"][-1]["content"]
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
    status, _ = do(world, desk, [GO_TO, press("Send to everyone"), DONE], say=say)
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
    status, _ = do(world, desk, [GO_TO, press("OK")], say="no")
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
    assert desk.shown == [7]  # brought back from the taskbar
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


def test_the_skill_loads() -> None:
    assert load_skill(REPO / "skills", ACT_SKILL).output_schema["required"][1] == "action"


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
