"""CareerOps: what is passed on, how its answer comes back, and what may move the Jobs board.

`FakeClaude` stands in for the `claude` program below our code, at `client._run`: it keeps the
chat in memory and answers as the test says. No test starts the real one (`conftest.py`)."""

import ast
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.db import SCHEMA_VERSION, connect, migrate
from hugo.brain.store import Actor, Brain
from hugo.careerops import client, words
from hugo.careerops.client import CareerChat, ChatError, CostError, career_chat
from hugo.careerops.desk import CareerDesk, ask_careerops
from hugo.careerops.words import ReportedJob, for_careerops
from hugo.config import AppConfig
from hugo.jobsearch import store as jobs
from hugo.runtime.clock import iso
from hugo.screens.store import Question, question
from hugo.voice.reply import spoken_reply
from tests.test_board import NOW, Board, make_board

SESSION = "session_" + "0" * 24
STAGE_NAMES = [
    "lead",
    "applied",
    "screening",
    "interviewing",
    "offer",
    "rejected",
    "withdrawn",
    "closed",
]


@dataclass
class FakeClaude:
    folder: Path
    chat: list[dict[str, Any]] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    calls: list[tuple[list[str], dict[str, str]]] = field(default_factory=list)
    refuses: bool = False
    cost: float = 0

    def __call__(
        self, command: Sequence[str], *, typed: str, cwd: Path, env: Mapping[str, str]
    ) -> str:
        self.calls.append((list(command), dict(env)))
        if "--cloud" in command:
            if self.refuses:
                return json.dumps({"ok": False, "error": "archived"})
            self.sent.append(typed)
            self.chat.append({"type": "user", "message": {"role": "user", "content": typed}})
            return json.dumps({"ok": True})
        copy = self.folder / "copy.jsonl"
        copy.write_text("\n".join(json.dumps(e) for e in self.chat), encoding="utf-8")
        told = {"transcript_path": str(copy)}
        Path(env["HUGO_HOOK_FILE"]).write_text(json.dumps(told), encoding="utf-8")
        return json.dumps({"num_turns": 1 if self.cost else 0, "total_cost_usd": self.cost})

    @property
    def request(self) -> str:
        return self.sent[-1].split("Request ")[1].split(".")[0]

    def says(self, text: str, *reported: Sequence[str], stop: str = "end_turn") -> None:
        listed = [dict(zip(("company", "role", "stage"), j, strict=True)) for j in reported]
        self.raw(f"{text}\n\nHUGO-REPORT {self.request} {json.dumps({'jobs': listed})}", stop=stop)

    def raw(self, text: str, *, stop: str = "end_turn", at: datetime = NOW) -> None:
        self.chat.append(
            {
                "type": "assistant",
                "timestamp": iso(at),
                "message": {"stop_reason": stop, "content": [{"type": "text", "text": text}]},
            }
        )


@dataclass
class World:
    brain: Brain
    claude: FakeClaude
    desk: CareerDesk
    now: datetime = NOW

    def ask(self, text: str = "ask career ops to find new grad jobs") -> int:
        with self.brain.run("careerops", dry_run=False) as run:
            return ask_careerops(self.brain, run, text, now=self.now, conversation=None)

    def tick(self, after: timedelta = timedelta(0)) -> None:
        self.now += after
        self.desk.tick(self.brain)
        if self.desk._thread is not None:
            self.desk._thread.join(5)

    def look(self, after: timedelta = timedelta(seconds=30)) -> None:
        self.tick(after)  # starts the look
        self.tick()  # takes up what it found

    def told(self, asked: int) -> Question:
        found = question(self.brain, asked)
        assert found is not None
        return found

    def add(
        self, company: str, role: str = "", stage: str = "applied", source: str = "mail"
    ) -> int:
        with self.brain.run("jobs", dry_run=False) as run:
            return jobs.create(
                self.brain,
                run,
                company=company,
                role=role,
                stage=stage,
                source=source,
                first_seen="2026-08-01T00:00:00Z",
                actor=Actor.OWNER if source == "owner" else Actor.HUGO,
            )

    def report(self, *reported: Sequence[str]) -> Question:
        asked = self.ask()
        self.tick()
        self.claude.says("Here you go.", *reported)
        self.look()
        return self.told(asked)

    def stages(self) -> list[tuple[str, str, str]]:
        found = [(a.company, a.role, a.stage) for a in jobs.applications(self.brain)]
        return sorted(found)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    claude = FakeClaude(tmp_path)
    monkeypatch.setattr(client, "_run", claude)
    brain = Brain.open(tmp_path / "state.db")
    made = World(brain, claude, CareerDesk(CareerChat(SESSION, tmp_path), clock=lambda: made.now))
    yield made
    brain.close()


