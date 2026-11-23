"""The lead and subagent views: chat, activity, and the read-only subagent page."""

import json
from pathlib import Path

import pytest

from back_office.admin.chat import Chat, ChatMessage, Dispatch, Role, read_chat, write_chat
from back_office.admin.decisions import Choice
from back_office.admin.service import NotFoundError
from back_office.logs import StepStatus, StepType
from back_office.tasks import BriefAuthor, TaskStatus
from tests.admin_world import HOSTILE, World, make_world, serving

NEEDS_YOU = "20260101-100000-aaaaaaaa"
RUNNING = "20260101-100001-bbbbbbbb"
DONE = "20260101-100002-cccccccc"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


@pytest.fixture
def chat_world(tmp_path: Path) -> World:
    return make_world(tmp_path, chat_path=tmp_path / "data" / "chat.jsonl")


def chat_path(world: World) -> Path:
    return world.root / "data" / "chat.jsonl"


# ---- the chat file ------------------------------------------------------------------------


def test_a_chat_round_trips_through_its_file(tmp_path: Path) -> None:
    messages = [
        ChatMessage(Role.CAPTAIN, "Sort my mail.", "2026-01-01T10:00:00.000+00:00"),
        ChatMessage(
            Role.LEAD,
            "On it.",
            "2026-01-01T10:00:01.000+00:00",
            dispatches=(Dispatch("mail", "sort unread", RUNNING),),
            approval_task_id=NEEDS_YOU,
        ),
    ]
    write_chat(tmp_path / "chat.jsonl", messages)
    assert read_chat(tmp_path / "chat.jsonl") == Chat(tuple(messages), 0)


def test_a_missing_chat_file_is_an_empty_chat(tmp_path: Path) -> None:
    assert read_chat(tmp_path / "nope.jsonl") == Chat((), 0)


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        "[]",
        '{"role": "stranger", "text": "hi", "timestamp": "t"}',
        '{"role": "lead", "text": 5, "timestamp": "t"}',
        '{"role": "lead", "text": "hi", "timestamp": "t", "dispatches": "x"}',
        '{"role": "lead", "text": "hi", "timestamp": "t", "dispatches": [{"label": "x"}]}',
        '{"role": "lead", "text": "hi", "timestamp": "t", "approval_task_id": 3}',
    ],
)
def test_a_damaged_chat_line_is_counted_and_skipped(tmp_path: Path, line: str) -> None:
    path = tmp_path / "chat.jsonl"
    good = ChatMessage(Role.LEAD, "Still here.", "t")
    path.write_text(f"{line}\n{good.to_json()}\n", encoding="utf-8")
    assert read_chat(path) == Chat((good,), 1)


def test_a_huge_chat_file_is_refused_not_loaded(tmp_path: Path) -> None:
    path = tmp_path / "chat.jsonl"
    path.write_text("x" * 2_000_000, encoding="utf-8")
    chat = read_chat(path)
    assert chat.messages == ()
    assert chat.problem is not None
    assert "larger" in chat.problem


# ---- the chat view ------------------------------------------------------------------------


def test_without_a_lead_the_chat_is_empty_and_lists_what_waits_on_you(world: World) -> None:
    world.add_task("20260101-100005-eeeeeeee", TaskStatus.NEEDS_YOU, created_at="2026-01-02")
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU, title=HOSTILE)
    world.add_task("20260101-100003-dddddddd", TaskStatus.NEEDS_YOU)
    world.service.decide("20260101-100003-dddddddd", Choice.APPROVE, "20260101-100003-dddddddd")
    chat = world.service.chat()
    assert chat["available"] is False
    assert chat["messages"] == []
    assert [w["task_id"] for w in chat["waiting"]] == [NEEDS_YOU, "20260101-100005-eeeeeeee"]
    assert chat["waiting"][0]["card"]["title"] == HOSTILE
    assert chat["waiting"][0]["decision_block"] is None


