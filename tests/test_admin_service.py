"""The read-only views: columns, cards, details, and tolerance of damaged records."""

import json
from pathlib import Path

import pytest

from back_office.admin.decisions import Choice
from back_office.admin.server import dumps_json
from back_office.admin.service import (
    CARDS_PER_COLUMN,
    COLUMNS,
    LOG_ROWS,
    DecisionRefusedError,
    NotFoundError,
)
from back_office.logs import StepType
from back_office.tasks import TaskStatus
from tests.admin_world import World, make_world


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def column(overview: dict, key: str) -> dict:  # type: ignore[type-arg]
    return next(c for c in overview["columns"] if c["key"] == key)


def test_the_board_has_four_columns_in_order_and_an_empty_store_is_fine(world: World) -> None:
    overview = world.service.overview()
    assert [c["label"] for c in overview["columns"]] == ["Working", "Needs you", "Done", "Failed"]
    assert all(c["cards"] == [] and c["total"] == 0 for c in overview["columns"])
    assert overview["needs_you_count"] == 0
    assert overview["subagents"] == []
    assert overview["lead_name"] == "Hugo"


def test_missing_state_folder_is_an_empty_board(tmp_path: Path) -> None:
    service = make_world(tmp_path / "x").service
    (tmp_path / "x" / "state").rmdir()
    assert service.overview()["columns"][0]["cards"] == []


def test_each_task_lands_in_the_column_for_its_status(world: World) -> None:
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.RUNNING)
    world.add_task("20260101-100001-bbbbbbbb", TaskStatus.NEEDS_YOU)
    world.add_task("20260101-100002-cccccccc", TaskStatus.DONE)
    world.add_task("20260101-100003-dddddddd", TaskStatus.FAILED)
    overview = world.service.overview()
    ids = {c["key"]: [card["id"] for card in c["cards"]] for c in overview["columns"]}
    assert ids == {
        "working": ["20260101-100000-aaaaaaaa"],
        "needs_you": ["20260101-100001-bbbbbbbb"],
        "done": ["20260101-100002-cccccccc"],
        "failed": ["20260101-100003-dddddddd"],
    }
    assert overview["needs_you_count"] == 1


def test_every_task_status_has_exactly_one_column() -> None:
    assert sorted(status for _, _, status in COLUMNS) == sorted(TaskStatus)


def test_a_card_shows_title_id_agent_and_a_one_line_summary(world: World) -> None:
    world.add_task(
        "20260101-100000-aaaaaaaa",
        title="Find the launch date",
        agent="file-reader",
        summary="The launch is\non Friday.",
    )
    card = column(world.service.overview(), "done")["cards"][0]
    assert card["title"] == "Find the launch date"
    assert card["id"] == "20260101-100000-aaaaaaaa"
    assert card["agent"] == "file-reader"
    assert card["summary"] == "The launch is on Friday."


def test_a_long_summary_is_cut_for_the_card_but_complete_in_the_detail(world: World) -> None:
    long_summary = " ".join(["word"] * 90)
    world.add_task("20260101-100000-aaaaaaaa", summary=long_summary)
    card = column(world.service.overview(), "done")["cards"][0]
    assert len(card["summary"]) <= 240
    assert card["summary"].endswith("…")
    detail = world.service.task_detail("20260101-100000-aaaaaaaa")
    assert detail["card"]["summary"] == card["summary"]


def test_a_task_without_a_title_gets_a_placeholder(world: World) -> None:
    world.add_task("20260101-100000-aaaaaaaa", title="")
    assert column(world.service.overview(), "done")["cards"][0]["title"] == "Untitled task"


def test_only_this_many_cards_are_sent_per_column_but_the_total_is_true(world: World) -> None:
    for i in range(130):
        world.add_task(f"20260101-100000-{i:08d}", steps=False)
    done = column(world.service.overview(), "done")
    assert done["total"] == 130
    assert len(done["cards"]) == 100
    assert done["cards"][0]["id"] == "20260101-100000-00000129"  # newest first


