"""The DECISION step-log record: which backend answered, and nothing it must not hold."""

import json
from pathlib import Path
from typing import Any

import pytest

from back_office.adapter import ModelNotLocalError
from back_office.decide.backends import BackendError
from back_office.decide.core import DecisionSetup, LogScope, decide
from back_office.decide.source import Content
from back_office.decide.switch import CloudGate, SourcePolicy
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType
from tests.decide_fakes import (
    CONTEXT,
    OPTIONS,
    SCOPE,
    Abort,
    FakeBackend,
    RateLimit,
    World,
    answer,
    entry,
    forced,
    local,
    mail,
)
from tests.gmail_fakes import EMAIL, WORK_EMAIL

PERSONAL = entry("personal")
KEY = "KEY-CANARY-s3cr3t"


def one_record(world: World, content: Content | None = None) -> LogRecord:
    content = local() if content is None else content
    decide("How urgent?", list(OPTIONS), content, setup=world.setup, scope=SCOPE)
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
        "error": None,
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
    record = one_record(world, mail("personal", "INBOX", "Label_3"))
    assert isinstance(record.output, dict)
    assert (record.output["backend"], record.output["cloud_send"]) == ("cloud", "allowed_account")
    assert record.model == "fake-cloud"
    assert isinstance(record.input, dict)
    assert record.input["source"] == {
        "account": "personal",
        "address": EMAIL,
        "labels": ["INBOX", "Label_3"],
    }


def test_the_record_names_the_mailbox_the_switch_matched_not_only_its_label() -> None:
    """The label is a display name, so it cannot say which mailbox `cloud_send` is about: the
    personal mailbox signed in as `home` is sent, and a work sign-in recorded as `personal` is
    not. The record carries the proven address, so an audit reads the right mailbox."""
    sent = one_record(
        World(cloud=[answer("urgent", 0.9)], sources=[PERSONAL]), mail("home", "INBOX", email=EMAIL)
    )
    assert isinstance(sent.input, dict)
    assert isinstance(sent.output, dict)
    assert sent.input["source"] == {"account": "home", "address": EMAIL, "labels": ["INBOX"]}
    assert (sent.output["backend"], sent.output["cloud_send"]) == ("cloud", "allowed_account")

    kept = one_record(
        World(cloud=[], local=[answer("later", 0.9)], sources=[PERSONAL]),
        mail("personal", "INBOX", email=WORK_EMAIL),
    )
    assert isinstance(kept.input, dict)
    assert isinstance(kept.output, dict)
    assert kept.input["source"] == {
        "account": "personal",
        "address": WORK_EMAIL,
        "labels": ["INBOX"],
    }
    assert (kept.output["backend"], kept.output["cloud_send"]) == ("local", "not_listed")
    for record in (sent, kept):
        assert CONTEXT not in record.to_json()


def test_a_source_whose_address_was_changed_after_it_was_built_is_logged_as_none() -> None:
    content = mail("personal", "INBOX")
    object.__setattr__(content.source, "address", f"{CONTEXT} <{EMAIL}>")
    record = one_record(World(cloud=[], local=[answer("later", 0.9)], sources=[PERSONAL]), content)
    assert isinstance(record.input, dict)
    assert isinstance(record.output, dict)
    assert record.input["source"] is None
    assert record.output["cloud_send"] == "unknown_source"
    assert CONTEXT not in record.to_json()


@pytest.mark.parametrize(
    ("failure", "reason"), [(BackendError("x"), "backend_error"), (RateLimit("x"), "rate_limited")]
)
def test_a_fallback_to_local_is_visible_with_its_reason(failure: Exception, reason: str) -> None:
    world = World(cloud=[failure], local=[answer("later", 0.9)], sources=[PERSONAL])
    record = one_record(world, mail("personal"))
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
    record = one_record(world, mail("other"))
    assert isinstance(record.output, dict)
    assert record.output["cloud_send"] == "not_listed"
    assert record.output["backend"] == "local"