# --- which words are for it ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "ask career ops to find new grad jobs in Houston",
        "Career-Ops: I applied to Acme today",
        "hey hugo, tell CareerOps I got an interview",
        "write a message to the recruiter at Acme",
        "can you draft a follow up for the hiring manager at Contoso",
        "find new grad software jobs in Austin",
    ],
)
def test_these_go_to_careerops(text: str) -> None:
    assert for_careerops(text)


@pytest.mark.parametrize(
    "text",
    [
        "how much cash do I have",
        "did a recruiter write to me",
        "where do my job applications stand",
        "find the email from the recruiter",
        "move Acme to interviewing",
        "open career ops in chrome",
        "open Discord",
    ],
)
def test_everything_else_stays_on_this_pc(text: str) -> None:
    assert not for_careerops(text)


# --- there and back ---------------------------------------------------------------------------


def test_the_exact_words_go_out_and_the_answer_comes_back(world: World) -> None:
    typed = "ask career ops to write to the recruiter at Acme, keep it short"
    asked = world.ask(typed)
    world.tick()
    [sent] = world.claude.sent
    assert sent.startswith(f"{typed}\n\n---\n")
    assert "do not send a message to anyone and do not submit an application" in sent
    world.look()
    assert world.told(asked).status == "pending"  # nothing said yet
    world.claude.says("Hi Sam,\n\nThanks for <b>your</b> time.")
    world.look()
    found = world.told(asked)
    assert found.summary == "Career Ops answered."
    assert found.answer is not None
    assert found.answer.career is not None
    assert found.answer.career["text"] == "Hi Sam,\n\nThanks for <b>your</b> time."
    assert spoken_reply(found) == "Career Ops answered."  # Claude's words are never spoken
    assert len(world.claude.sent) == 1


