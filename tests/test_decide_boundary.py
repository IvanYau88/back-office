"""What may leave this machine, proved by running the public entry points of the decision layer.

A counting fake cloud backend records every call. Anything not explicitly switched on must give
zero cloud calls, and the decision must still be made locally.
"""

from typing import Any

import pytest

from back_office.config import CloudConfig, DecisionConfig
from back_office.decide.backends import DecisionRequest
from back_office.decide.core import BackendSlot, Decided, DecisionSetup, decide
from back_office.decide.source import Source
from back_office.decide.switch import CloudGate, CloudPermit, CloudRefused, SourcePolicy
from back_office.logs import MemoryLogger
from tests.decide_fakes import CONTEXT, OPTIONS, SCOPE, FakeBackend, FakeCloud, answer

ALLOWED_ACCOUNT = Source("personal")
ALLOWED_FOLDER = Source("work", "Receipts")
ENTRIES = (ALLOWED_ACCOUNT, ALLOWED_FOLDER)

NOT_ALLOWED: list[Any] = [
    None,
    Source("other"),
    Source("work"),
    Source("work", "Inbox"),
    Source("work", "receipts"),
    "personal",
    ("personal", None),
    {"account": "personal"},
    b"personal",
    object(),
]


class ForgedSource(Source):
    """Looks like an allowed source to `==` and `hash`, but is not exactly a Source."""

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return hash(ALLOWED_ACCOUNT)


def malformed_source() -> Source:
    source = Source("work", "Inbox")
    object.__setattr__(source, "account", "personal")
    object.__setattr__(source, "folder", " Receipts ")
    return source


def renamed_source() -> Source:
    source = Source("other")
    object.__setattr__(source, "account", "Personal!")
    return source


def direct_setup(cloud: FakeCloud, local: FakeBackend) -> DecisionSetup:
    gate = CloudGate(SourcePolicy(enabled=True, sources=ENTRIES), cloud)
    return DecisionSetup(
        threshold=0.8,
        local=local,
        escalation=FakeBackend("fake-subagent"),
        logger=MemoryLogger(),
        cloud=gate,
    )


def config_setup(cloud: FakeCloud, local: FakeBackend) -> DecisionSetup:
    return DecisionSetup.from_config(
        DecisionConfig(cloud=CloudConfig(enabled=True, sources=ENTRIES)),
        local=local,
        escalation=FakeBackend("fake-subagent"),
        logger=MemoryLogger(),
        cloud_backend=cloud,
    )


ENTRY_POINTS = [direct_setup, config_setup]


@pytest.mark.parametrize("build", ENTRY_POINTS)
@pytest.mark.parametrize(
    "source",
    [*NOT_ALLOWED, ForgedSource("other"), malformed_source(), renamed_source()],
)
def test_a_source_that_is_not_switched_on_sends_nothing_and_is_decided_locally(
    build: Any, source: object
) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    local = FakeBackend("fake-local", [answer("later", 0.9)])
    result = decide(
        "q?", list(OPTIONS), CONTEXT, setup=build(cloud, local), scope=SCOPE, source=source
    )
    assert isinstance(result, Decided)
    assert (result.option, result.backend) == ("later", BackendSlot.LOCAL)
    assert cloud.requests == []
    assert cloud.permits == []
    assert len(local.requests) == 1


@pytest.mark.parametrize("build", ENTRY_POINTS)
@pytest.mark.parametrize("source", [ALLOWED_ACCOUNT, Source("personal", "Any"), ALLOWED_FOLDER])
def test_a_switched_on_source_is_the_only_thing_that_reaches_the_cloud(
    build: Any, source: Source
) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    local = FakeBackend("fake-local")
    result = decide(
        "q?", list(OPTIONS), CONTEXT, setup=build(cloud, local), scope=SCOPE, source=source
    )
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.CLOUD
    assert len(cloud.requests) == 1
    assert [p.source for p in cloud.permits] == [source]
    assert local.requests == []


@pytest.mark.parametrize("build", ENTRY_POINTS)
def test_without_a_source_argument_nothing_is_sent(build: Any) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    local = FakeBackend("fake-local", [answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), CONTEXT, setup=build(cloud, local), scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert cloud.requests == []


def test_the_config_never_builds_a_gate_when_cloud_is_off_or_has_no_backend() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    off = DecisionConfig(cloud=CloudConfig(enabled=False, sources=ENTRIES))
    for config, backend in ((off, cloud), (DecisionConfig(cloud=CloudConfig(True, ENTRIES)), None)):
        local = FakeBackend("fake-local", [answer("later", 0.9)])
        setup = DecisionSetup.from_config(
            config,
            local=local,
            escalation=FakeBackend("fake-subagent"),
            logger=MemoryLogger(),
            cloud_backend=backend,
        )
        result = decide(
            "q?", list(OPTIONS), CONTEXT, setup=setup, scope=SCOPE, source=ALLOWED_ACCOUNT
        )
        assert isinstance(result, Decided)
        assert result.backend is BackendSlot.LOCAL
    assert cloud.requests == []


def test_a_cloud_backend_put_in_a_local_slot_is_never_called() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    setup = DecisionSetup(
        threshold=0.8,
        local=cloud,  # type: ignore[arg-type]
        escalation=cloud,  # type: ignore[arg-type]
        logger=MemoryLogger(),
    )
    decide("q?", list(OPTIONS), CONTEXT, setup=setup, scope=SCOPE, source=ALLOWED_ACCOUNT)
    assert cloud.requests == []


def test_the_gate_is_the_only_route_and_it_refuses_before_the_backend_sees_anything() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    gate = CloudGate(SourcePolicy(enabled=True, sources=ENTRIES), cloud)
    request = DecisionRequest("q?", OPTIONS, CONTEXT)
    for source in NOT_ALLOWED:
        assert isinstance(gate.ask(request, source), CloudRefused)
    assert cloud.requests == []
    assert not hasattr(gate, "__dict__")


def test_a_caller_cannot_make_a_permit_to_call_the_backend_directly() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    for mint in (None, object(), "mint"):
        with pytest.raises(TypeError):
            CloudPermit(Source("other"), _mint=mint)
    assert cloud.requests == []
    policy = SourcePolicy(enabled=True, sources=ENTRIES)
    assert policy.check(Source("other")).permit is None
    assert policy.check(ALLOWED_ACCOUNT).permit is not None