def test_dispatch_and_approval_states_come_from_the_task_records(chat_world: World) -> None:
    chat_world.add_task(RUNNING, TaskStatus.RUNNING, agent="mail")
    chat_world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU, agent="mail")
    message = ChatMessage(
        Role.LEAD,
        HOSTILE,
        "2026-01-01T10:00:01.000+00:00",
        dispatches=(
            Dispatch("mail", "sort unread", RUNNING),
            Dispatch("files", "find it", "20990101-000000-gone0000"),
        ),
        approval_task_id=NEEDS_YOU,
    )
    write_chat(chat_path(chat_world), [message])
    (shown,) = chat_world.service.chat()["messages"]
    assert shown["text"] == HOSTILE
    running, missing = shown["dispatches"]
    assert (running["display_name"], running["status"], running["task_exists"]) == (
        "Mail",
        "running",
        True,
    )
    assert (missing["status"], missing["task_exists"]) == (None, False)
    assert shown["approval"]["card"]["status"] == "needs_you"
    assert shown["approval"]["card"]["decision"] is None
    chat_world.service.decide(NEEDS_YOU, Choice.REJECT, NEEDS_YOU)
    (shown,) = chat_world.service.chat()["messages"]
    assert shown["approval"]["card"]["decision"]["choice"] == "reject"


def test_an_approval_for_a_missing_task_says_so(chat_world: World) -> None:
    write_chat(chat_path(chat_world), [ChatMessage(Role.LEAD, "x", "t", approval_task_id="../x")])
    (shown,) = chat_world.service.chat()["messages"]
    assert shown["approval"]["readable"] is False
    assert shown["approval"]["problem"] == "this task does not exist"


def test_the_lead_row_shows_the_latest_message(chat_world: World) -> None:
    write_chat(
        chat_path(chat_world),
        [
            ChatMessage(Role.CAPTAIN, "first", "t1"),
            ChatMessage(Role.LEAD, "Done,\nall of it.", "t2"),
        ],
    )
    lead = chat_world.service.overview()["lead"]
    assert lead == {
        "name": "Hugo",
        "chat_available": True,
        "latest_at": "t2",
        "preview": "Done, all of it.",
    }


# ---- activity -----------------------------------------------------------------------------


def test_activity_with_an_empty_log_has_guardrails_and_no_request(world: World) -> None:
    activity = world.service.activity()
    assert activity["request_id"] is None
    assert activity["steps"] == []
    assert activity["guardrails"] == [
        "Step limit 8",
        "Up to 2 retries",
        "Subagents read-only",
        "You approve writes",
    ]


def test_activity_follows_the_newest_request_across_its_tasks(world: World) -> None:
    world.add_task("20260101-090000-oldoldol", request_id="req-old", brief_by=BriefAuthor.CAPTAIN)
    world.add_task(
        DONE,
        agent="files",
        title="Find it",
        request_id="req-new",
        brief_by=BriefAuthor.LEAD,
        steps=False,
    )
    world.add_step(DONE, request_id="req-new", step_type=StepType.TOOL_CALL)
    world.add_step(DONE, request_id="req-new", step_type=StepType.DONE_CHECK, output="accepted")
    world.add_task(
        NEEDS_YOU,
        TaskStatus.NEEDS_YOU,
        agent="mail",
        title="Reply",
        request_id="req-new",
        brief_by=BriefAuthor.LEAD,
        steps=False,
    )
    world.add_step(NEEDS_YOU, request_id="req-new", step_type=StepType.DONE_CHECK)
    world.add_task(
        RUNNING,
        TaskStatus.RUNNING,
        agent="projects",
        title="Invoices",
        request_id="req-new",
        brief_by=BriefAuthor.LEAD,
    )
    activity = world.service.activity()
    assert activity["request_id"] == "req-new"
    assert activity["guardrails"][-1] == "Logged under req-new"
    steps = {s["key"]: s for s in activity["steps"]}
    assert steps["briefs"]["label"] == "3 briefs from Hugo"
    assert steps[f"task-{DONE}"]["state"] == "done"
    assert steps[f"task-{DONE}"]["label"] == "Files: Find it"
    assert steps[f"task-{RUNNING}"]["state"] == "waiting"
    assert steps["done-check"]["state"] == "waiting"
    assert steps["done-check"]["detail"] == "passed for 2 of 3"
    assert steps["approval"]["state"] == "waiting"
    assert steps["approval"]["task_id"] == NEEDS_YOU
    world.service.decide(NEEDS_YOU, Choice.APPROVE, "req-new")
    steps = {s["key"]: s for s in world.service.activity()["steps"]}
    assert (steps["approval"]["state"], steps["approval"]["detail"]) == ("done", "You allowed")
    assert "plan" not in steps  # nothing records a plan before the lead exists