def test_a_malformed_source_is_logged_as_none() -> None:
    world = World(cloud=[answer()], local=[answer("later", 0.9)], sources=[PERSONAL])
    record = one_record(world, forced("personal"))
    assert isinstance(record.input, dict)
    assert record.input["source"] is None
    assert isinstance(record.output, dict)
    assert record.output["cloud_send"] == "unknown_source"


@pytest.mark.parametrize("content", [local(), mail("other"), mail("personal")])
def test_the_context_text_is_never_logged_whichever_way_the_decision_goes(
    tmp_path: Path, content: Content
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
        local=world.local.decider,
        escalation=world.subagent.decider,
        logger=JsonlLogger(path),
        cloud=world.setup.cloud,
    )
    decide("How urgent?", list(OPTIONS), content, setup=world.setup, scope=SCOPE)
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
        local=world.local.decider,
        escalation=world.subagent.decider,
        logger=JsonlLogger(path),
    )
    scope = LogScope(request_id="req-9", task_id="task-9", agent="mail", step=3)
    decide("q?", list(OPTIONS), local(), setup=world.setup, scope=scope)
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
        decide("q?", [], local(), setup=world.setup, scope=SCOPE)
    assert world.logger.records == []
    assert FakeBackend("x").requests == []


# --- a record is written whenever anything may have been sent -----------------------------


def aborted_world(**kwargs: Any) -> World:
    return World(sources=[PERSONAL], **kwargs)


def test_a_record_is_written_when_a_later_step_is_cut_short_after_the_cloud_was_asked() -> None:
    world = aborted_world(cloud=[RateLimit(f"429 {KEY}")], local=[Abort()])
    with pytest.raises(Abort):
        decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert world.cloud is not None
    assert len(world.cloud.requests) == 1
    (record,) = world.logger.records
    assert record.step_type is StepType.DECISION
    assert record.status is StepStatus.ERROR
    assert isinstance(record.output, dict)
    assert record.output["outcome"] == "aborted"
    assert record.output["error"] == "Abort"
    assert (record.output["option"], record.output["backend"]) == (None, None)
    assert record.output["cloud_send"] == "allowed_account"
    assert record.output["fallback"] == "rate_limited"
    assert [(a["backend"], a["problem"]) for a in record.output["attempts"]] == [
        ("cloud", "rate_limited")
    ]
    assert "CONTEXT-CANARY" not in record.to_json()
    assert KEY not in record.to_json()


def test_a_record_says_the_send_was_allowed_when_the_cloud_backend_itself_is_cut_short() -> None:
    world = aborted_world(cloud=[Abort()])
    with pytest.raises(Abort):
        decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    (record,) = world.logger.records
    assert isinstance(record.output, dict)
    assert record.output["outcome"] == "aborted"
    assert record.output["cloud_send"] == "allowed_account"
    assert record.output["attempts"] == []


@pytest.mark.parametrize(("content", "reason"), [(local(), "no_source"), (mail("x"), "not_listed")])
def test_an_aborted_call_that_sent_nothing_says_so(content: Content, reason: str) -> None:
    world = aborted_world(cloud=[answer()], local=[Abort()])
    with pytest.raises(Abort):
        decide("q?", list(OPTIONS), content, setup=world.setup, scope=SCOPE)
    (record,) = world.logger.records
    assert isinstance(record.output, dict)
    assert record.output["cloud_send"] == reason
    assert world.cloud is not None
    assert world.cloud.requests == []


# --- each backend's model is read once, before anything is sent ---------------------------


class ModelProbe:
    """A `model` that counts its reads, and can be made to fail or to return a bad value."""

    def __init__(self, name: Any = "probe") -> None:
        self.reads = 0
        self._name = name

    @property
    def model(self) -> str:
        self.reads += 1
        if isinstance(self._name, Exception):
            raise self._name
        return self._name  # type: ignore[no-any-return]


class ProbeBackend(ModelProbe):
    """A hosted-looking local backend: only `model` and `answer`. Every local slot refuses it."""

    def __init__(self, name: Any, replies: Any = ()) -> None:
        super().__init__(name)
        self._replies = list(replies)
        self.requests: list[Any] = []

    def answer(self, request: Any) -> Any:
        self.requests.append(request)
        return self._replies.pop(0)


