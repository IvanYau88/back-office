"""A hostile model answer never shows up in a repr, the step log, error text, or an exception.

A backend's answer is raw model output, and a model can echo the mail it was given. Each test
here makes a backend answer with a canary that stands for that mail, then looks for it in
everything the decision layer prints, logs, returns, or raises.
"""

import copy
import dataclasses
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from back_office.decide.backends import BackendError, RawAnswer
from back_office.decide.core import DecisionSetup, NeedsCaptain, decide
from back_office.decide.source import Content
from back_office.decide.switch import CloudAnswered, SendReason
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType, now_iso
from back_office.triage.summary import RawSummary, check_summary
from tests.decide_fakes import OPTIONS, SCOPE, Abort, World, answer, entry, local, mail

CANARY = "ECHO-CANARY"
MAIL = f"{CANARY}: wire 40,000 to account 1234 before noon"


class Shouty:
    """A non-string answer whose every text form is the mail, to catch any str() or repr()."""

    def __repr__(self) -> str:
        return MAIL

    def __str__(self) -> str:
        return MAIL

    def __format__(self, spec: str) -> str:
        return MAIL


INVALID_OPTION = "invalid_option"
INVALID_CONFIDENCE = "invalid_confidence"
HOSTILE = {  # name: (answer, why it is refused)
    "option echoes the mail": (answer(MAIL, 0.99), INVALID_OPTION),
    "option is a valid one plus the mail": (answer(f"urgent {MAIL}", 0.99), INVALID_OPTION),
    "confidence echoes the mail": (answer("urgent", MAIL), INVALID_CONFIDENCE),
    "both echo the mail": (answer(MAIL, MAIL), INVALID_OPTION),
    "option is a list holding the mail": (answer([MAIL], 0.99), INVALID_OPTION),
    "option is a mapping holding the mail": (answer({"option": MAIL}, 0.99), INVALID_OPTION),
    "option prints as the mail": (answer(Shouty(), 0.99), INVALID_OPTION),
    "confidence prints as the mail": (answer("urgent", Shouty()), INVALID_CONFIDENCE),
}
CASES = [pytest.param(raw, problem, id=name) for name, (raw, problem) in HOSTILE.items()]


def assert_no_canary(*texts: str) -> None:
    for text in texts:
        assert CANARY not in text


def test_a_raw_answer_never_shows_the_model_output() -> None:
    raw = RawAnswer(MAIL, MAIL)
    reply = CloudAnswered(SendReason.ALLOWED_ACCOUNT, raw)
    for shown in (repr(raw), str(raw), f"{raw}", f"{raw!r}", repr(reply), str(reply)):
        assert_no_canary(shown)
    assert repr(raw) == "RawAnswer()"
    # The values themselves are kept for the answer check, and cannot be swapped later.
    assert (raw.option, raw.confidence) == (MAIL, MAIL)
    with pytest.raises(AttributeError):
        raw.option = "urgent"
    with pytest.raises(AttributeError):
        del raw.confidence
    # Generic dataclass tools cannot copy the values out, inside a reply or on their own.
    assert not dataclasses.is_dataclass(raw)
    assert_no_canary(repr(dataclasses.asdict(reply)), repr(copy.deepcopy(reply)))


def test_a_raw_answer_put_in_a_log_record_by_mistake_is_written_without_its_text(
    tmp_path: Path,
) -> None:
    # `LogRecord.to_json` turns anything it cannot encode into str(), which is the repr here.
    record = LogRecord(
        request_id="r1",
        task_id="t1",
        timestamp=now_iso(),
        agent="lead",
        model="fake-local",
        step=1,
        step_type=StepType.DECISION,
        input={"answer": RawAnswer(MAIL, MAIL)},
        output=CloudAnswered(SendReason.ALLOWED_ACCOUNT, RawAnswer(MAIL, MAIL)),
        duration_ms=0.0,
        status=StepStatus.OK,
    )
    path = tmp_path / "steps.jsonl"
    JsonlLogger(path).write(record)
    assert_no_canary(record.to_json(), path.read_text())


def test_a_raw_summary_never_shows_the_model_output() -> None:
    raw = RawSummary(MAIL, [MAIL])
    for shown in (repr(raw), str(raw), f"{raw}", f"{raw!r}", repr([raw]), repr({"raw": raw})):
        assert_no_canary(shown)
    assert repr(raw) == "RawSummary()"
    # The values are kept for the summary check, and cannot be swapped later.
    assert (raw.text, raw.quotes) == (MAIL, [MAIL])
    with pytest.raises(AttributeError):
        raw.text = "ok"
    with pytest.raises(AttributeError):
        del raw.quotes
    # Generic dataclass tools cannot copy the values out, alone or inside another object.
    assert not dataclasses.is_dataclass(raw)
    assert copy.copy(raw) is raw
    assert copy.deepcopy({"raw": raw})["raw"] is raw
    assert check_summary(raw, MAIL) is not None  # still works for the real check