def test_each_subagent_in_the_records_gets_one_row_with_its_latest_task(world: World) -> None:
    task = "20260101-100002-aaaaaaaa"
    world.add_task("20260101-100000-cccccccc", agent="files", title="Older")
    world.add_task(task, TaskStatus.RUNNING, agent="files", title="Newest", steps=False)
    world.add_step(task, step=1, step_type=StepType.MODEL_CALL, output={"content": "hi"})
    world.add_step(task, step=2)
    world.add_task("20260101-100001-bbbbbbbb", agent="mail")
    rows = world.service.overview()["subagents"]
    assert [r["name"] for r in rows] == ["files", "mail"]  # the most recently started first
    files = rows[0]
    assert files["display_name"] == "Files"
    assert files["state"] == "working"
    assert files["preview"] == "Newest"
    assert files["latest_task_id"] == task
    assert (files["step"], files["max_steps"]) == (2, 8)


@pytest.mark.parametrize(
    ("statuses", "decided", "state", "waiting"),
    [
        ([TaskStatus.DONE], False, "done", 0),
        ([TaskStatus.FAILED], False, "failed", 0),
        ([TaskStatus.DONE, TaskStatus.RUNNING], False, "working", 0),
        ([TaskStatus.RUNNING, TaskStatus.NEEDS_YOU, TaskStatus.NEEDS_YOU], False, "waiting", 2),
        ([TaskStatus.NEEDS_YOU], True, "idle", 0),
        ([TaskStatus.RUNNING, TaskStatus.NEEDS_YOU], True, "working", 0),
    ],
)
def test_a_subagents_status_puts_you_first_then_work_then_its_latest_outcome(
    world: World, statuses: list[TaskStatus], decided: bool, state: str, waiting: int
) -> None:
    for number, status in enumerate(statuses):
        task = f"20260101-10000{number}-aaaaaaaa"
        world.add_task(task, status, agent="mail")
        if decided and status is TaskStatus.NEEDS_YOU:
            world.service.decide(task, Choice.APPROVE, task)
    (row,) = world.service.overview()["subagents"]
    assert (row["state"], row["waiting"]) == (state, waiting)


def test_next_decision_is_the_oldest_undecided_task_that_needs_you(world: World) -> None:
    assert world.service.overview()["next_decision"] is None
    world.add_task("20260101-100003-dddddddd", TaskStatus.NEEDS_YOU)
    world.add_task("20260101-100001-bbbbbbbb", TaskStatus.NEEDS_YOU)
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.DONE)
    assert world.service.overview()["next_decision"] == "20260101-100001-bbbbbbbb"
    world.service.decide("20260101-100001-bbbbbbbb", Choice.REJECT, "20260101-100001-bbbbbbbb")
    assert world.service.overview()["next_decision"] == "20260101-100003-dddddddd"


def test_the_overview_names_the_lead_and_both_models(world: World) -> None:
    overview = world.service.overview()
    assert overview["lead"] == {
        "name": "Hugo",
        "chat_available": False,
        "latest_at": None,
        "preview": None,
    }
    assert overview["models"] == {"subagent": "m", "lead": None}


# ---- the detail panel ---------------------------------------------------------------------


def test_detail_has_evidence_quotes_and_a_timeline_from_the_step_log(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(
        task,
        summary="Done.",
        details="Because.",
        evidence=(("a.txt", "first quote"), ("b.txt", "second quote")),
        steps=False,
    )
    world.add_step(task, step=1, step_type=StepType.MODEL_CALL, output={"content": "x"})
    world.add_step(task, step=1, step_type=StepType.TOOL_CALL)
    world.add_step("someone-else")
    detail = world.service.task_detail(task)
    assert detail["readable"] is True
    assert detail["evidence"] == [
        {"source": "a.txt", "quote": "first quote"},
        {"source": "b.txt", "quote": "second quote"},
    ]
    assert detail["details"] == "Because."
    assert [s["step_type"] for s in detail["timeline"]] == ["model_call", "tool_call"]
    assert detail["timeline_total"] == 2


def test_detail_of_an_unknown_or_dangerous_id_is_not_found(world: World) -> None:
    for bad in ("nope", "../state", "..", "a/b", "", ".hidden", "x" * 200):
        with pytest.raises(NotFoundError):
            world.service.task_detail(bad)


# ---- damaged records ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "meta_text",
    [
        "",
        "{not json",
        "[]",
        '"text"',
        "null",
        '{"status": "exploded"}',
        '{"status": 5}',
        '{"status": "done", "title": 12}',
        '{"status": "done", "finished_at": 3}',
        '{"status": "done", "failure_reason": []}',
    ],
)
def test_a_bad_meta_json_is_shown_as_unreadable_and_the_rest_still_works(
    world: World, meta_text: str
) -> None:
    world.add_task("20260101-100000-aaaaaaaa")
    bad = world.add_task("20260101-100001-bbbbbbbb")
    (bad / "meta.json").write_text(meta_text, encoding="utf-8")
    overview = world.service.overview()
    assert [t["id"] for t in overview["unreadable_tasks"]] == ["20260101-100001-bbbbbbbb"]
    assert column(overview, "done")["total"] == 1
    detail = world.service.task_detail("20260101-100001-bbbbbbbb")
    assert detail["readable"] is False
    assert detail["problem"]


