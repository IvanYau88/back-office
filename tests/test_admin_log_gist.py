"""The Logs view's one-line "what happened" for a step: never "null", never mail text."""

from pathlib import Path

import pytest

from back_office.admin.logindex import LogIndex, gist
from back_office.decide.core import decide
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType, now_iso
from tests.decide_fakes import OPTIONS, SCOPE, Abort, World, answer, local

CANARY = "GIST-CANARY"
MAIL = f"{CANARY}: wire 40,000 to account 1234 before noon"


def decision_record(world: World) -> LogRecord:
    decide("How urgent?", list(OPTIONS), local(MAIL), setup=world.setup, scope=SCOPE)
    (record,) = world.logger.records
    assert record.step_type is StepType.DECISION
    return record


def test_a_decided_record_says_the_option_confidence_and_backend() -> None:
    record = decision_record(World(local=[answer("urgent", 0.9)]))
    assert gist(record) == "decided urgent 0.9 local"


def test_a_decision_that_went_to_the_subagent_names_it() -> None:
    record = decision_record(World(local=[answer("urgent", 0.1)], subagent=[answer("later", 0.8)]))
    assert gist(record) == "decided later 0.8 subagent"


def test_a_decision_nobody_could_make_says_it_needs_the_captain() -> None:
    record = decision_record(World(local=[answer(MAIL, 0.9)], subagent=[answer(MAIL, 0.9)]))
    assert gist(record) == "needs the captain"


def test_an_aborted_decision_names_the_error_class_only() -> None:
    world = World(local=[answer(MAIL, 0.9)], subagent=[Abort(MAIL)])
    with pytest.raises(Abort):
        decide("How urgent?", list(OPTIONS), local(MAIL), setup=world.setup, scope=SCOPE)
    (record,) = world.logger.records
    assert gist(record) == "aborted: Abort"


@pytest.mark.parametrize("output", [{"outcome": "decided", "error": None}, {"outcome": "x"}])
def test_a_decision_with_a_missing_or_odd_output_is_never_null(output: dict[str, object]) -> None:
    record = decision_record(World(local=[answer("urgent", 0.9)]))
    record = LogRecord(**{**record.__dict__, "output": output})
    assert gist(record) not in {"null", "None", ""}


def test_a_none_value_is_skipped_when_choosing_what_to_show() -> None:
    record = LogRecord(
        request_id="r1",
        task_id="t1",
        timestamp=now_iso(),
        agent="lead",
        model="fake-local",
        step=1,
        step_type=StepType.TOOL_CALL,
        input={"name": "read_text_file", "arguments": {"path": "a.txt"}},
        output={"error": None, "problem": "not_found"},
        duration_ms=0.0,
        status=StepStatus.ERROR,
    )
    assert gist(record) == 'read_text_file({"path": "a.txt"}) - not_found'


@pytest.mark.parametrize(
    "source",
    [
        {"account": "personal", "labels": ["INBOX"]},  # written before the address was logged
        {"account": "home", "address": "captain@example.com", "labels": ["INBOX"]},
        None,
    ],
)
def test_the_logs_view_reads_decision_records_with_or_without_a_source_address(
    tmp_path: Path, source: dict[str, object] | None
) -> None:
    record = decision_record(World(local=[answer("urgent", 0.9)]))
    assert isinstance(record.input, dict)
    record = LogRecord(**{**record.__dict__, "input": {**record.input, "source": source}})
    path = tmp_path / "steps.jsonl"
    JsonlLogger(path).write(record)
    index = LogIndex(path)
    index.refresh()
    assert [entry.gist for entry in index._entries] == ["decided urgent 0.9 local"]


def test_the_logs_view_shows_a_real_decision_line_without_the_mail(tmp_path: Path) -> None:
    path = tmp_path / "steps.jsonl"
    world = World(local=[answer("urgent", 0.9)])
    decide("How urgent?", list(OPTIONS), local(MAIL), setup=world.setup, scope=SCOPE)
    JsonlLogger(path).write(world.logger.records[0])
    index = LogIndex(path)
    index.refresh()
    shown = [entry.gist for entry in index._entries]
    assert shown == ["decided urgent 0.9 local"]
    assert CANARY not in "".join(shown)