def test_activity_skips_requests_without_a_task_folder(world: World) -> None:
    world.add_task(DONE, request_id="req-task")
    world.add_gmail_status_run()  # logged later, but it has no task folder
    assert world.service.activity()["request_id"] == "req-task"


def test_activity_marks_a_failed_task_and_a_brief_written_by_the_captain(world: World) -> None:
    world.add_task(DONE, TaskStatus.FAILED, brief_by=BriefAuthor.CAPTAIN)
    steps = {s["key"]: s for s in world.service.activity()["steps"]}
    assert steps["briefs"]["label"] == "1 brief from you"
    assert steps[f"task-{DONE}"]["state"] == "failed"
    assert steps["done-check"]["state"] == "failed"


# ---- the subagent page --------------------------------------------------------------------


def test_the_subagent_page_shows_its_latest_brief_work_result_and_history(world: World) -> None:
    world.add_task(
        "20260101-090000-oldoldol", agent="mail", title="Older run", request_id="req-old"
    )
    world.add_task(
        DONE,
        agent="mail",
        title=HOSTILE,
        summary=HOSTILE,
        evidence=(("inbox/urgent.txt", HOSTILE),),
        request_id="req-new",
        brief_by=BriefAuthor.LEAD,
        steps=False,
    )
    world.add_step(
        DONE,
        request_id="req-new",
        step_type=StepType.TOOL_CALL,
        input={"name": "read_text_file", "arguments": {"path": "inbox/urgent.txt"}},
    )
    world.add_step(
        DONE, request_id="req-new", step_type=StepType.DONE_CHECK, status=StepStatus.REJECTED
    )
    world.add_step(DONE, request_id="req-new", step_type=StepType.DONE_CHECK)
    page = world.service.subagent("mail")
    assert (page["display_name"], page["state"], page["runs"]) == ("Mail", "done", 2)
    latest = page["latest"]
    assert latest["card"]["id"] == DONE
    assert latest["brief"]["goal"] == HOSTILE
    assert latest["brief"]["written_by"] == "lead"
    assert latest["tool_calls"] == [
        {"label": "read_text_file inbox/urgent.txt", "status": "ok", "line_no": 2}
    ]
    assert latest["done_check"] == "passed"
    assert latest["result"]["summary"] == HOSTILE
    assert latest["result"]["evidence"] == {"source": "inbox/urgent.txt", "quote": HOSTILE}
    assert page["allowed_tools"] == [{"name": "read_text_file", "read_only": True}]
    assert page["read_only"] is True
    assert page["model"] == "m"
    assert [r["id"] for r in page["recent_runs"]] == [DONE, "20260101-090000-oldoldol"]
    assert [r["request_id"] for r in page["recent_runs"]] == ["req-new", "req-old"]
    assert page["limits"] == [
        "8 model calls",
        "10,000 tokens",
        "Up to 2 retries",
        "Repeated calls: 1",
    ]