class ProbeCloud(ModelProbe):
    def __init__(self, name: Any, replies: Any = ()) -> None:
        super().__init__(name)
        self._replies = list(replies)
        self.requests: list[Any] = []

    def ask_cloud(self, request: Any, permit: Any) -> Any:
        self.requests.append(request)
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def probe_gate(cloud: Any) -> CloudGate:
    return CloudGate(SourcePolicy(enabled=True, sources=[PERSONAL]), cloud)


def probe_setup(local: Any, subagent: Any, cloud: Any = None, logger: Any = None) -> DecisionSetup:
    """A setup over `local` and `subagent`: a `FakeBackend`'s real decider, or anything else."""
    return DecisionSetup(
        threshold=0.8,
        local=local.decider if isinstance(local, FakeBackend) else local,
        escalation=subagent.decider if isinstance(subagent, FakeBackend) else subagent,
        logger=logger or World().logger,
        cloud=cloud,
    )


def test_every_model_string_is_read_once_however_many_decisions_and_attempts_run() -> None:
    local = FakeBackend("m-local", [answer("later", 0.2), answer("later", 0.2)])
    subagent = FakeBackend("m-subagent", [answer("ignore", 0.9), answer("ignore", 0.9)])
    cloud = ProbeCloud("m-cloud", [RateLimit("x"), answer("urgent", 0.1)])
    logger = World().logger
    setup = probe_setup(local, subagent, probe_gate(cloud), logger)
    for _ in range(2):
        decide("q?", list(OPTIONS), mail("personal"), setup=setup, scope=SCOPE)
    assert cloud.reads == 1
    # A local decider's model is the name its `LocalModel` was made with, read once from it.
    assert (setup.local_model, setup.escalation_model) == ("m-local", "m-subagent")
    assert (len(local.requests), len(subagent.requests)) == (2, 2)
    models = {
        a["model"]
        for r in logger.records
        if isinstance(r.output, dict)
        for a in r.output["attempts"]
    }
    assert models == {"m-cloud", "m-local", "m-subagent"}


def test_a_cloud_model_that_cannot_be_read_stops_the_setup_before_anything_is_sent() -> None:
    local, subagent = FakeBackend("m-local"), FakeBackend("m-subagent")
    cloud = ProbeCloud(RuntimeError("model lookup failed"), [answer("urgent", 1.0)])
    with pytest.raises(RuntimeError, match="model lookup failed"):
        probe_setup(local, subagent, probe_gate(cloud))
    assert (local.requests, subagent.requests, cloud.requests) == ([], [], [])


@pytest.mark.parametrize("slot", ["local", "escalation"])
def test_a_local_backend_with_a_model_that_cannot_be_read_is_refused_before_it_is_read(
    slot: str,
) -> None:
    """Only a `LocalDecider` fills a local slot, so the setup refuses anything else by what it
    is, before it reads its model or sends anything."""
    broken = ProbeBackend(RuntimeError("model lookup failed"), [answer("urgent", 1.0)])
    local = broken if slot == "local" else FakeBackend("m-local")
    subagent = broken if slot == "escalation" else FakeBackend("m-subagent")
    cloud = ProbeCloud("m-cloud", [answer("urgent", 1.0)])
    with pytest.raises(ModelNotLocalError, match=f"the {slot} backend must be exactly"):
        probe_setup(local, subagent, probe_gate(cloud))
    assert (broken.reads, broken.requests, cloud.requests) == (0, [], [])


@pytest.mark.parametrize("model", ["", "   ", None, 3, b"m"])
def test_a_backend_model_must_be_a_non_blank_string(model: Any) -> None:
    with pytest.raises(TypeError, match="model"):
        probe_setup(FakeBackend(model), FakeBackend("m-subagent"))
    with pytest.raises(TypeError, match="model"):
        probe_setup(FakeBackend("m-local"), FakeBackend(model))
    with pytest.raises(TypeError, match="model"):
        probe_gate(ProbeCloud(model))
