"""Screen plans: the catalog's checks, the planner and the summary through the real model client
against a fake Ollama, the worker's job, and Ask Hugo on the board. Offline, on made-up data."""

import ast
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape, unescape
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.store import Brain, Run
from hugo.config import AppConfig, MoneyConfig, RuntimeConfig
from hugo.model.backends import make_backend
from hugo.model.client import ModelClient
from hugo.model.trace import TraceWriter
from hugo.runtime.store import EventKind, events
from hugo.runtime.worker import Worker
from hugo.screens import tools as screen_tools
from hugo.screens.catalog import LABELS, TOOLS, Plan, Step, plan_problems, plan_schema
from hugo.screens.chat import REPLIES, Chat, small_talk
from hugo.screens.evals import load_questions
from hugo.screens.follow import just_before, leans
from hugo.screens.job import AskJob
from hugo.screens.planner import PLAN_SKILL, REPLY_SKILL, reply_problems
from hugo.screens.render import answer_html
from hugo.screens.store import (
    Answer,
    Block,
    Question,
    add_question,
    question,
    store_answer,
    store_found,
)
from hugo.screens.tools import Count, Data, Item, Stat, Where, read_only, run_tools
from hugo.skills.loader import load_skill
from hugo.triage import signals
from tests.board_world import ZONE, seed
from tests.fakes import TEST_KEY, FakeOllama, model_config
from tests.money_world import seed_money
from tests.test_board import Board, make_board

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)
WHERE = Where(ZONE, NOW)


def plan(*blocks: dict[str, Any], layout: str = "stack") -> str:
    return json.dumps(
        {"answerable": True, "refusal": "none", "layout": layout, "blocks": list(blocks)}
    )


def block(kind: str, tool: str, **args: Any) -> dict[str, Any]:
    return {"block": kind, "tool": tool, "args": args}


REFUSE_ACTION = json.dumps(
    {"answerable": False, "refusal": "action", "layout": "stack", "blocks": []}
)


@pytest.fixture
def screens_config(config: AppConfig) -> AppConfig:
    return replace(
        config,
        paths=replace(config.paths, skills_dir=REPO / "skills"),
        money=MoneyConfig(dir=REPO / "money"),
        runtime=RuntimeConfig(time_zone=ZONE.key),
    )


@pytest.fixture
def world(screens_config: AppConfig) -> Iterator[Brain]:
    brain = Brain.open(screens_config.paths.state_db)
    seed(brain, now=NOW)
    seed_money(brain, screens_config, now=NOW)
    yield brain
    brain.close()


def model_with(
    tmp_path: Path, brain: Brain, answers: list[str | dict[str, Any]]
) -> tuple[ModelClient, FakeOllama]:
    ollama = FakeOllama(answers=answers)
    client = ModelClient(
        make_backend(model_config(ollama, name=ollama.name)),
        max_retries=2,
        boundary_key=TEST_KEY,
        brain=brain,
        traces=TraceWriter(tmp_path / "traces"),
    )
    return client, ollama


def answer_with(
    world: Brain,
    config: AppConfig,
    tmp_path: Path,
    text: str,
    answers: list[str | dict[str, Any]],
) -> tuple[int, FakeOllama]:
    """Ask `text` as the board does, and let the worker answer it with the scripted replies."""
    with world.run("screen-plan", dry_run=False) as run:
        asked = add_question(world, run, text, now=NOW)
    model, ollama = model_with(tmp_path, world, answers)
    jobs = {EventKind.ASK_QUESTION: AskJob(config, open_model=lambda b: model, clock=lambda: NOW)}
    worker = Worker(world, config, jobs, clock=lambda: NOW, holder="test", pid=1)
    worker.start()
    assert worker.run_once() is not None
    return asked, ollama


def everything_sent(ollama: FakeOllama) -> str:
    """Every message of every model call, as the model received them."""
    return "\n".join(m["content"] for chat in ollama.chats for m in chat["messages"])


# --- the catalog -------------------------------------------------------------------------------


def test_the_skill_schema_is_the_catalog() -> None:
    skill = load_skill(REPO / "skills", PLAN_SKILL)
    assert skill.output_schema == plan_schema()
    steps = " ".join(skill.steps)
    for name, tool in TOOLS.items():  # the catalog reaches the prompt only as numbered steps
        assert f"{name}: {tool.gives} [arguments: {', '.join(tool.args) or 'none'}]" in steps
    assert LABELS == signals.LABELS


def test_every_planner_example_passes_the_code_checks() -> None:
    skill = load_skill(REPO / "skills", PLAN_SKILL)
    for example in skill.examples:
        assert plan_problems(example.output, example.input["question"]) == []


@pytest.mark.parametrize(
    ("blocks", "problem"),
    [
        ([block("table", "inbox_rules")], "is not a tool"),
        ([block("gauge", "emails")], "is not a block"),
        ([block("line_chart", "emails")], "cannot fill a line_chart"),
        ([block("table", "emails", limit=500)], "from 1 to 25"),
        ([block("table", "emails", limit="5")], "whole number"),
        ([block("table", "emails", stage="offer")], "emails takes label"),
        ([block("table", "emails", sender="Acme Bank")], "not in the question"),
        ([block("table", "emails", label="urgent")], "label must be one of"),
        ([block("summary", "emails")], "is not a block"),
        ([], "1 to 4 blocks"),
    ],
)
def test_a_bad_plan_is_refused_with_its_reason(blocks: list[Any], problem: str) -> None:
    output = json.loads(plan(*blocks))
    problems = plan_problems(output, "show me mail from amazon")
    assert any(problem in p for p in problems), problems