def test_a_task_folder_without_meta_json_is_unreadable(world: World) -> None:
    (world.state_dir / "20260101-100000-aaaaaaaa").mkdir()
    (problem,) = world.service.overview()["unreadable_tasks"]
    assert "missing" in problem["problem"]


def test_meta_with_bytes_that_are_not_utf8_is_unreadable(world: World) -> None:
    folder = world.add_task("20260101-100000-aaaaaaaa")
    (folder / "meta.json").write_bytes(b"\xff\xfe\x00{")
    assert len(world.service.overview()["unreadable_tasks"]) == 1


def test_a_missing_or_empty_result_md_still_gives_a_card(world: World) -> None:
    folder = world.add_task("20260101-100000-aaaaaaaa")
    (folder / "result.md").unlink()
    card = column(world.service.overview(), "done")["cards"][0]
    assert card["summary"] is None
    assert "missing" in card["summary_note"]
    detail = world.service.task_detail("20260101-100000-aaaaaaaa")
    assert detail["readable"] is True
    assert "missing" in detail["result_problem"]
    (folder / "result.md").write_text("", encoding="utf-8")
    assert column(world.service.overview(), "done")["cards"][0]["summary_note"]


def test_a_huge_result_md_is_refused_not_loaded(world: World) -> None:
    folder = world.add_task("20260101-100000-aaaaaaaa")
    (folder / "result.md").write_text("x" * 2_000_000, encoding="utf-8")
    assert "larger" in world.service.task_detail("20260101-100000-aaaaaaaa")["result_problem"]


def test_a_damaged_evidence_section_keeps_every_line_visible(world: World) -> None:
    folder = world.add_task("20260101-100000-aaaaaaaa")
    (folder / "result.md").write_text(
        "Summary.\n\n## Details\n\nd\n\n## Evidence\n\n- `a.txt`: good\nrandom line\n",
        encoding="utf-8",
    )
    evidence = world.service.task_detail("20260101-100000-aaaaaaaa")["evidence"]
    assert evidence == [
        {"source": "a.txt", "quote": "good"},
        {"source": None, "quote": "random line"},
    ]


def test_bad_log_lines_are_unreadable_entries_not_errors(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task)
    world.append_raw_log("not json at all\n")
    world.append_raw_log('{"task_id": "20260101-100000-aaaaaaaa"}\n')
    world.append_raw_log("[1, 2]\n")
    world.append_raw_log(
        json.dumps(
            {
                "request_id": 1,
                "task_id": task,
                "timestamp": "t",
                "agent": "a",
                "model": "m",
                "step": "one",
                "step_type": "tool_call",
                "input": None,
                "output": None,
                "duration_ms": "fast",
                "status": "ok",
            }
        )
        + "\n"
    )
    world.append_raw_log('{"request_id": "r", "task_id": "x", "step_type": "nope"}\n')
    overview = world.service.overview()
    assert overview["unreadable_log_lines"] == 5
    detail = world.service.task_detail(task)
    flags = [s["readable"] for s in detail["timeline"]]
    assert flags.count(True) == 1
    assert flags.count(False) == 2  # the two bad lines that name this task
    logs = world.service.logs()
    assert len(logs["entries"]) == 6
    assert logs["unreadable_total"] == 5


@pytest.mark.parametrize("duration", ["1" + "0" * 400, "NaN", "Infinity", "-Infinity", "1e999"])
def test_a_log_line_with_an_impossible_duration_is_unreadable_not_an_error(
    world: World, duration: str
) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task)
    world.append_raw_log(
        '{"request_id": "r", "task_id": "' + task + '", "timestamp": "t", "agent": "a", '
        '"model": "m", "step": 2, "step_type": "tool_call", "input": null, "output": null, '
        f'"duration_ms": {duration}, "status": "ok"}}\n'
    )
    world.add_step(task, step=3)
    assert world.service.overview()["unreadable_log_lines"] == 1
    logs = world.service.logs()
    assert [e["problem"] is None for e in logs["entries"]] == [True, False, True]
    assert "duration_ms" in logs["entries"][1]["problem"]
    flags = [s["readable"] for s in world.service.task_detail(task)["timeline"]]
    assert flags == [True, False, True]
    for view in (world.service.overview(), logs, world.service.task_detail(task)):
        json.loads(dumps_json(view))


