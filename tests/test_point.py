"""Show me where: which windows are never looked into, what the model may see, what is kept
(nothing), and the page. Offline, on a made-up screen: no test reads or draws on a real one."""

import json
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.store import Brain
from hugo.config import AppConfig, Backend
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.point.job import LATE_S, SWITCH_S, PointJob
from hugo.point.policy import pages_ok, window_ok
from hugo.point.store import POINT_SKILL, PointError, PointStatus, add_point, get_point
from hugo.point.windows import Box, Control, Inside, ScreenError, Session, Window, script
from hugo.runtime.store import EventKind, events
from tests.fakes import TEST_KEY, FakeLlamaServer, FakeOllama, model_config
from tests.test_board import Board, board  # noqa: F401  the fixture

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 9, 15, tzinfo=UTC)
APP = Window(7, "paint", "Untitled", (100, 100, 1100, 900))
SAVE = Control("Save picture", "Button", (200, 120, 260, 150))
PNG = "aGVsbG8gcGljdHVyZQ=="


@dataclass
class FakeScreen:
    window: Window = APP
    controls: tuple[Control, ...] = (Control("Open", "Button", (110, 120, 190, 150)), SAVE)
    addresses: tuple[str, ...] = ()
    password: bool = False
    after: Window | None = None  # what is in front from the second look on
    calls: list[str] = field(default_factory=list)
    rings: list[Box] = field(default_factory=list)

    def front(self) -> Window:
        self.calls.append("front")
        again = self.calls.count("front") > 1
        return self.after if again and self.after is not None else self.window

    def inside(self, window: Window, *, browser: bool) -> Inside:
        self.calls.append("inside")
        return Inside(self.addresses, self.password, self.controls)

    def picture(self, window: Window) -> str:
        self.calls.append("picture")
        return PNG

    def ring(self, window: Window, box: Box, *, seconds: int) -> bool:
        self.rings.append(box)
        return True


@pytest.fixture
def world(config: AppConfig) -> Iterator[tuple[Brain, AppConfig]]:
    config = replace(config, paths=replace(config.paths, skills_dir=REPO / "skills"))
    brain = Brain.open(config.paths.state_db)
    yield brain, config
    brain.close()


def look(
    world: tuple[Brain, AppConfig],
    screen: FakeScreen,
    answers: Sequence[dict[str, Any]] = (),
    *,
    late: float = 0,
) -> tuple[PointStatus, FakeOllama]:
    brain, config = world
    ollama = FakeOllama(answers=[a if "error" in a else json.dumps(a) for a in answers])
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=0,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(config.paths.data_dir / "traces"),
    )
    with brain.run(POINT_SKILL, dry_run=False) as run:
        point = add_point(brain, run, "keep my drawing", now=NOW)
    slept: list[float] = []
    job = PointJob(
        config,
        open_model=lambda _: client,
        screen=screen,
        clock=lambda: NOW + timedelta(seconds=late),
        sleep=slept.append,
    )
    [event] = [e for e in events(brain) if e.kind == EventKind.POINT_SCREEN]
    with brain.run(job.skill, dry_run=False) as run:
        job(brain, run, [event], earlier=[])
    found = get_point(brain, point)
    assert found is not None
    assert slept == ([SWITCH_S - late] if late < SWITCH_S else [])
    return found.status, ollama


def test_the_ring_goes_around_the_control_the_model_picked(world: tuple[Brain, AppConfig]) -> None:
    screen = FakeScreen()
    status, ollama = look(world, screen, [{"control": 2}])
    assert status is PointStatus.SHOWN
    assert screen.rings == [SAVE.box]
    assert "picture" not in screen.calls  # the list was enough
    assert "images" not in json.dumps(ollama.chats)


def test_a_picture_is_the_second_way_and_no_record_holds_what_was_seen(
    world: tuple[Brain, AppConfig],
) -> None:
    brain, config = world
    screen = FakeScreen()
    answers = [{"control": 0}, {"found": True, "x": 500, "y": 250}]
    status, ollama = look(world, screen, answers)
    assert status is PointStatus.SHOWN
    assert screen.rings == [(572, 272, 628, 328)]
    assert ollama.chats[1]["messages"][-1]["images"] == [PNG]
    kept = "".join(brain.conn.iterdump())
    traces = [p for p in (config.paths.data_dir / "traces").rglob("*") if p.is_file()]
    assert traces
    kept_too = "".join(p.read_text(encoding="utf-8") for p in traces)
    for seen in (PNG, SAVE.name, APP.title):
        assert seen not in kept
        assert seen not in kept_too
    assert "keep my drawing" not in kept_too
    log = " ".join(r[0] for r in brain.conn.execute("SELECT data FROM raw_log"))
    assert "keep my drawing" not in log