def test_a_text_argument_must_be_the_owners_own_words() -> None:
    output = json.loads(plan(block("table", "emails", sender="Amazon")))
    assert plan_problems(output, "What has amazon sent me?") == []


def test_a_refused_plan_has_no_blocks() -> None:
    output = {"answerable": False, "refusal": "action", "layout": "stack", "blocks": []}
    assert plan_problems(output, "delete it") == []
    output["blocks"] = [block("table", "emails")]
    assert plan_problems(output, "delete it") == ["a refused plan has no blocks"]


# --- the tools ---------------------------------------------------------------------------------


def test_every_tool_fetches_from_the_made_up_world(world: Brain) -> None:
    steps = tuple(Step("table", name, {}) for name in TOOLS)
    found = run_tools(world, Plan(True, "none", "stack", steps), WHERE)
    assert [d.tool for d in found] == list(TOOLS)
    by_tool = {d.tool: d for d in found}
    assert by_tool["sort_counts"].stats[0].text == "8"
    assert by_tool["applications"].facts()["Open"] == "6"
    assert by_tool["holdings"].stats[0].label == "Investments"
    assert by_tool["value_history"].series
    assert {h.title for h in by_tool["headlines"].items} >= {"Oil major raises its dividend"}


def test_the_tools_cannot_write(world: Brain) -> None:
    with read_only(world.conn), pytest.raises(Exception, match="readonly"):
        world.conn.execute("DELETE FROM questions")


def test_tool_arguments_filter(world: Brain) -> None:
    steps = (
        Step("table", "emails", {"label": "promo"}),
        Step("table", "headlines", {"ticker": "xom"}),
        Step("table", "holdings", {"account": "roth"}),
    )
    mail, news, held = run_tools(world, Plan(True, "none", "stack", steps), WHERE)
    assert {row[3] for row in mail.rows} == {"Promos"}
    assert [i.title for i in news.items] == ["Oil major raises its dividend"]
    assert {row[0] for row in held.rows} == {"Roth IRA"}


@pytest.mark.parametrize(
    ("asked", "found"),
    [
        ("brokerage account", {"Brokerage"}),
        ("my brokerage accounts", {"Brokerage"}),
        ("Roth IRA account", {"Roth IRA"}),
        ("cash account", {"Cash Plus"}),
        ("my accounts", {"Brokerage", "Roth IRA", "Cash Plus"}),
        ("Fidelity account", set()),
    ],
)
def test_an_account_is_found_as_the_question_words_it(
    world: Brain, asked: str, found: set[str]
) -> None:
    plan = Plan(True, "none", "stack", (Step("table", "holdings", {"account": asked}),))
    (held,) = run_tools(world, plan, WHERE)
    assert {row[0] for row in held.rows} == found
    if not found:
        assert held.reply_facts()["nothing"] == "No account by that name."


def test_an_account_named_after_its_broker_is_found_by_its_kind(world: Brain) -> None:
    world.conn.execute("UPDATE money_accounts SET name = 'Fidelity' WHERE name = 'Brokerage'")
    plan = Plan(True, "none", "stack", (Step("table", "holdings", {"account": "brokerage"}),))
    (held,) = run_tools(world, plan, WHERE)
    assert {row[0] for row in held.rows} == {"Fidelity"}


# --- the reply check ---------------------------------------------------------------------------

FOUND = [{"about": "Mail sort of Dec 15", "figures": {"Emails sorted": "42", "Sent to you": "3"}}]


def test_a_reply_with_a_number_not_in_the_data_is_dropped() -> None:
    assert reply_problems("I sorted 42 emails and sent 3 to you.", FOUND) == []
    problems = reply_problems("I sorted 43 emails.", FOUND)
    assert problems
    assert "43" in problems[0]


def test_a_reply_with_a_name_not_in_the_data_is_dropped() -> None:
    problems = reply_problems("Most were promos from Amazon.", FOUND)
    assert any("Amazon" in p for p in problems)


def test_a_first_person_reply_passes_and_hugo_in_the_third_person_does_not() -> None:
    text = "I'm done: I sorted 42 emails, and here's the thing, I sent 3 to you."
    assert reply_problems(text, FOUND) == []
    assert any("first person" in p for p in reply_problems("Hugo sorted 42 emails.", FOUND))


def test_a_long_reply_is_dropped() -> None:
    text = "I sorted 42 emails. I sent 3 to you. That is all. Nothing else came."
    assert reply_problems(text, FOUND)
    assert reply_problems("I sorted 42 emails. " * 20, FOUND)


def test_a_reply_may_name_what_an_emails_row_holds(world: Brain) -> None:
    [mail] = run_tools(
        world, Plan(True, "none", "stack", (Step("item_list", "emails", {"limit": 1}),)), WHERE
    )
    facts = mail.reply_facts()
    [row] = facts["rows"]
    # the address, apart from the display name the sender chose
    shown = {"Date", "From", "Subject", "Label", "Needs you", "Excerpt"}
    assert set(row) - {"Sender name"} == shown
    assert "@" in row["From"]
    assert "<" not in row["From"]
    assert row["Needs you"] in {"yes", "no"}
    assert reply_problems(f"Your latest email is from {row['From']}.", [facts]) == []


# --- the worker's job, through the real model client ------------------------------------------