def test_only_what_the_owner_typed_is_sent(world: World) -> None:
    world.add("Secretive Corp", "Analyst")
    world.ask("ask career ops for news")
    world.tick()
    fixed = words.message("", world.claude.request)
    assert world.claude.sent == [f"ask career ops for news{fixed}"]
    package = Path(client.__file__).parent
    imported = {
        name
        for file in package.glob("*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }
    kept_out = ("mail", "money", "notes", "model", "act", "point", "triage", "learn", "brief")
    assert not [i for i in imported if i.startswith(tuple(f"hugo.{k}" for k in kept_out))]


def test_a_look_gets_no_tools_no_settings_and_none_of_hugos_environment(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "mine")
    world.ask()
    world.tick()
    world.look()
    command, env = world.claude.calls[-1]
    assert command[command.index("--teleport") + 1] == SESSION
    assert command[command.index("--tools") + 1] == ""
    assert command[command.index("--setting-sources") + 1] == ""
    assert "exit 2" in command[command.index("--settings") + 1]
    assert set(env) == {"HOME", "PATH", "LANG", "HUGO_HOOK_FILE"}
    assert not (world.claude.folder / "copy.jsonl").exists()  # the copy is gone


def test_a_look_that_cost_something_is_the_last_one(world: World) -> None:
    asked = world.ask()
    world.tick()
    world.claude.cost = 0.7
    world.look()
    assert "Look in its chat" in (world.told(asked).summary or "")
    looks = len(world.claude.calls)
    with pytest.raises(CostError):
        world.desk._chat.read()
    assert len(world.claude.calls) == looks


def test_a_restarted_worker_goes_on_and_never_sends_twice(world: World, tmp_path: Path) -> None:
    asked = world.ask()
    world.tick()
    world.desk = CareerDesk(CareerChat(SESSION, tmp_path), clock=lambda: world.now)
    world.claude.says("Done.")
    world.look()
    assert world.told(asked).status == "answered"
    assert len(world.claude.sent) == 1


def test_a_message_that_was_refused_or_never_arrived_is_said_so(world: World) -> None:
    world.claude.refuses = True
    asked = world.ask()
    world.tick()
    world.tick()
    assert "couldn't pass that on" in (world.told(asked).summary or "")
    world.claude.refuses = False
    asked = world.ask()
    world.tick()
    world.claude.chat.clear()
    world.look(timedelta(minutes=4))
    assert "never showed up" in (world.told(asked).summary or "")


def test_it_gives_up_after_an_hour_with_the_chats_link(world: World) -> None:
    asked = world.ask()
    world.tick()
    world.claude.raw("Looking now.", stop="tool_use")
    world.look()
    assert world.told(asked).status == "pending"
    world.look(timedelta(minutes=61))
    found = world.told(asked)
    assert found.answer is not None
    assert found.answer.career is not None
    assert found.answer.career["link"] == f"https://claude.ai/code/{SESSION}"
    assert "Look in its chat" in (found.summary or "")


def test_an_answer_without_its_last_line_waits_then_shows_and_moves_nothing(world: World) -> None:
    asked = world.ask()
    world.tick()
    world.claude.raw("I am still searching in the background.", at=world.now)
    world.look()
    assert world.told(asked).status == "pending"  # more may follow
    world.look(timedelta(minutes=5))
    assert "didn't pass my checks" in (world.told(asked).summary or "")
    assert world.stages() == []


def test_what_the_owner_says_in_the_chat_meanwhile_is_not_the_answer(world: World) -> None:
    asked = world.ask()
    world.tick()
    world.claude.chat.append({"type": "user", "message": {"content": "and what about lunch?"}})
    world.claude.raw("Lunch is at noon.")
    world.look(timedelta(minutes=5))
    assert world.told(asked).status == "pending"
    world.claude.says("Found two.")
    world.look(timedelta(minutes=5))
    found = world.told(asked)
    assert found.answer is not None
    assert found.answer.career is not None
    assert found.answer.career["text"] == "Found two."


# --- the board --------------------------------------------------------------------------------


def test_leads_are_added_and_a_job_moves_on(world: World) -> None:
    acme = world.add("Acme", "Software Engineer")
    found = world.report(
        ("Contoso", "Data Engineer, New Grad", "lead"),
        ("ACME", "Software Engineer, New Grad", "interviewing"),
    )
    assert found.summary == ("Career Ops answered. I added 1 job to your Jobs board and moved 1.")
    assert world.stages() == [
        ("Acme", "Software Engineer", "interviewing"),
        ("Contoso", "Data Engineer, New Grad", "lead"),
    ]
    move = jobs.reported_move(world.brain, acme)
    assert move == jobs.ReportedMove("applied", found.id)
    again = world.report(("Contoso", "Data Engineer, New Grad", "lead"))
    assert again.summary == "Career Ops answered."  # nothing new
    world.report(("Contoso", "Data Engineer, New Grad", "applied"))
    assert world.stages()[1][2] == "applied"


def test_the_owners_own_move_wins(world: World) -> None:
    acme = world.add("Acme", "Analyst")
    with world.brain.run("jobs", dry_run=False) as run:
        jobs.owner_edit(world.brain, run, acme, stage="screening")
    found = world.report(("Acme", "Analyst", "offer"))
    assert found.summary == "Career Ops answered. I left 1 job where you put it."
    assert jobs.application(world.brain, acme).stage == "screening"


def test_a_job_never_goes_back_and_an_ended_one_stays_ended(world: World) -> None:
    world.add("Acme", stage="offer")
    world.add("Contoso", stage="rejected")
    world.report(("Acme", "", "applied"), ("Contoso", "", "interviewing"))
    assert [s for _, _, s in world.stages()] == ["offer", "rejected"]


def test_undo_puts_it_back_and_no_report_repeats_it(world: World) -> None:
    acme = world.add("Acme", "Analyst")
    asked = world.report(("Acme", "Analyst", "offer"), ("Contoso", "Analyst", "lead")).id
    contoso = next(a.id for a in jobs.applications(world.brain) if a.company == "Contoso")
    with world.brain.run("jobs", dry_run=False) as run:
        assert jobs.undo_report(world.brain, run, acme, question=asked).stage == "applied"
        assert jobs.undo_report(world.brain, run, contoso, question=asked).stage == "closed"
        with pytest.raises(jobs.JobsError):
            jobs.undo_report(world.brain, run, acme, question=asked)
    world.report(("Acme", "Analyst", "offer"), ("Contoso", "Analyst", "lead"))
    assert [s for _, _, s in world.stages()] == ["applied", "closed"]


def test_an_old_undo_never_takes_back_the_owners_later_move(world: World) -> None:
    acme = world.add("Acme", "Analyst")
    asked = world.report(("Acme", "Analyst", "screening")).id
    with world.brain.run("jobs", dry_run=False) as run:
        jobs.owner_edit(world.brain, run, acme, stage="offer")
        with pytest.raises(jobs.JobsError):
            jobs.undo_report(world.brain, run, acme, question=asked)
    assert jobs.application(world.brain, acme).stage == "offer"


GOOD = {"company": "Acme", "role": "", "stage": "lead"}


@pytest.mark.parametrize(
    "report",
    [
        "not json",
        "[]",
        json.dumps({"jobs": [GOOD], "run": "rm -rf"}),
        json.dumps({"jobs": [{**GOOD, "stage": "hired"}]}),
        json.dumps({"jobs": [{**GOOD, "url": "https://x.example"}]}),
        json.dumps({"jobs": [{**GOOD, "company": "x" * 101}]}),
        json.dumps({"jobs": [{**GOOD, "company": "Ac\u202eme"}]}),
        json.dumps({"jobs": [GOOD, {**GOOD, "company": ""}]}),  # one bad job, none of them
        json.dumps({"jobs": [GOOD] * 51}),
        json.dumps({"jobs": [{**GOOD, "role": 5}]}),
    ],
)
def test_a_report_that_is_not_as_asked_changes_nothing(world: World, report: str) -> None:
    asked = world.ask()
    world.tick()
    world.claude.raw(f"Here.\nHUGO-REPORT {world.claude.request} {report}")
    world.look()
    assert "didn't pass my checks" in (world.told(asked).summary or "")
    assert world.stages() == []


def test_a_report_for_another_request_is_not_this_ones(world: World) -> None:
    asked = world.ask()
    world.tick()
    world.claude.raw(
        'HUGO-REPORT deadbeef {"jobs": [{"company": "A", "role": "", "stage": "lead"}]}'
    )
    world.look()
    assert world.told(asked).status == "pending"
    assert world.stages() == []


def test_the_note_names_every_stage_the_board_takes() -> None:
    assert list(jobs.BOARD_STAGES) == STAGE_NAMES
    note = words.message("", "x")
    assert all(s in note.split("stage is one of:")[1] for s in STAGE_NAMES)
    assert words._jobs('{"jobs": [{"company": "A", "role": "B", "stage": "lead"}]}') == [
        ReportedJob("A", "B", "lead")
    ]


# --- setting it up, and the schema -------------------------------------------------------------


def test_it_is_connected_only_with_an_id_and_a_checkout(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"CAREEROPS_SESSION={SESSION}\n")
    env.chmod(0o600)
    assert career_chat(env, tmp_path) is None
    (tmp_path / "careerops" / "repo" / ".git").mkdir(parents=True)
    assert career_chat(env, tmp_path) is not None
    env.write_text("CAREEROPS_SESSION=--dangerously-skip-permissions\n")
    assert career_chat(env, tmp_path) is None


def test_a_program_that_fails_is_a_chat_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for said in ("Error: not signed in", "[]", '{"ok": false}'):
        monkeypatch.setattr(client, "_run", lambda *a, said=said, **k: said)
        with pytest.raises(ChatError):
            CareerChat(SESSION, tmp_path).send("hello")


def test_the_migration_keeps_every_application_and_can_go_back(tmp_path: Path) -> None:
    conn = connect(tmp_path / "old.db")
    conn.close()
    path = tmp_path / "state.db"
    import sqlite3  # noqa: PLC0415

    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, target=23)
    conn.execute(
        "INSERT INTO runs (id, skill, dry_run, started_at, status) "
        "VALUES ('r', 'jobs', 0, 'x', 'done')"
    )
    add = (
        "INSERT INTO applications (id, company, stage, source, first_seen, last_activity, "
        "merged_into, run_id, updated_at) VALUES (?, ?, ?, ?, 'x', 'x', ?, 'r', 'x')"
    )
    conn.execute(add, (4, "Acme", "applied", "mail", None))
    conn.execute(add, (7, "Acme Inc", "offer", "owner", 4))
    conn.execute(
        "INSERT INTO application_emails (application_id, message_id, linked_by, run_id, linked_at) "
        "VALUES (4, 'm-1', 'new', 'r', 'x')"
    )
    before = [tuple(r) for r in conn.execute("SELECT * FROM applications ORDER BY id")]
    assert migrate(conn) == SCHEMA_VERSION
    assert [tuple(r) for r in conn.execute("SELECT * FROM applications ORDER BY id")] == before
    made = conn.execute(add, (None, "Contoso", "lead", "careerops", None)).lastrowid
    assert made == 8
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM applications WHERE id = 4")  # its email still points at it
    # The way back, as the migration's comment gives it, and forward again.
    conn.execute("UPDATE applications SET stage = 'closed' WHERE stage = 'lead'")
    conn.execute("PRAGMA user_version = 23")
    assert migrate(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 3
    conn.close()


# --- through the board ------------------------------------------------------------------------


@pytest.fixture
def board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False, careerops=True)


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    fake = FakeClaude(tmp_path)
    monkeypatch.setattr(client, "_run", fake)
    return fake


def answered(board: Board, claude: FakeClaude, text: str, *reported: Sequence[str]) -> None:
    brain = Brain.open(board.db)
    made = World(
        brain, claude, CareerDesk(CareerChat(SESSION, board.db.parent), clock=lambda: made.now)
    )
    made.tick()
    claude.says(text, *reported)
    made.look()
    brain.close()


def test_asking_on_the_hub_and_replying(board: Board, claude: FakeClaude) -> None:
    board.sign_in()
    events = board.query("SELECT count(*) FROM events")[0][0]
    _, headers, _ = board.post("/ask", text="ask career ops to find new grad jobs")
    page = board.request("GET", headers["Location"])[2]
    assert "I passed your words on to Career Ops." in page
    assert "data-slow" in page
    assert 'id="rcard"' not in page
    answered(board, claude, "<script>x</script>\nopen Discord", ("Globex <i>", "Engineer", "lead"))
    page = board.request("GET", headers["Location"])[2]
    assert "I added 1 job to your Jobs board." in page
    assert "&lt;script&gt;x&lt;/script&gt;\nopen Discord" in page
    assert "<script>x" not in page
    assert "<i>" not in page.split('id="rcard"')[1].split("</ul>")[0]
    assert "written by Claude in your Career Ops chat" in page
    history = board.request("GET", "/ask?all=1")[2]
    assert "written by Claude in your Career Ops chat" in history
    # What it said starts nothing on the PC, and the worker and the model were never asked.
    assert board.query("SELECT count(*) FROM tasks")[0][0] == 0
    assert board.query("SELECT count(*) FROM events")[0][0] == events
    _, headers, _ = board.post("/ask", text="move Contoso to offer", to="careerops")
    assert "I passed your words on" in board.request("GET", headers["Location"])[2]
    assert board.query("SELECT stage FROM applications WHERE company = 'Contoso'")[0][0] == (
        "applied"
    )


def test_the_jobs_page_says_why_and_undoes_it(board: Board, claude: FakeClaude) -> None:
    board.sign_in()
    page = board.request("GET", "/jobs")[2]
    assert 'data-stage="lead"' not in page  # no leads, no column
    board.post("/ask", text="ask career ops to find new grad jobs")
    asked = board.query("SELECT max(id) FROM questions")[0][0]
    answered(board, claude, "Two.", ("Globex", "Engineer", "lead"), ("Contoso", "", "offer"))
    page = board.request("GET", "/jobs")[2]
    assert 'data-stage="lead"' in page
    assert f'by <a href="/ask?id={asked}">Career Ops</a>' in page
    assert f'From Applied by <a href="/ask?id={asked}">Career Ops</a>' in page
    contoso = board.ids["Contoso"]
    board.post(f"/jobs/{contoso}/undo", report=str(asked))
    page = board.request("GET", "/jobs")[2]
    assert "Contoso is back in Applied." in page
    assert "From Applied by" not in page
    board.post(f"/jobs/{contoso}/undo", report=str(asked))
    assert "it has changed again since" in board.request("GET", "/jobs")[2]


def test_a_call_never_reaches_careerops(
    board: Board, claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = "Ask career ops to find new grad jobs."
    monkeypatch.setattr("hugo.voice.client.VoiceClient.transcribe", lambda *_: said)
    board.sign_in()
    head = {"X-Hugo-CSRF": board.csrf, "Content-Type": "audio/webm"}
    board.request("POST", "/ask/voice", {"x": "y"}, head)
    [row] = board.query("SELECT text, found FROM questions ORDER BY id DESC LIMIT 1")
    assert tuple(row) == (said, None)
    assert claude.calls == []


def test_without_a_chat_nothing_goes_there(config: AppConfig, tmp_path: Path) -> None:
    for off in make_board(config, tmp_path, allow_moves=False):
        off.sign_in()
        off.post("/ask", text="ask career ops to find new grad jobs")
        assert off.query("SELECT count(*) FROM questions WHERE found IS NOT NULL")[0][0] == 0