def test_the_page_and_row_focus_the_task_waiting_on_you_not_a_newer_done_one(
    world: World,
) -> None:
    world.add_task(NEEDS_YOU, TaskStatus.NEEDS_YOU, agent="mail", title="Send the reply")
    world.add_task(DONE, agent="mail", title="Sort unread")
    page = world.service.subagent("mail")
    assert (page["state"], page["waiting"]) == ("waiting", 1)
    assert page["latest_task_id"] == NEEDS_YOU
    assert page["preview"] == "Send the reply"
    assert page["latest"]["card"]["id"] == NEEDS_YOU
    assert [run["id"] for run in page["recent_runs"]] == [DONE, NEEDS_YOU]
    row = next(r for r in world.service.overview()["subagents"] if r["name"] == "mail")
    assert (row["latest_task_id"], row["preview"]) == (NEEDS_YOU, "Send the reply")


def test_a_task_from_before_briefs_were_stored_has_no_brief_and_no_tools(world: World) -> None:
    world.add_task(RUNNING, TaskStatus.RUNNING, agent="subagent")
    page = world.service.subagent("subagent")
    assert page["latest"]["brief"] is None
    assert page["latest"]["result"] is None
    assert page["latest"]["done_check"] is None
    assert page["allowed_tools"] == []
    assert page["read_only"] is None
    assert world.service.task_detail(RUNNING)["brief"] is None


def test_a_task_record_that_stores_the_old_minion_name_still_displays(world: World) -> None:
    # Old records are left as they are: "minion" is only ever read here, never written.
    world.add_task(RUNNING, TaskStatus.RUNNING, agent="minion")
    assert "minion" in [r["name"] for r in world.service.overview()["subagents"]]
    page = world.service.subagent("minion")
    assert page["latest_task_id"] == RUNNING
    assert world.service.task_detail(RUNNING)["card"]["agent"] == "minion"


def test_an_unknown_subagent_is_not_found(world: World) -> None:
    world.add_task(DONE, agent="mail")
    for name in ("files", "", "../mail", "Mail"):
        with pytest.raises(NotFoundError):
            world.service.subagent(name)


def test_the_task_detail_carries_the_stored_brief(world: World) -> None:
    world.add_task(DONE, brief_by=BriefAuthor.CAPTAIN, title="Find the date")
    brief = world.service.task_detail(DONE)["brief"]
    assert brief == {
        "goal": "Find the date",
        "ids": ["notes.txt"],
        "allowed_tools": ["read_text_file"],
        "done_criteria": "A quote.",
        "written_by": "captain",
        "tools": [{"name": "read_text_file", "read_only": True}],
    }


def test_a_damaged_stored_brief_reads_as_not_recorded(world: World) -> None:
    folder = world.add_task(DONE, brief_by=BriefAuthor.LEAD)
    meta = json.loads((folder / "meta.json").read_text())
    meta["brief"]["written_by"] = "<script>"
    (folder / "meta.json").write_text(json.dumps(meta))
    assert world.service.task_detail(DONE)["brief"] is None


# ---- over HTTP ----------------------------------------------------------------------------


def test_the_new_views_are_served_as_escaped_json(chat_world: World) -> None:
    chat_world.add_task(DONE, agent="mail box", title=HOSTILE)
    write_chat(chat_path(chat_world), [ChatMessage(Role.LEAD, HOSTILE, "t")])
    with serving(chat_world) as client:
        for path in ("/api/chat", "/api/activity", "/api/subagents/mail%20box"):
            reply = client.get(path)
            assert reply.status == 200, path
            assert b"<" not in reply.body
            assert reply.headers["Content-Type"] == "application/json"
        assert client.get("/api/subagents/mail%20box").json()["display_name"] == "Mail box"
        assert client.get("/api/subagents/nobody").status == 404
        assert client.get("/api/subagents/a/b").status == 404
        assert client.post("/api/chat", {}).status == 404
