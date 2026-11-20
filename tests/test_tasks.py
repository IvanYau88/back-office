import json
from pathlib import Path

import pytest

from back_office.tasks import (
    MAX_SUMMARY_WORDS,
    SummaryTooLongError,
    TaskStatus,
    TaskStore,
    count_words,
    new_task_id,
    read_summary,
    render_result,
    truncate_words,
)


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