def test_nothing_fits_so_nothing_is_drawn(world: tuple[Brain, AppConfig]) -> None:
    screen = FakeScreen()
    status, _ = look(world, screen, [{"control": 0}, {"found": False, "x": 0, "y": 0}])
    assert (status, screen.rings) == (PointStatus.NOT_THERE, [])


def test_a_blocked_window_is_not_read_at_all(world: tuple[Brain, AppConfig]) -> None:
    screen = FakeScreen(window=replace(APP, process="OUTLOOK"))
    status, ollama = look(world, screen)
    assert status is PointStatus.BLOCKED
    assert screen.calls == ["front"]
    assert ollama.requests == []


@pytest.mark.parametrize(
    "screen",
    [
        FakeScreen(password=True),
        FakeScreen(window=replace(APP, process="chrome")),  # its address cannot be read
        FakeScreen(window=replace(APP, process="chrome"), addresses=("https://www.chase.com/x",)),
    ],
)
def test_a_page_hugo_may_not_see_never_reaches_the_model(
    world: tuple[Brain, AppConfig], screen: FakeScreen
) -> None:
    status, ollama = look(world, screen)
    assert status is PointStatus.BLOCKED
    assert "picture" not in screen.calls
    assert ollama.requests == []


def test_another_window_in_front_ends_the_look(world: tuple[Brain, AppConfig]) -> None:
    screen = FakeScreen(after=replace(APP, handle=8))
    status, _ = look(world, screen, [{"control": 0}])
    assert (status, screen.rings) == (PointStatus.FAILED, [])
    assert "picture" not in screen.calls


def test_a_late_look_never_happens(world: tuple[Brain, AppConfig]) -> None:
    screen = FakeScreen()
    status, _ = look(world, screen, late=LATE_S + 1)
    assert (status, screen.calls) == (PointStatus.FAILED, [])


def test_a_model_that_is_down_or_a_screen_that_fails_is_said_so(
    world: tuple[Brain, AppConfig], monkeypatch: pytest.MonkeyPatch
) -> None:
    status, _ = look(world, FakeScreen(), [{"error": "stopped"}])
    assert status is PointStatus.FAILED

    def broken(self: FakeScreen, window: Window, *, browser: bool) -> Inside:
        raise ScreenError("no answer")

    monkeypatch.setattr(FakeScreen, "inside", broken)
    world[0].conn.execute("DELETE FROM events")
    status, _ = look(world, FakeScreen())
    assert status is PointStatus.FAILED


@pytest.mark.parametrize(
    ("process", "title"),
    [
        ("OUTLOOK", "Calendar"),
        ("olk", "anything"),
        ("Bitwarden", "Bitwarden"),
        ("mstsc", "office"),
        ("ApplicationFrameHost", "Inbox - Mail"),
        ("chrome", "Inbox (3) - someone@example.com - Gmail - Google Chrome"),
        ("msedge", "Home - The Hub"),
        ("firefox", "Riverside Bank - Sign in"),
        ("chrome", "Your saved passwords"),
    ],
)
def test_windows_that_are_never_looked_into(process: str, title: str) -> None:
    assert not window_ok(process, title)


def test_ordinary_windows_are_fine() -> None:
    for process, title in (("notepad", "list.txt"), ("chrome", "How to knit - Google Chrome")):
        assert window_ok(process, title)
    assert pages_ok("notepad", [], board_port=8765)
    assert pages_ok("chrome", ["https://example.com/a?next=mail.google.com"], board_port=8765)
    assert pages_ok("chrome", ["http://127.0.0.1:3000/"], board_port=8765)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "chrome://settings/passwords",
        "file:///C:/x.html",
        "http://127.0.0.1:8765/ask",
        "http://localhost:8765/",
        "https://pc.tail1234.ts.net/",
        "https://mail.google.com/mail/u/0/",
        "https://www.paypal.com/home",
        "https://webmail.example.org/",
        "https://online.mybank.example/",
        "https://MAIL.GOOGLE.COM./",
        "http://[bad",
    ],
)
def test_pages_that_are_never_looked_into(address: str) -> None:
    assert not pages_ok("chrome", ["https://example.com/", address], board_port=8765)