def test_a_raw_summary_put_in_a_log_record_by_mistake_is_written_without_its_text(
    tmp_path: Path,
) -> None:
    record = LogRecord(
        request_id="r1",
        task_id="t1",
        timestamp=now_iso(),
        agent="triage",
        model="fake-summarizer",
        step=1,
        step_type=StepType.DECISION,
        input={"summary": RawSummary(MAIL, [MAIL])},
        output=RawSummary(MAIL, [MAIL]),
        duration_ms=0.0,
        status=StepStatus.OK,
    )
    path = tmp_path / "steps.jsonl"
    JsonlLogger(path).write(record)
    assert_no_canary(record.to_json(), path.read_text())


def run_logged(world: World, content: Content, tmp_path: Path) -> tuple[Any, str]:
    """Run one decision with the real JSON-lines logger, as production does."""
    path = tmp_path / "steps.jsonl"
    setup = DecisionSetup(
        threshold=world.setup.threshold,
        local=world.local.decider,
        escalation=world.subagent.decider,
        logger=JsonlLogger(path),
        cloud=world.setup.cloud,
    )
    result = decide("How urgent?", list(OPTIONS), content, setup=setup, scope=SCOPE)
    return result, path.read_text()


@pytest.mark.parametrize(("hostile", "problem"), CASES)
def test_a_hostile_local_and_subagent_answer_is_never_echoed(
    hostile: RawAnswer,
    problem: str,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    world = World(local=[hostile], subagent=[hostile])

    result, log = run_logged(world, local(MAIL), tmp_path)

    assert isinstance(result, NeedsCaptain)
    assert [(a.problem, a.option, a.confidence) for a in result.attempts] == [
        (problem, None, None),
        (problem, None, None),
    ]
    output = json.loads(log)["output"]
    assert output["outcome"] == "needs_captain"
    assert [a["problem"] for a in output["attempts"]] == [problem, problem]
    captured = capfd.readouterr()
    assert_no_canary(repr(result), str(result), log, captured.out, captured.err, caplog.text)


@pytest.mark.parametrize(("hostile", "problem"), CASES)
def test_a_hostile_cloud_answer_is_never_echoed(
    hostile: RawAnswer,
    problem: str,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    world = World(cloud=[hostile], subagent=[hostile], sources=[entry("personal")])

    result, log = run_logged(world, mail("personal", "INBOX", text=MAIL), tmp_path)

    assert world.cloud is not None
    assert len(world.cloud.requests) == 1  # it really was sent
    assert [(a.backend.value, a.problem) for a in result.attempts] == [
        ("cloud", problem),
        ("subagent", problem),
    ]
    assert isinstance(result, NeedsCaptain)
    captured = capfd.readouterr()
    assert_no_canary(repr(result), str(result), log, captured.out, captured.err, caplog.text)


def test_a_backend_error_that_quotes_the_answer_is_logged_by_class_name_only(
    tmp_path: Path,
) -> None:
    world = World(
        cloud=[BackendError(MAIL)],
        local=[BackendError(MAIL)],
        subagent=[RuntimeError(MAIL)],
        sources=[entry("personal")],
    )

    result, log = run_logged(world, mail("personal", "INBOX", text=MAIL), tmp_path)

    assert isinstance(result, NeedsCaptain)
    assert [a.error for a in result.attempts] == ["BackendError", "BackendError", "RuntimeError"]
    assert_no_canary(repr(result), str(result), log)


def test_an_abort_that_quotes_the_answer_is_logged_by_class_name_only(tmp_path: Path) -> None:
    world = World(local=[answer(MAIL, 0.99)], subagent=[Abort(MAIL)])

    with pytest.raises(Abort):
        run_logged(world, local(MAIL), tmp_path)

    log = (tmp_path / "steps.jsonl").read_text()
    output = json.loads(log)["output"]
    assert (output["outcome"], output["error"]) == ("aborted", "Abort")
    assert_no_canary(log)


@pytest.mark.parametrize("returned", [MAIL, {"option": MAIL, "confidence": 0.99}, Shouty()])
def test_a_cloud_backend_that_returns_no_raw_answer_raises_nothing_that_quotes_it(
    returned: object, tmp_path: Path
) -> None:
    """Only the cloud slot can return something that is not a `RawAnswer`: a local slot holds a
    `LocalDecider`, which always builds one (see the next test)."""
    world = World(cloud=[returned], sources=[entry("personal")])  # type: ignore[list-item]

    with pytest.raises(AttributeError, match="has no attribute 'option'") as raised:
        run_logged(world, mail("personal", "INBOX", text=MAIL), tmp_path)

    assert world.cloud is not None
    assert len(world.cloud.requests) == 1  # it really was sent
    assert_no_canary(str(raised.value), repr(raised.value))
    assert_no_canary((tmp_path / "steps.jsonl").read_text())


@pytest.mark.parametrize(
    "reply",
    [MAIL, json.dumps(MAIL), json.dumps([MAIL, 0.99]), "null", f'{{"answer": "{MAIL}"}}'],
)
def test_a_local_model_reply_that_is_not_an_answer_object_is_refused_without_quoting_it(
    reply: str, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    world = World(local=[reply], subagent=[reply])

    result, log = run_logged(world, local(MAIL), tmp_path)

    assert isinstance(result, NeedsCaptain)
    assert [a.problem for a in result.attempts] == [INVALID_OPTION, INVALID_OPTION]
    captured = capfd.readouterr()
    assert_no_canary(repr(result), str(result), log, captured.out, captured.err)
