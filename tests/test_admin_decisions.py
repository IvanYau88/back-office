"""Decisions are an append-only file: one line each, never edited, never deleted."""

import json
import os
import stat
from pathlib import Path

import pytest

from back_office.admin.decisions import (
    AlreadyDecidedError,
    Choice,
    Decision,
    DecisionStore,
)


def test_record_appends_one_json_line_with_the_four_fields(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "data" / "decisions.jsonl")
    decision = store.record("t1", "req-9", Choice.APPROVE)
    lines = store.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert set(saved) == {"task_id", "request_id", "choice", "timestamp"}
    assert saved["task_id"] == "t1"
    assert saved["request_id"] == "req-9"
    assert saved["choice"] == "approve"
    assert saved["timestamp"] == decision.timestamp
    assert decision.timestamp.endswith("+00:00")


def test_a_second_decision_on_the_same_task_is_refused_and_changes_nothing(
    tmp_path: Path,
) -> None:
    store = DecisionStore(tmp_path / "decisions.jsonl")
    store.record("t1", "t1", Choice.APPROVE)
    before = store.path.read_bytes()
    for choice in Choice:
        with pytest.raises(AlreadyDecidedError, match="already approved"):
            store.record("t1", "t1", choice)
    assert store.path.read_bytes() == before


def test_different_tasks_each_get_a_line_in_order(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.jsonl")
    store.record("a", "a", Choice.REJECT)
    store.record("b", "b", Choice.APPROVE)
    saved = [json.loads(line)["task_id"] for line in store.path.read_text().splitlines()]
    assert saved == ["a", "b"]
    assert store.get("a") is not None
    assert store.get("a").choice is Choice.REJECT  # type: ignore[union-attr]
    assert store.get("zzz") is None


def test_the_file_is_only_ever_opened_for_appending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flags_seen: list[int] = []
    real_open = os.open

    def spy(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        flags_seen.append(flags)
        return real_open(path, flags, mode)

    monkeypatch.setattr("back_office.admin.decisions.os.open", spy)
    store = DecisionStore(tmp_path / "decisions.jsonl")
    store.record("a", "a", Choice.APPROVE)
    store.record("b", "b", Choice.REJECT)
    assert flags_seen
    for flags in flags_seen:
        assert flags & os.O_APPEND
        assert not flags & (os.O_TRUNC | os.O_RDWR)


def test_the_store_offers_no_way_to_change_or_remove_a_decision() -> None:
    public = {name for name in dir(DecisionStore) if not name.startswith("_")}
    assert public == {"get", "path", "read", "record"}


def test_the_file_is_private_to_the_owner(tmp_path: Path) -> None:
    store = DecisionStore(tmp_path / "decisions.jsonl")
    store.record("a", "a", Choice.APPROVE)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_damaged_lines_are_counted_and_do_not_hide_good_ones(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    good = Decision("a", "a", Choice.APPROVE, "2026-01-01T00:00:00+00:00").to_json()
    path.write_text(
        f'{good}\nnot json\n{{"task_id": "x"}}\n[1]\n{{"task_id":"b","request_id":"b",'
        f'"choice":"maybe","timestamp":"t"}}\n\n',
        encoding="utf-8",
    )
    log = DecisionStore(path).read()
    assert set(log.by_task) == {"a"}
    assert log.unreadable_lines == 4


def test_a_partial_last_line_never_gets_a_new_record_glued_to_it(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    path.write_text('{"task_id": "a", "request', encoding="utf-8")
    store = DecisionStore(path)
    store.record("b", "b", Choice.APPROVE)
    assert store.get("b") is not None
    assert store.read().unreadable_lines == 1


def test_a_missing_file_means_no_decisions(tmp_path: Path) -> None:
    log = DecisionStore(tmp_path / "nope" / "decisions.jsonl").read()
    assert log.by_task == {}
    assert log.unreadable_lines == 0


def test_the_first_decision_on_a_task_wins_if_the_file_somehow_holds_two(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    first = Decision("a", "a", Choice.REJECT, "2026-01-01T00:00:00+00:00")
    second = Decision("a", "a", Choice.APPROVE, "2026-01-02T00:00:00+00:00")
    path.write_text(first.to_json() + "\n" + second.to_json() + "\n", encoding="utf-8")
    assert DecisionStore(path).get("a") == first