def test_the_scripts_take_whole_numbers_and_can_only_look_and_draw() -> None:
    made = script("ring", HANDLE=5, X=-10, Y=20, WIDE=90, HIGH=30, SECONDS=7)
    assert not re.search(r"\b(?:HANDLE|X|Y|WIDE|HIGH|SECONDS)\b", made)
    with pytest.raises(ValueError, match="invalid literal"):
        script("ring", HANDLE="1; calc")  # type: ignore[arg-type]
    here = files("hugo.point")
    code = "".join(p.read_text(encoding="utf-8") for p in here.iterdir() if p.is_file())
    for acts in (
        "SendInput", "mouse_event", "keybd_event", "SetCursorPos", "SendKeys", ".Invoke()",
        "PostMessage", "SendMessage", "SetForegroundWindow", ".Toggle()", "SetValue", ".Select()",
        ".Expand()", ".Collapse()", "SetScrollPercent", "ScrollVertical", "SetFocus",
        "Set-Content", "Out-File", "WriteAllBytes",
    ):  # fmt: skip
        assert acts not in code


def test_llama_server_gets_the_picture_in_its_own_form() -> None:
    server = FakeLlamaServer(model_path="/x.gguf")
    message = make_backend(
        model_config(server, name="x", backend=Backend.LLAMA_SERVER)
    ).with_picture({"role": "user", "content": "words"}, PNG)
    assert message["content"][0]["image_url"]["url"].endswith(PNG)
    assert message["content"][1]["text"] == "words"


def test_the_page_asks_and_says_how_it_ended(board: Board) -> None:  # noqa: F811
    board.sign_in()
    assert 'href="/point"' in board.request("GET", "/ask")[2]
    status, headers, _ = board.post("/point", goal="<b>save</b> this")
    assert (status, headers["Location"]) == (303, "/point")
    page = board.request("GET", "/point")[2]
    assert "&lt;b&gt;save&lt;/b&gt; this" in page
    assert "to the front now" in page
    assert 'http-equiv="refresh"' in page
    [(payload,)] = board.query("SELECT payload FROM events WHERE kind = 'point_screen'")
    assert json.loads(payload) == {"point": 1}
    board.post("/point", goal=" ")
    assert "1 to 200 characters" in board.request("GET", "/point")[2]
    assert board.request("POST", "/point", {"goal": "x", "csrf": "wrong"})[0] == 403


def test_a_goal_is_one_short_line(world: tuple[Brain, AppConfig]) -> None:
    brain, _ = world
    with brain.run(POINT_SKILL, dry_run=False) as run:
        for bad in ("", "x" * 201, "a\N{RIGHT-TO-LEFT OVERRIDE}b"):
            with pytest.raises(PointError):
                add_point(brain, run, bad, now=NOW)


def test_one_powershell_runs_every_script_and_a_new_one_follows_a_hang(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Stands in for PowerShell: each line in is a script, each line out its answer.
    fake = """
import base64, json, os, sys, time
for line in sys.stdin:
    code = base64.b64decode(line).decode("utf-16-le")
    if "hang" in code: time.sleep(60)
    if "die" in code: break
    print("!" if "fail" in code else json.dumps({"pid": os.getpid(), "code": code}), flush=True)
"""
    monkeypatch.setattr("hugo.point.windows._command", lambda _: [sys.executable, "-c", fake])
    monkeypatch.setattr("hugo.point.windows.script", lambda name, **_: name)
    monkeypatch.setattr("hugo.point.windows.CWD", tmp_path)
    monkeypatch.setattr("hugo.point.windows.TIMEOUT_S", 5)
    session = Session()
    first = session.run("a") or {}
    assert first["code"] == "a"
    with pytest.raises(ScreenError, match="failed"):
        session.run("fail")
    assert (session.run("b") or {})["pid"] == first["pid"]
    for end in ("hang", "die"):
        monkeypatch.setattr("hugo.point.windows.TIMEOUT_S", 0.5 if end == "hang" else 5)
        with pytest.raises(ScreenError, match="no answer"):
            session.run(end)
        monkeypatch.setattr("hugo.point.windows.TIMEOUT_S", 5)
        assert (session.run("c") or {})["pid"] != first["pid"]
    process = session._process
    assert process is not None
    session.close()
    assert process.returncode == 0  # it ended by itself when its input closed
    session.close()
