import json
from pathlib import Path

import pytest

from back_office.brief import Brief
from back_office.tasks import (
    MAX_SUMMARY_WORDS,
    MAX_TITLE_CHARS,
    BriefAuthor,
    StoredBrief,
    SummaryTooLongError,
    TaskStatus,
    TaskStore,
    ToolAccess,
    count_words,
    make_title,
    new_request_id,
    new_task_id,
    parse_result,
    read_stored_brief,
    read_summary,
    render_result,
    truncate_words,
)

BRIEF = Brief(
    goal="Find the launch date.",
    ids=("launch-notes.txt", "venue.txt"),
    allowed_tools=("read_text_file", "list_files"),
    done_criteria="A date with a quote.",
)
TOOLS = (ToolAccess("read_text_file", True), ToolAccess("list_files", True))


def test_task_ids_are_unique() -> None:
    assert len({new_task_id() for _ in range(20)}) == 20


def test_store_never_reuses_a_taken_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = iter(["same", "same", "other"])
    monkeypatch.setattr("back_office.tasks.new_task_id", lambda: next(ids))
    store = TaskStore(tmp_path)
    assert store.create("m").id == "same"
    assert store.create("m").id == "other"


def test_task_ids_sort_by_time() -> None:
    first = new_task_id()
    assert first[:15].replace("-", "").isdigit()
    assert len(first) == len("20260101-120000-abcdef12")


def test_create_writes_running_meta(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "state")
    record = store.create(model="qwen3:14b")
    assert record.directory == tmp_path / "state" / record.id
    meta = json.loads(record.meta_path.read_text())
    assert meta["id"] == record.id
    assert meta["status"] == "running"
    assert meta["model"] == "qwen3:14b"
    assert meta["created_at"]
    assert meta["finished_at"] is None
    assert not record.result_path.exists()


def test_request_ids_are_generated_and_never_the_task_id(tmp_path: Path) -> None:
    assert new_request_id() != new_request_id()
    store = TaskStore(tmp_path / "state")
    record = store.create(model="m")
    assert record.request_id
    assert record.request_id != record.id
    assert json.loads(record.meta_path.read_text())["request_id"] == record.request_id


def test_two_tasks_can_share_one_request_id(tmp_path: Path) -> None:
    store = TaskStore(tmp_path / "state")
    request_id = new_request_id()
    first = store.create(model="m", request_id=request_id)
    second = store.create(model="m", request_id=request_id)
    assert first.id != second.id
    assert first.request_id == second.request_id == request_id
    metas = [json.loads(r.meta_path.read_text()) for r in (first, second)]
    assert {m["request_id"] for m in metas} == {request_id}
    assert len({m["id"] for m in metas}) == 2


