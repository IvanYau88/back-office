"""The DECISION step-log record: which backend answered, and nothing it must not hold."""

import json
from pathlib import Path
from typing import Any

import pytest

from back_office.decide.backends import BackendError
from back_office.decide.core import LogScope, decide
from back_office.decide.source import Source
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType
from tests.decide_fakes import (
    CONTEXT,
    OPTIONS,
    SCOPE,
    FakeBackend,
    RateLimit,
    World,
    answer,
)

PERSONAL = Source("personal")
KEY = "KEY-CANARY-s3cr3t"


def one_record(world: World, **kwargs: Any) -> LogRecord:
    decide("How urgent?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, **kwargs)
    assert len(world.logger.records) == 1
    return world.logger.records[0]


def test_the_record_names_the_backend_that_answered() -> None:
    record = one_record(World(local=[answer("later", 0.9)]))
    assert record.step_type is StepType.DECISION
    assert record.status is StepStatus.OK
    assert (record.request_id, record.task_id, record.agent, record.step) == ("r1", "t1", "lead", 1)
    assert record.model == "fake-local"
    assert record.output == {
        "outcome": "decided",
        "option": "later",
        "confidence": 0.9,
        "backend": "local",
        "cloud_send": "cloud_disabled",
        "fallback": None,
        "escalation": None,
        "attempts": [
            {
                "backend": "local",
                "model": "fake-local",
                "problem": None,
                "option": "later",
                "confidence": 0.9,
                "error": None,
            }
        ],
    }
    assert record.input == {
        "question": "How urgent?",
        "options": list(OPTIONS),
        "context_chars": len(CONTEXT),
        "source": None,
        "threshold": 0.8,
    }


def test_a_cloud_answer_is_named_as_cloud_with_the_source() -> None:
    world = World(cloud=[answer("urgent", 0.9)], sources=[PERSONAL])
    record = one_record(world, source=Source("personal", "INBOX"))
    assert isinstance(record.output, dict)
    assert (record.output["backend"], record.output["cloud_send"]) == ("cloud", "allowed_account")
    assert record.model == "fake-cloud"
    assert isinstance(record.input, dict)
    assert record.input["source"] == {"account": "personal", "folder": "INBOX"}


@pytest.mark.parametrize(
    ("failure", "reason"), [(BackendError("x"), "backend_error"), (RateLimit("x"), "rate_limited")]
)
def test_a_fallback_to_local_is_visible_with_its_reason(failure: Exception, reason: str) -> None:
    world = World(cloud=[failure], local=[answer("later", 0.9)], sources=[PERSONAL])
    record = one_record(world, source=PERSONAL)
    assert isinstance(record.output, dict)
    assert record.output["backend"] == "local"
    assert record.output["fallback"] == reason
    assert record.output["escalation"] is None
    assert [a["backend"] for a in record.output["attempts"]] == ["cloud", "local"]
    assert record.output["attempts"][0]["problem"] == reason
    assert record.output["attempts"][0]["error"] == type(failure).__name__
    assert record.status is StepStatus.OK


def test_an_escalation_is_visible_with_its_reason() -> None:
    world = World(local=[answer("later", 0.5)], subagent=[answer("ignore", 0.9)])
    record = one_record(world)
    assert isinstance(record.output, dict)
    assert record.output["backend"] == "subagent"
    assert record.output["escalation"] == "below_threshold"
    assert record.model == "fake-subagent"


def test_needs_the_captain_is_logged_without_an_answer() -> None:
    world = World(local=[answer("later", 0.5)], subagent=[answer("nope", 0.9)])
    record = one_record(world)
    assert record.status is StepStatus.REJECTED
    assert isinstance(record.output, dict)
    assert record.output["outcome"] == "needs_captain"
    assert (record.output["option"], record.output["confidence"], record.output["backend"]) == (
        None,
        None,
        None,
    )
    assert [a["problem"] for a in record.output["attempts"]] == [
        "below_threshold",
        "invalid_option",
    ]
    # A rejected answer is not echoed: only the valid-but-unsure one keeps its option.
    assert record.output["attempts"][1]["option"] is None


def test_a_denied_source_is_logged_with_the_reason_and_no_context() -> None:
    world = World(cloud=[answer()], local=[answer("later", 0.9)], sources=[PERSONAL])
    record = one_record(world, source=Source("other"))
    assert isinstance(record.output, dict)
    assert record.output["cloud_send"] == "not_listed"
    assert record.output["backend"] == "local"


def test_a_malformed_source_is_logged_as_none() -> None:
    world = World(cloud=[answer()], local=[answer("later", 0.9)], sources=[PERSONAL])
    record = one_record(world, source="personal")
    assert isinstance(record.input, dict)
    assert record.input["source"] is None
    assert isinstance(record.output, dict)
    assert record.output["cloud_send"] == "unknown_source"


@pytest.mark.parametrize("source", [None, Source("other"), PERSONAL])
def test_the_context_text_is_never_logged_whichever_way_the_decision_goes(
    tmp_path: Path, source: Source | None
) -> None:
    world = World(
        cloud=[BackendError(f"bad request {CONTEXT} {KEY}")],
        local=[answer("later", 0.2), BackendError(CONTEXT)],
        subagent=[answer("later", 0.1)],
        sources=[PERSONAL],
    )
    path = tmp_path / "steps.jsonl"
    world.setup = world.setup.__class__(
        threshold=world.setup.threshold,
        local=world.local,
        escalation=world.subagent,
        logger=JsonlLogger(path),
        cloud=world.setup.cloud,
    )
    decide("How urgent?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=source)
    text = path.read_text(encoding="utf-8")
    assert "CONTEXT-CANARY" not in text
    assert "the contract" not in text
    assert KEY not in text


def test_exception_text_is_never_logged() -> None:
    world = World(
        local=[BackendError(f"Authorization: Bearer {KEY}")],
        subagent=[RuntimeError(f"url?key={KEY}")],
    )
    record = one_record(world)
    text = record.to_json()
    assert KEY not in text
    assert "Authorization" not in text
    assert isinstance(record.output, dict)
    assert [a["error"] for a in record.output["attempts"]] == ["BackendError", "RuntimeError"]


def test_the_record_round_trips_through_the_one_log_record_definition(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "steps.jsonl"
    world = World(local=[answer("later", 0.9)])
    world.setup = world.setup.__class__(
        threshold=0.8,
        local=world.local,
        escalation=world.subagent,
        logger=JsonlLogger(path),
    )
    scope = LogScope(request_id="req-9", task_id="task-9", agent="mail", step=3)
    decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=scope)
    (line,) = path.read_text(encoding="utf-8").splitlines()
    record = LogRecord.from_json(line)
    assert record.step_type is StepType.DECISION
    assert (record.request_id, record.task_id, record.agent, record.step) == (
        "req-9",
        "task-9",
        "mail",
        3,
    )
    assert json.loads(line)["step_type"] == "decision"
    assert record.duration_ms >= 0


def test_a_bad_call_writes_no_record() -> None:
    world = World()
    with pytest.raises(ValueError, match="options"):
        decide("q?", [], CONTEXT, setup=world.setup, scope=SCOPE)
    assert world.logger.records == []
    assert FakeBackend("x").requests == []