def test_the_needs_you_count_covers_tasks_beyond_the_cards_that_are_sent(world: World) -> None:
    for i in range(CARDS_PER_COLUMN + 5):
        world.add_task(f"20260101-100000-{i:08d}", TaskStatus.NEEDS_YOU)
    world.service.decide("20260101-100000-00000000", Choice.APPROVE, "20260101-100000-00000000")
    overview = world.service.overview()
    assert len(column(overview, "needs_you")["cards"]) == CARDS_PER_COLUMN
    assert overview["needs_you_count"] == CARDS_PER_COLUMN + 4


def test_gmail_log_rows_are_typed_and_marked_as_having_no_task(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task)
    run_id = world.add_gmail_status_run()
    world.append_raw_log('{"request_id": "r", "task_id": "gone", "step_type": "nope"}\n')
    rows = list(reversed(world.service.logs()["entries"]))
    assert [(r["task_id"], r["task_exists"], r["step_type"]) for r in rows] == [
        (task, True, "tool_call"),
        (run_id, False, "http_request"),
        (run_id, False, "http_request"),
        (run_id, False, "terminal"),
        ("gone", False, None),
    ]
    assert all(r["problem"] is None for r in rows[:4])
    with pytest.raises(NotFoundError):
        world.service.task_detail(run_id)


def test_a_missing_log_file_is_an_empty_log(world: World) -> None:
    assert world.service.logs() == {"entries": [], "unreadable_total": 0}


def test_a_partial_last_log_line_waits_until_it_is_complete(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, steps=False)
    world.add_step(task)
    world.append_raw_log('{"request_id": "r", "task_id": "' + task)
    assert world.service.overview()["unreadable_log_lines"] == 0
    world.append_raw_log('"}\n')
    assert world.service.overview()["unreadable_log_lines"] == 1


def test_log_records_come_back_newest_first_and_are_limited(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, steps=False)
    for step in range(1, LOG_ROWS + 4):
        world.add_step(task, step=step)
    steps = [e["step"] for e in world.service.logs()["entries"]]
    assert steps == list(range(LOG_ROWS + 3, 3, -1))


def test_a_log_file_that_is_replaced_is_read_again_from_the_start(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, steps=False)
    world.add_step(task, step=1)
    world.add_step(task, step=2)
    assert len(world.service.logs()["entries"]) == 2
    world.log_path.unlink()
    world.add_step(task, step=7)
    assert [e["step"] for e in world.service.logs()["entries"]] == [7]


# ---- request ids and decisions --------------------------------------------------------------


def test_the_request_id_is_read_from_the_log_not_assumed_equal_to_the_task_id(
    world: World,
) -> None:
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.NEEDS_YOU, request_id="req-77")
    card = column(world.service.overview(), "needs_you")["cards"][0]
    assert card["request_id"] == "req-77"
    decision = world.service.decide("20260101-100000-aaaaaaaa", Choice.APPROVE, "req-77")
    assert decision.request_id == "req-77"
    assert decision.task_id == "20260101-100000-aaaaaaaa"


def test_a_decision_with_a_stale_request_id_is_refused(world: World) -> None:
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.NEEDS_YOU, request_id="req-77")
    with pytest.raises(DecisionRefusedError, match="out of date"):
        world.service.decide("20260101-100000-aaaaaaaa", Choice.APPROVE, "req-1")
    assert world.service.overview()["needs_you_count"] == 1


def test_deciding_a_task_that_does_not_need_you_is_refused(world: World) -> None:
    for number, status in enumerate((TaskStatus.RUNNING, TaskStatus.DONE, TaskStatus.FAILED)):
        world.add_task(f"20260101-10000{number}-{status.value}", status)
    for entry in world.state_dir.iterdir():
        with pytest.raises(DecisionRefusedError, match="only a 'needs you' task"):
            world.service.decide(entry.name, Choice.APPROVE, entry.name)
    assert not world.decisions_path.exists()