def test_a_question_is_answered_with_data_from_code(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    asked, _ollama = answer_with(
        world,
        screens_config,
        tmp_path,
        "How did last night's sort go?",
        [
            plan(block("stat_tiles", "sort_counts"), block("stacked_bar", "sort_counts")),
            json.dumps({"reply": "I sorted 8 emails and sent 1 to you."}),
        ],
    )
    stored = question(world, asked)
    assert stored is not None
    assert stored.status == "answered"
    assert stored.summary == "I sorted 8 emails and sent 1 to you."
    assert stored.answer is not None
    assert [b.block for b in stored.answer.blocks] == ["stat_tiles", "stacked_bar"]
    html = answer_html(stored)
    assert html.index("I sorted 8 emails") < html.index("<svg")  # the reply leads, cards follow


def test_the_planner_never_sees_stored_data(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    _, ollama = answer_with(
        world,
        screens_config,
        tmp_path,
        "What are my holdings?",
        [plan(block("table", "holdings"), block("table", "emails"))],
    )
    assert len(ollama.chats) == 2  # the plan, then the reply from what the tools fetched
    sent = "\n".join(m["content"] for m in ollama.chats[0]["messages"])
    assert "What are my holdings?" in sent
    stored = [r[0] for r in world.conn.execute("SELECT subject FROM messages")]
    stored += [r[0] for r in world.conn.execute("SELECT company FROM applications")]
    stored += ["VXUS", "Roth IRA", "$"]
    assert stored
    assert not [s for s in stored if s and s in sent]


def test_a_plan_with_literal_numbers_is_refused_and_runs_no_tool(
    world: Brain, screens_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        ran.append("a tool")
        raise AssertionError("a refused plan ran a tool")

    for name in list(screen_tools.TOOL_FUNCTIONS):
        monkeypatch.setitem(screen_tools.TOOL_FUNCTIONS, name, spy)
    literal = json.dumps(
        {
            "answerable": True,
            "refusal": "none",
            "layout": "stack",
            "blocks": [{"block": "stat_tiles", "tool": "holdings", "args": {}, "value": 51234}],
        }
    )
    asked, ollama = answer_with(
        world, screens_config, tmp_path, "What is my portfolio worth?", [literal] * 3
    )
    stored = question(world, asked)
    assert stored is not None
    assert stored.status == "refused"
    assert stored.refusal == "invalid_plan"
    assert len(ollama.chats) == 3  # the first try and two retries, each with its exact error
    assert "additional" in ollama.chats[1]["messages"][-1]["content"].lower()
    assert ran == []
    assert "I can't answer that yet" in unescape(answer_html(stored))


def test_a_refused_question_never_runs_a_tool(
    world: Brain, screens_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a refused question ran a tool")

    monkeypatch.setattr(screen_tools, "run_tools", boom)
    monkeypatch.setattr("hugo.screens.answer.run_tools", boom)
    asked, _ = answer_with(
        world, screens_config, tmp_path, "Unsubscribe me from every promo", [REFUSE_ACTION]
    )
    stored = question(world, asked)
    assert stored is not None
    assert stored.refusal == "action"
    html = unescape(answer_html(stored))
    assert "I can't answer that yet" in html
    assert "Things you can ask me" in html
    assert "Hugo" not in html


def test_a_reply_that_invents_a_number_is_dropped_and_the_figures_show(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    bad = json.dumps({"reply": "I sorted 9999 emails last night."})
    asked, _ollama = answer_with(
        world,
        screens_config,
        tmp_path,
        "How did the sort go?",
        [plan(block("stat_tiles", "sort_counts")), bad, bad, bad],
    )
    stored = question(world, asked)
    assert stored is not None
    assert stored.status == "answered"
    assert stored.summary is None
    html = answer_html(stored)
    assert "9999" not in html
    assert 'class="tile"' in html
    assert "Here's what I found." in unescape(html)  # code's line leads the cards instead


def test_the_question_text_never_reaches_raw_log_or_events(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    text = "What has amazon sent me lately?"
    answer_with(
        world,
        screens_config,
        tmp_path,
        text,
        [plan(block("stat_tiles", "emails", sender="amazon")), json.dumps({"reply": "None."})],
    )
    logged = " ".join(r[0] for r in world.conn.execute("SELECT data FROM raw_log"))
    payloads = " ".join(json.dumps(dict(e.payload)) for e in events(world))
    assert "amazon" not in logged.lower()
    assert "amazon" not in payloads.lower()


def test_the_figures_are_stored_before_the_reply_is_written(
    world: Brain, screens_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    early: list[Question | None] = []

    def spy(brain: Brain, run: Run, asked: int, answer: Answer) -> None:
        store_found(brain, run, asked, answer)
        early.append(question(brain, asked))

    monkeypatch.setattr("hugo.screens.job.store_found", spy)
    bad = json.dumps({"reply": "I sorted 9999 emails last night."})
    answers: list[str | dict[str, Any]] = [plan(block("stat_tiles", "sort_counts")), bad, bad, bad]
    asked, _ = answer_with(world, screens_config, tmp_path, "How did the sort go?", answers)
    [found] = early
    stored = question(world, asked)
    assert found is not None
    assert stored is not None
    assert (found.status, found.summary) == ("pending", None)  # nothing the model wrote
    assert found.answer == stored.answer


def test_a_slow_read_warms_both_skills_once_and_sends_no_question(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    def said(text: str, read_ms: int) -> dict[str, Any]:
        return {
            "message": {"role": "assistant", "content": text},
            "done": True,
            "prompt_eval_duration": read_ms * 1_000_000,
        }

    def ask(job: AskJob) -> None:
        with world.run("screen-plan", dry_run=False) as run:
            add_question(world, run, "Unsubscribe me from every promo", now=NOW)
        jobs = {EventKind.ASK_QUESTION: job}
        worker = Worker(world, screens_config, jobs, clock=lambda: NOW, holder="test", pid=1)
        worker.start()
        worker.run_forever(idle=lambda: job.warm(world), once=True)
        worker.stop()

    refuse = REFUSE_ACTION if isinstance(REFUSE_ACTION, str) else json.dumps(REFUSE_ACTION)
    answers: list[str | dict[str, Any]] = [
        said(refuse, 1050),
        "{",  # what a warm-up brings back is cut off and never read
        "{",
        said(refuse, 360),
    ]
    model, ollama = model_with(tmp_path, world, answers)
    job = AskJob(screens_config, open_model=lambda b: model, clock=lambda: NOW)
    ask(job)
    first, *warmed = ollama.chats
    assert len(warmed) == 2
    for chat in warmed:
        assert chat["options"]["num_predict"] == 1
        assert not any("Unsubscribe me" in m["content"] for m in chat["messages"])
    # The start must be the same bytes, or the server saves something no question can use.
    assert warmed[0]["messages"][:-1] == first["messages"][:-1]
    assert "num_predict" not in first["options"]
    ask(job)
    assert len(ollama.chats) == 4  # a quick read warms nothing


def test_an_unreachable_model_retries_the_event(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    asked, _ = answer_with(world, screens_config, tmp_path, "What waits?", [{"error": "boom"}])
    stored = question(world, asked)
    assert stored is not None
    assert stored.status == "pending"
    assert [e.status.value for e in events(world) if e.kind is EventKind.ASK_QUESTION] == [
        "pending"
    ]


# --- rendering ----------------------------------------------------------------------------------


def test_every_stored_value_is_escaped(world: Brain) -> None:
    hostile = "<script>alert(1)</script>"
    data = Data(
        tool="emails",
        title=hostile,
        stats=[Stat(hostile, hostile, hostile)],
        counts=[Count(hostile, 2, hostile)],
        columns=[hostile],
        rows=[[hostile]],
        items=[Item(hostile, hostile, hostile, "javascript:alert(1)")],
        series=[("2026-01-01", 1.0), ("2026-01-02", 2.0)],
        series_text=[hostile, hostile],
    )
    blocks = [
        Block(kind, data)
        for kind in (
            "stat_tiles",
            "table",
            "line_chart",
            "bar_chart",
            "stacked_bar",
            "item_list",
            "pipeline",
            "comparison",
            "summary",
        )
    ]
    stored = Question(1, hostile, "answered", None, Answer("grid", blocks), hostile, "", "", None)
    html = answer_html(stored)
    assert "<script>" not in html
    assert "javascript:" not in html
    assert "&lt;script&gt;" in html


# --- the board ---------------------------------------------------------------------------------


@pytest.fixture
def board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False)


def test_the_board_stores_a_question_and_never_calls_the_model(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the board called the model")

    monkeypatch.setattr(ModelClient, "decide", refuse)
    board.sign_in()
    status, headers, _ = board.post("/ask", text="  Where do my <b>applications</b> stand? ")
    assert status == 303
    assert headers["Location"].startswith("/ask?id=")
    [(asked_id, text, status_)] = board.query("SELECT id, text, status FROM questions")
    assert text == "Where do my <b>applications</b> stand?"
    assert status_ == "pending"
    [(_kind, payload)] = board.query("SELECT kind, payload FROM events WHERE kind = 'ask_question'")
    assert json.loads(payload) == {"question": asked_id}
    _, _, page = board.request("GET", headers["Location"])
    assert '<meta http-equiv="refresh"' in page
    assert "&lt;b&gt;applications&lt;/b&gt;" in page
    assert "<b>applications" not in page
    assert "the worker, which is not running" in page  # the made-up world has no worker


def test_a_question_needs_the_csrf_token(board: Board) -> None:
    board.sign_in()
    status, _, _ = board.request("POST", "/ask", {"text": "hello"})
    assert status == 403
    assert board.query("SELECT count(*) FROM questions")[0][0] == 0


def test_an_empty_question_is_refused(board: Board) -> None:
    board.sign_in()
    status, _, _ = board.post("/ask", text="   ")
    assert status == 303
    assert board.query("SELECT count(*) FROM questions")[0][0] == 0


def test_the_board_side_of_screens_never_imports_the_model() -> None:
    for name in ("catalog.py", "tools.py", "render.py", "store.py"):
        tree = ast.parse((REPO / "src/hugo/screens" / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("hugo.model"), (name, node.module)
    loaded = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, hugo.screens.render, hugo.screens.store, hugo.screens.tools; "
            "print([m for m in sys.modules if m.startswith('hugo.model')])",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert loaded.stdout.strip() == "[]"


def test_the_reply_skill_loads_and_its_examples_pass_the_check() -> None:
    skill = load_skill(REPO / "skills", REPLY_SKILL)
    assert skill.output_schema["required"] == ["reply"]
    assert skill.examples
    for example in skill.examples:
        assert reply_problems(example.output["reply"], example.input["found"]) == []


def test_the_screens_migration_keeps_every_event(tmp_path: Path) -> None:
    import sqlite3  # noqa: PLC0415

    from hugo.brain.db import SCHEMA_VERSION, migrate  # noqa: PLC0415

    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    migrate(conn, target=15)
    conn.executescript(
        """
        INSERT INTO runs (id, skill, started_at, finished_at, status, dry_run)
            VALUES ('r1', 'runtime', '2026-12-12T00:00:00Z', '2026-12-12T00:01:00Z', 'done', 1);
        INSERT INTO events (source, source_id, kind, status, run_id, created_at, not_before,
            updated_at, done_at) VALUES ('timer', 'm@1', 'money_daily', 'done', 'r1', 'x', 'x',
            'x', 'x');
        INSERT INTO events (source, source_id, kind, status, created_at, not_before, updated_at)
            VALUES ('timer', 'n@2', 'triage_nightly', 'pending', 'x', 'x', 'x');
        DELETE FROM events WHERE source_id = 'n@2';
        """
    )
    before = conn.execute("SELECT * FROM events").fetchall()
    assert migrate(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT * FROM events").fetchall() == before
    conn.execute(
        "INSERT INTO events (source, source_id, kind, status, created_at, not_before, "
        "updated_at) VALUES ('owner', 'question:1', 'ask_question', 'pending', 'x', 'x', 'x')"
    )
    # AUTOINCREMENT carried over: the deleted event's id is never reused.
    assert conn.execute("SELECT max(id) FROM events").fetchone()[0] == 3
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO questions (text, status, created_at) VALUES ('', 'pending', 'x')")


def test_the_sphere_turns_while_a_live_worker_answers(board: Board) -> None:
    import os  # noqa: PLC0415

    from hugo.runtime.store import take_lease  # noqa: PLC0415
    from tests.test_board import NOW as BOARD_NOW  # noqa: PLC0415

    brain = Brain.open(board.db)
    try:
        with brain.run("runtime", dry_run=True) as run:
            take_lease(brain, run, holder="w", pid=os.getpid(), seconds=90, now=BOARD_NOW)
    finally:
        brain.close()
    board.sign_in()
    _, headers, _ = board.post("/ask", text="What waits on me?")
    _, _, page = board.request("GET", headers["Location"])
    assert 'data-running="1"' in page
    assert 'data-mood="thinking"' in page  # Hugo glows ember and narrows its eyes
    assert "thinking · writing the reply" in page
    _, _, page = board.request("GET", headers["Location"] + "&all=1")
    assert "working on your question" in page  # the whole thread, under the question


def test_a_half_block_without_a_partner_spans_the_grid() -> None:
    from hugo.screens.render import _wide  # noqa: PLC0415

    data = Data(tool="metrics", title="x")
    kinds = ["summary", "stat_tiles", "comparison", "stat_tiles", "line_chart"]
    assert _wide([Block(k, data) for k in kinds]) == [False, False, False, False, True]
    assert _wide([Block(k, data) for k in kinds[1:]]) == [False, False, True, True]


def test_a_number_only_the_question_holds_is_not_a_fact() -> None:
    facts = {"Change in percent": "+11.8%"}
    text = "Your portfolio gained 40% this year."
    problems = reply_problems(text, [{"about": "Portfolio value, last 365 days", "figures": facts}])
    assert any("40" in p for p in problems)


def _answered(blocks: list[Block], summary: str | None = None) -> Question:
    return Question(
        1, "q", "answered", None, Answer("stack", blocks), summary, "2026-12-16", None, None
    )


def test_no_card_title_repeats() -> None:
    metrics = Data(tool="metrics", title="Portfolio metrics of Dec 16")
    metrics.stats = [Stat("Value", "$1.00")]
    history = Data(tool="value_history", title="Portfolio value, last 365 days")
    history.series = [("2025-12-16", 100.0), ("2026-12-16", 120.0)]
    history.series_text = ["Dec 16, 2025: $100.00", "Dec 16: $120.00"]
    blocks = [Block("summary", metrics), Block("line_chart", history), Block("stat_tiles", metrics)]
    html = answer_html(_answered(blocks, "The value is $1.00."))
    assert re.findall(r"<h3>([^<]*)</h3>", html) == [
        "Portfolio metrics of Dec 16",
        "Portfolio value, last 365 days",
    ]
    html = answer_html(_answered([Block("stat_tiles", metrics), Block("comparison", metrics)]))
    assert html.count("<h3>Portfolio metrics of Dec 16</h3>") == 1


def test_a_line_chart_is_the_money_tabs_chart_with_a_dollar_scale() -> None:
    history = Data(tool="value_history", title="Portfolio value")
    history.series = [("2025-12-16", 28604.01), ("2026-06-16", 29500.0), ("2026-12-16", 30627.02)]
    history.series_text = ["Dec 16, 2025: $28,604.01", "Jun 16: $29,500.00", "Dec 16: $30,627.02"]
    html = answer_html(_answered([Block("line_chart", history)]))
    assert 'class="hero-chart"' in html
    assert 'class="v-area"' in html
    assert 'class="v-dot"' in html
    assert re.search(r'<text class="axis"[^>]*>\$\d+(\.\d)?k</text>', html)  # round dollars
    assert ">Dec 16, 2025</text>" in html
    assert ">Dec 16, 2026</text>" in html
    assert "v-key" not in html  # one line needs no legend


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5, 6])
def test_metric_tiles_carry_their_count_so_rows_lay_out_evenly(count: int) -> None:
    metrics = Data(tool="metrics", title="m")
    metrics.stats = [Stat(f"s{i}", str(i)) for i in range(count)]
    html = answer_html(_answered([Block("stat_tiles", metrics)]))
    assert f'class="tiles n{count}"' in html
    css = (Path(__file__).resolve().parents[1] / "src/hugo/board/static/board.css").read_text()
    assert ".block .tiles { margin-bottom: 0; grid-template-columns: repeat(12," in css


# --- small talk ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Hello.", Chat.GREETING),
        ("Good morning, Hugo!", Chat.GREETING),
        ("Hello, one, two, three. Just testing.", Chat.TESTING),
        ("Can you hear me?", Chat.TESTING),
        ("Thanks!", Chat.THANKS),
        ("thank you so much", Chat.THANKS),
        ("Thanks, that's great!", Chat.THANKS),
        ("How are you?", Chat.HOW_ARE_YOU),
        ("What can you do?", Chat.CAPABILITIES),
        ("What can I ask you?", Chat.CAPABILITIES),
        ("hi, what's my latest email?", None),
        ("What's the weather?", None),
        ("thanks, now show my holdings", None),
    ],
)
def test_small_talk_is_spotted_only_when_every_word_is_small_talk(
    text: str, kind: Chat | None
) -> None:
    assert small_talk(text) == kind


def test_small_talk_replies_hold_no_figure_and_never_say_hugo() -> None:
    for reply in REPLIES.values():
        assert not re.search(r"\d", reply)
        assert "Hugo" not in reply
        assert reply.startswith(("Hi", "I", "You"))


def test_a_greeting_is_answered_by_code_without_the_model(
    world: Brain, screens_config: AppConfig, tmp_path: Path
) -> None:
    asked, ollama = answer_with(
        world, screens_config, tmp_path, "Hello, one, two, three. Just testing.", []
    )
    assert ollama.chats == []
    stored = question(world, asked)
    assert stored is not None
    assert stored.status == "answered"
    assert stored.answer is not None
    assert stored.answer.chat == "testing"
    assert stored.summary == REPLIES[Chat.TESTING]
    html = unescape(answer_html(stored))
    assert "loud and clear" in html
    assert "Things you can ask me" in html
    assert "can't answer" not in html
    assert "checked against" not in html  # code wrote it, not the model


# --- the conversation and its history ----------------------------------------------------------


def _answer_all(db: Path, *, chat: str | None = "greeting") -> None:
    """Answer every pending question as code does for small talk (or, with `chat=None`, as a
    plain answer), so a thread has replies."""
    brain = Brain.open(db)
    try:
        for (asked,) in brain.conn.execute("SELECT id FROM questions WHERE status = 'pending'"):
            with brain.run("screen-plan", dry_run=False) as run:
                store_answer(
                    brain,
                    run,
                    asked,
                    plan={"chat": chat} if chat else {"layout": "stack", "blocks": []},
                    answer=Answer("stack", [], chat=chat),
                    summary=f"Reply {asked}.",
                    now=NOW,
                )
    finally:
        brain.close()


def test_a_conversation_shows_every_turn_oldest_first(board: Board) -> None:
    board.sign_in()
    _, _, page = board.request("GET", "/ask")
    assert 'id="hugo"' in page  # nothing asked yet: the sphere
    assert "New chat" not in page
    board.post("/ask", text="First question")
    _answer_all(board.db)
    _, headers, _ = board.post("/ask", text="Second question")
    _answer_all(board.db)
    _, _, page = board.request("GET", headers["Location"] + "&all=1")
    assert page.index("First question") < page.index("Reply 1.") < page.index("Second question")
    assert page.index("Second question") < page.index("Reply 2.")
    assert 'id="hugo"' not in page
    assert "New chat" in page
    _, _, again = board.request("GET", "/ask")  # the same conversation, without an id
    assert "First question" in again
    assert "Reply 2." in again
    [(n,)] = board.query("SELECT count(DISTINCT conversation_id) FROM questions")
    assert n == 1


def test_only_a_greeting_that_opens_a_conversation_lists_what_to_ask(board: Board) -> None:
    board.sign_in()
    board.post("/ask", text="Hello")
    _answer_all(board.db)
    _, _, page = board.request("GET", "/ask?all=1")
    assert page.count("Things you can ask me") == 1  # the greeting that starts the thread
    board.post("/ask", text="Hi again")
    _answer_all(board.db)
    _, _, page = board.request("GET", "/ask?all=1")
    assert page.count("Things you can ask me") == 1  # a later greeting: the short reply only
    assert "Reply 2." in page
    board.post("/ask/new")
    board.post("/ask", text="How did last night's sort go?")
    _answer_all(board.db, chat=None)
    board.post("/ask", text="Thanks")
    _answer_all(board.db)
    _, _, page = board.request("GET", "/ask?all=1")
    assert "Reply 4." in page
    assert "Things you can ask me" not in page  # a greeting after a real question
    assert 'aria-label="Questions you can ask"' in page  # the chips stay above the composer


def test_new_chat_starts_fresh_and_history_reopens_the_old_one(board: Board) -> None:
    board.sign_in()
    board.post("/ask", text="About my <b>mail</b>")
    _answer_all(board.db)
    [(old,)] = board.query("SELECT conversation_id FROM questions")
    status, headers, _ = board.post("/ask/new")
    assert (status, headers["Location"]) == (303, "/ask")
    board.post("/ask/new")  # twice in a row starts only one empty conversation
    assert board.query("SELECT count(*) FROM conversations")[0][0] == 2
    _, _, page = board.request("GET", "/ask?all=1")
    assert 'id="hugo"' in page  # the fresh conversation is empty
    assert f'href="/ask?c={old}"' in page  # and the old one is in the history
    assert "About my &lt;b&gt;mail&lt;/b&gt;" in page
    assert "<b>mail" not in page
    board.post("/ask", text="About my money")
    _answer_all(board.db)
    _, _, page = board.request("GET", f"/ask?c={old}&all=1")
    assert "About my &lt;b&gt;mail&lt;/b&gt;</div>" in page
    assert "About my money</div>" not in page
    assert f'name="conversation" value="{old}"' in page
    board.post("/ask", text="Back to mail", conversation=str(old))
    rows = board.query("SELECT text FROM questions WHERE conversation_id = ? ORDER BY id", old)
    assert [r[0] for r in rows] == ["About my <b>mail</b>", "Back to mail"]
    status, _, _ = board.request("POST", "/ask/new", {"text": "x"})
    assert status == 403  # no CSRF token


def test_history_logs_only_ids(board: Board) -> None:
    board.sign_in()
    board.post("/ask", text="A private question")
    board.post("/ask/new")
    board.post("/ask", text="Another private one")
    logged = " ".join(r[0] for r in board.query("SELECT data FROM raw_log"))
    refs = [r[0] for r in board.query("SELECT item_ref FROM raw_log WHERE item_ref LIKE 'conv%'")]
    assert "private" not in logged
    assert refs
    assert all(re.fullmatch(r"conversation:\d+", r) for r in refs)


def test_the_conversations_migration_keeps_old_questions_together(tmp_path: Path) -> None:
    import sqlite3  # noqa: PLC0415

    from hugo.brain.db import SCHEMA_VERSION, migrate  # noqa: PLC0415

    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    migrate(conn, target=18)
    conn.executescript(
        """
        INSERT INTO questions (text, status, created_at) VALUES ('one', 'pending', '2026-12-01');
        INSERT INTO questions (text, status, created_at) VALUES ('two', 'pending', '2026-12-02');
        """
    )
    assert migrate(conn) == SCHEMA_VERSION
    assert conn.execute("SELECT id, started_at FROM conversations").fetchall() == [
        (1, "2026-12-01")
    ]
    assert conn.execute("SELECT DISTINCT conversation_id FROM questions").fetchall() == [(1,)]
    empty = sqlite3.connect(tmp_path / "new.db", isolation_level=None)
    migrate(empty)
    assert empty.execute("SELECT count(*) FROM conversations").fetchone()[0] == 0


# --- Hugo's page: the last exchanges, the reply line, and the card ------------------------------


def _answer_with_cards(db: Path, summary: str) -> None:
    """Answer every pending question with a table, as a checked answer is stored."""
    table = Data(tool="applications", title="Job applications", columns=["Company", "Stage"])
    table.rows = [["Northwind <b>Talent</b>", "Interviewing"]]
    brain = Brain.open(db)
    try:
        for (asked,) in brain.conn.execute("SELECT id FROM questions WHERE status = 'pending'"):
            with brain.run("screen-plan", dry_run=False) as run:
                store_answer(
                    brain,
                    run,
                    asked,
                    plan={"layout": "stack", "blocks": []},
                    answer=Answer("stack", [Block("table", table)]),
                    summary=summary,
                    now=NOW,
                )
    finally:
        brain.close()


def test_hugos_page_shows_no_reply_until_a_checked_one_is_stored(board: Board) -> None:
    board.sign_in()
    _, headers, _ = board.post("/ask", text="Where do my applications stand?")
    [(asked,)] = board.query("SELECT id FROM questions")
    _, _, page = board.request("GET", headers["Location"])
    assert f'data-pending="{asked}"' in page  # board.js looks for the reply
    assert '<noscript><meta http-equiv="refresh"' in page  # and without it, the page does
    assert '<div class="r hu work">' in page
    assert "Working…" in page
    assert 'id="rcard"' not in page
    # The question's only reply text is the status: what the worker writes stays unseen
    # until it is stored, which happens only after its checks passed.
    _, _, status = board.request("GET", f"/ask/voice/status?id={asked}")
    assert json.loads(status) == {"status": "pending", "found": False}
    _answer_with_cards(board.db, "You have one application in interviews.")
    _, _, page = board.request("GET", headers["Location"])
    assert "data-pending" not in page
    assert "Working…" not in page
    assert '<span class="rl">You have one application in interviews.</span>' in page
    assert "<noscript>" not in page


def test_the_figures_show_while_the_reply_is_still_being_written(board: Board) -> None:
    board.sign_in()
    _, headers, _ = board.post("/ask", text="Where do my applications stand?")
    [(asked,)] = board.query("SELECT id FROM questions")
    table = Data(tool="applications", title="Job applications", columns=["Company", "Stage"])
    table.rows = [["Northwind <b>Talent</b>", "Interviewing"]]
    brain = Brain.open(board.db)
    try:
        with brain.run("screen-plan", dry_run=False) as run:
            store_found(brain, run, asked, Answer("stack", [Block("table", table)]))
    finally:
        brain.close()
    _, _, status = board.request("GET", f"/ask/voice/status?id={asked}")
    assert json.loads(status) == {"status": "pending", "found": True}  # never the text itself
    _, _, page = board.request("GET", headers["Location"])
    assert f'data-pending="{asked}"' in page
    assert "Working…" in page
    card = page[page.index('<section class="rcard"') :]
    assert "Northwind &lt;b&gt;Talent&lt;/b&gt;" in card
    _answer_with_cards(board.db, "You have one application in interviews.")
    [row] = board.query("SELECT status, found FROM questions")
    assert tuple(row) == ("answered", None)


def test_an_answer_with_blocks_gets_a_card_with_a_close_button(board: Board) -> None:
    board.sign_in()
    board.post("/ask", text="Hello")
    _answer_all(board.db)
    _, _, page = board.request("GET", "/ask")
    assert 'id="rcard"' not in page  # a small answer is its reply line only
    assert "show-card" not in page
    board.post("/ask", text="Show my applications")
    _answer_with_cards(board.db, "Here they are.")
    _, _, page = board.request("GET", "/ask")
    card = page[page.index('<section class="rcard"') :]
    assert 'id="rcard-x" aria-label="Close the card"' in card
    assert '<h2 id="rcard-t">Job applications</h2>' in card
    assert "Northwind &lt;b&gt;Talent&lt;/b&gt;" in card
    assert "<b>Talent" not in page
    assert '<button class="show-card"' in page  # reopens it once closed


def test_hugos_page_shows_only_the_last_two_exchanges(board: Board) -> None:
    board.sign_in()
    for text in ("First question", "Second question", "Third question"):
        board.post("/ask", text=text)
        _answer_all(board.db)
    [(conversation,)] = board.query("SELECT DISTINCT conversation_id FROM questions")
    _, _, page = board.request("GET", "/ask")
    assert "First question" not in page
    assert page.index('<div class="ex old"') < page.index("Second question")
    assert page.index("Second question") < page.index('<div class="ex"') < page.index("Third")
    assert f'href="/ask?all=1&amp;c={conversation}"' in page  # History: the whole thread
    _, _, full = board.request("GET", f"/ask?all=1&c={conversation}")
    assert "First question" in full
    assert "New chat" in full


def test_each_of_the_last_two_exchanges_shows_its_own_reply(board: Board) -> None:
    """Each question in the strip carries the reply stored for it, never its neighbour's, on
    the page and on the copy board.js fetches for one question (`/ask?id=`)."""
    board.sign_in()
    for text in ("Where do my applications stand?", "Anything overdue?"):
        board.post("/ask", text=text)
        _answer_all(board.db, chat=None)  # each reply says its own question's id
    asked = dict(board.query("SELECT text, id FROM questions"))
    assert len(asked) == 2
    for path in ("/ask", f"/ask?id={max(asked.values())}"):
        _, _, page = board.request("GET", path)
        strip = page[page.index('<section class="strip"') :]
        strip = strip[: strip.index("</section>")]
        exchanges = re.findall(
            r'<div class="ex(?: old)?" data-q="(\d+)">(.*?)</p></div></div>', strip
        )
        assert len(exchanges) == 2, path
        for qid, body in exchanges:
            text = next(t for t, i in asked.items() if i == int(qid))
            assert f"<span>{escape(text)}</span>" in body, path
            assert f'<span class="rl">Reply {qid}.</span>' in body, path


# --- follow-ups --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "before"),
    [
        ("What about Roth?", ["What is in my brokerage account?"]),
        ("What needs me today?", []),  # a new topic is planned alone
    ],
)
def test_only_a_question_that_leans_is_planned_with_the_one_before(
    world: Brain, screens_config: AppConfig, tmp_path: Path, text: str, before: list[str]
) -> None:
    with world.run("screen-plan", dry_run=False) as run:
        first = add_question(world, run, "What is in my brokerage account?", now=NOW)
        store_answer(
            world, run, first, plan={}, answer=Answer("stack", []), summary="SECRET", now=NOW
        )
    said = json.dumps({"reply": "Here it is."})
    answers: list[str | dict[str, Any]] = [
        plan(block("table", "holdings", account="brokerage")),
        said,
    ]
    if not before:  # "brokerage" is not in its own words, so it may not be used
        answers = [answers[0]] * 3
    asked, ollama = answer_with(world, screens_config, tmp_path, text, answers)
    sent = ollama.chats[0]["messages"][-1]["content"]
    assert ("What is in my brokerage account?" in sent) == bool(before)
    assert "SECRET" not in everything_sent(ollama)
    found = question(world, asked)
    assert found is not None
    assert found.status == ("answered" if before else "refused")


def test_what_a_question_leans_on() -> None:
    for text in ("What about Roth?", "And last month?", "Roth IRA", "Which of those are new?"):
        assert leans(text), text
    for text in ("What needs me today?", "How is my portfolio doing?", "What's my latest email?"):
        assert not leans(text), text


def test_a_question_leans_on_questions_only_two_at_most_and_none_old(world: Brain) -> None:
    def ask(text: str, minutes: int, **extra: Any) -> int:
        with world.run("screen-plan", dry_run=False) as run:
            at = NOW + timedelta(minutes=minutes)
            asked = add_question(world, run, text, now=at)
            if extra:
                store_answer(
                    world, run, asked, plan={}, answer=Answer("stack", [], **extra), summary=None,
                    now=at,
                )  # fmt: skip
        return asked

    for n, text in enumerate(("one", "two", "three")):
        ask(text, n)
    ask("hello", 3, chat="greeting")
    ask("open Paint", 4, task=1)
    for minutes, before in ((5, ["two", "three"]), (50, [])):
        found = question(world, ask("What about Roth?", minutes))
        assert found is not None
        assert just_before(world, found) == before


def test_the_follow_set_loads_and_its_topics_lean_or_not() -> None:
    found = load_questions(REPO / "evals" / "screen-questions" / "follow.json")
    assert all(q.before for q in found)
    assert all(leans(q.question) for q in found if q.group == "leans")