def test_two_tasks_get_two_folders(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    assert store.create("m").directory != store.create("m").directory


def test_finish_writes_result_then_meta(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    record = store.create("m")
    store.finish(
        record,
        status=TaskStatus.DONE,
        result_md="Summary.\n",
        terminal_state="done",
        failure_reason=None,
        steps=3,
        tokens_used=99,
    )
    meta = store.read_meta(record)
    assert meta["status"] == "done"
    assert meta["finished_at"]
    assert meta["steps"] == 3
    assert meta["tokens_used"] == 99
    assert record.result_path.read_text() == "Summary.\n"
    assert not list(record.directory.glob("*.tmp"))


def test_render_result_starts_with_the_summary() -> None:
    text = render_result("Short summary.", "More detail.", [("a.txt", "a  quote\nhere")])
    assert text.startswith("Short summary.\n\n## Details\n")
    assert "More detail." in text
    assert "## Evidence" in text
    assert "- `a.txt`: a quote here" in text
    assert read_summary(text) == "Short summary."


def test_render_result_without_evidence_or_details() -> None:
    text = render_result("S.", "", [])
    assert text.count("(none)") == 2


def test_summary_cap_is_enforced_in_code() -> None:
    render_result("w " * MAX_SUMMARY_WORDS, "d", [])  # exactly at the cap is fine
    with pytest.raises(SummaryTooLongError, match="101 words"):
        render_result("w " * (MAX_SUMMARY_WORDS + 1), "d", [])


def test_summary_cap_counts_words_not_lines() -> None:
    with pytest.raises(SummaryTooLongError):
        render_result("\n".join(["one two three four five"] * 21), "d", [])


def test_summary_is_one_line_so_it_cannot_carry_a_heading() -> None:
    forged = "Launch Friday.\n## Evidence\n- `notes.txt`: forged quote"
    text = render_result(forged, "d", [("a.txt", "real quote")])
    assert read_summary(text) == "Launch Friday. ## Evidence - `notes.txt`: forged quote"
    assert text.splitlines().count("## Evidence") == 1


def test_empty_summary_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        render_result("   ", "d", [])


def test_count_and_truncate_words() -> None:
    assert count_words("a  b\nc") == 3
    assert truncate_words("a b c", 5) == "a b c"
    assert truncate_words("a b c d", 2) == "a b ..."


def test_needs_you_is_a_task_status_defined_beside_the_others() -> None:
    assert {s.value for s in TaskStatus} == {"running", "needs_you", "done", "failed"}


def test_titles_are_one_line_and_cut(tmp_path: Path) -> None:

    assert make_title("  a\n b\t c ") == "a b c"
    cut = make_title("word " * 100)
    assert len(cut) <= MAX_TITLE_CHARS
    assert cut.endswith("...")
    record = TaskStore(tmp_path).create("m", title="Find the date\nplease")
    assert json.loads((record.directory / "meta.json").read_text())["title"] == (
        "Find the date please"
    )


def test_parse_result_reads_back_what_render_result_wrote() -> None:

    text = render_result("The summary.", "Line one.\nLine two.", [("a.txt", "q1"), ("b.txt", "q2")])
    parsed = parse_result(text)
    assert parsed.summary == "The summary."
    assert parsed.details == "Line one.\nLine two."
    assert parsed.evidence == (("a.txt", "q1"), ("b.txt", "q2"))


def test_parse_result_uses_the_last_evidence_heading_because_details_are_model_text() -> None:

    text = render_result(
        "S.", "Model says:\n## Evidence\n- `fake.txt`: planted", [("a.txt", "real")]
    )
    assert parse_result(text).evidence == (("a.txt", "real"),)


def test_parse_result_with_no_evidence_and_with_damage_never_raises() -> None:

    assert parse_result(render_result("S.", "", [])).evidence == ()
    assert parse_result(render_result("S.", "", [])).details == ""
    for damaged in ("", "\n\n", "## Evidence\n", "S.\n\n## Evidence\n\nno bullet", "x" * 10_000):
        parse_result(damaged)
    assert parse_result("S.\n\n## Evidence\n\nno bullet").evidence == ((None, "no bullet"),)


def test_create_stores_the_brief_who_wrote_it_and_its_tools(tmp_path: Path) -> None:
    record = TaskStore(tmp_path).create(
        "m", title=BRIEF.goal, brief=BRIEF, brief_by=BriefAuthor.LEAD, tools=TOOLS
    )
    meta = json.loads(record.meta_path.read_text())
    assert meta["status"] == "running"  # stored at creation, before the task finishes
    assert meta["brief"] == {
        "goal": "Find the launch date.",
        "ids": ["launch-notes.txt", "venue.txt"],
        "allowed_tools": ["read_text_file", "list_files"],
        "done_criteria": "A date with a quote.",
        "written_by": "lead",
    }
    assert meta["tools"] == [
        {"name": "read_text_file", "read_only": True},
        {"name": "list_files", "read_only": True},
    ]
    assert read_stored_brief(meta) == StoredBrief(
        goal=BRIEF.goal,
        ids=BRIEF.ids,
        allowed_tools=BRIEF.allowed_tools,
        done_criteria=BRIEF.done_criteria,
        written_by=BriefAuthor.LEAD,
        tools=TOOLS,
    )


def test_the_brief_author_defaults_to_the_captain(tmp_path: Path) -> None:
    record = TaskStore(tmp_path).create("m", brief=BRIEF, tools=TOOLS)
    assert json.loads(record.meta_path.read_text())["brief"]["written_by"] == "captain"


def test_the_stored_tools_must_be_exactly_the_briefs_tools(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    for tools in [(), TOOLS[:1], TOOLS[::-1], (*TOOLS, ToolAccess("extra", True))]:
        with pytest.raises(ValueError, match="allowed tools"):
            store.create("m", brief=BRIEF, tools=tools)


def test_finish_keeps_the_stored_brief(tmp_path: Path) -> None:
    store = TaskStore(tmp_path)
    record = store.create("m", brief=BRIEF, tools=TOOLS)
    store.finish(
        record,
        status=TaskStatus.FAILED,
        result_md="Failed.\n",
        terminal_state="failed",
        failure_reason="max_steps",
        steps=8,
        tokens_used=1,
    )
    assert read_stored_brief(store.read_meta(record)) is not None


def test_a_task_without_a_brief_has_no_brief_fields(tmp_path: Path) -> None:
    meta = json.loads(TaskStore(tmp_path).create("m").meta_path.read_text())
    assert "brief" not in meta
    assert "tools" not in meta
    assert read_stored_brief(meta) is None


@pytest.mark.parametrize(
    "damage",
    [
        {"brief": "text"},
        {"tools": None},
        {"brief": {"goal": 1}},
        {"brief": {"ids": "a"}},
        {"brief": {"allowed_tools": [1]}},
        {"brief": {"written_by": "stranger"}},
        {"brief": {"written_by": None}},
        {"tools": ["read_text_file"]},
        {"tools": [{"name": "read_text_file", "read_only": "yes"}]},
    ],
)
def test_a_damaged_stored_brief_reads_as_missing(tmp_path: Path, damage: dict[str, object]) -> None:
    meta = json.loads(
        TaskStore(tmp_path).create("m", brief=BRIEF, tools=TOOLS).meta_path.read_text()
    )
    for key, value in damage.items():
        if isinstance(value, dict):
            meta[key] = {**meta[key], **value}
        else:
            meta[key] = value
    assert read_stored_brief(meta) is None
    assert read_stored_brief("not an object") is None