def test_a_needs_you_task_with_no_request_id_in_the_log_cannot_be_decided(world: World) -> None:
    world.add_task("20260101-100000-aaaaaaaa", TaskStatus.NEEDS_YOU, steps=False)
    detail = world.service.task_detail("20260101-100000-aaaaaaaa")
    assert "No request id" in detail["decision_block"]
    with pytest.raises(DecisionRefusedError, match="no request id"):
        world.service.decide("20260101-100000-aaaaaaaa", Choice.APPROVE, "anything")


def test_an_unreadable_or_unknown_task_cannot_be_decided(world: World) -> None:
    (world.state_dir / "20260101-100000-aaaaaaaa").mkdir()
    with pytest.raises(DecisionRefusedError, match="cannot be read"):
        world.service.decide("20260101-100000-aaaaaaaa", Choice.APPROVE, "x")
    with pytest.raises(NotFoundError):
        world.service.decide("missing", Choice.APPROVE, "x")


def test_a_decision_is_final_and_leaves_the_needs_you_count(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, TaskStatus.NEEDS_YOU)
    world.add_task("20260101-100001-bbbbbbbb", TaskStatus.NEEDS_YOU)
    assert world.service.overview()["needs_you_count"] == 2
    world.service.decide(task, Choice.REJECT, task)
    overview = world.service.overview()
    assert overview["needs_you_count"] == 1
    assert task not in [c["id"] for c in column(overview, "needs_you")["cards"]]
    decided = next(c for c in column(overview, "done")["cards"] if c["id"] == task)
    assert decided["decision"]["choice"] == "reject"
    with pytest.raises(DecisionRefusedError, match="already denied"):
        world.service.decide(task, Choice.APPROVE, task)
    assert len(world.decisions_path.read_text().splitlines()) == 1


def test_a_decided_task_moves_to_done_and_the_count_matches_the_column(world: World) -> None:
    approved = "20260101-100000-aaaaaaaa"
    rejected = "20260101-100001-bbbbbbbb"
    open_task = "20260101-100002-cccccccc"
    for task in (approved, rejected, open_task):
        world.add_task(task, TaskStatus.NEEDS_YOU)
    world.service.decide(approved, Choice.APPROVE, approved)
    world.service.decide(rejected, Choice.REJECT, rejected)
    overview = world.service.overview()
    needs = column(overview, "needs_you")
    assert [c["id"] for c in needs["cards"]] == [open_task]
    assert needs["total"] == overview["needs_you_count"] == 1
    assert overview["next_decision"] == open_task
    done = {c["id"]: c["decision"]["choice"] for c in column(overview, "done")["cards"]}
    assert done == {approved: "approve", rejected: "reject"}
    assert column(overview, "done")["total"] == 2
    assert world.service.chat()["waiting"][0]["card"]["id"] == open_task
    assert len(world.service.chat()["waiting"]) == 1


def test_deciding_the_last_task_empties_the_needs_you_column(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, TaskStatus.NEEDS_YOU)
    world.service.decide(task, Choice.APPROVE, task)
    overview = world.service.overview()
    assert column(overview, "needs_you")["total"] == overview["needs_you_count"] == 0
    assert overview["next_decision"] is None


def test_deciding_runs_no_action_and_changes_no_task_record(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    folder = world.add_task(task, TaskStatus.NEEDS_YOU)
    log_before = world.log_path.read_bytes()
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    world.service.decide(task, Choice.APPROVE, task)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    assert world.log_path.read_bytes() == log_before


def test_a_model_call_shows_the_context_size_and_only_the_last_message(world: World) -> None:
    task = "20260101-100000-aaaaaaaa"
    world.add_task(task, steps=False)
    world.add_step(
        task,
        step_type=StepType.MODEL_CALL,
        input={"messages": [{"role": "user", "content": "first"}]},
        output={"content": "ok"},
    )
    world.add_step(
        task,
        step_type=StepType.MODEL_CALL,
        input={"messages": [{"role": "user", "content": "a"}, {"role": "tool", "content": "b"}]},
        output={"content": "ok"},
    )
    one, two = world.service.task_detail(task)["timeline"]
    assert one["input"].startswith("1 message in context.")
    assert two["input"].startswith("2 messages in context.")
    assert '"content": "b"' in two["input"]
    assert '"content": "a"' not in two["input"]
