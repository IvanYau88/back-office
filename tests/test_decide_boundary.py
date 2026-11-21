"""What may leave this machine, proved by running the public entry points of the decision layer.

A counting fake cloud backend records every call. Anything not explicitly switched on must give
zero cloud calls, and the decision must still be made locally.

One test at the end reads the production source. It is the only one that does, and it is there
because no behaviour test can show that code written later never calls the cloud method.
"""

import ast
from pathlib import Path
from typing import Any

import pytest

import back_office
from back_office.config import CloudConfig, DecisionConfig
from back_office.decide.backends import BackendError, DecisionRequest, RawAnswer
from back_office.decide.core import BackendSlot, Decided, DecisionSetup, NeedsCaptain, decide
from back_office.decide.source import Source
from back_office.decide.switch import (
    CloudAnswered,
    CloudGate,
    CloudPermit,
    CloudRefused,
    SendReason,
    SourcePolicy,
)
from back_office.logs import MemoryLogger
from tests.decide_fakes import (
    CONTEXT,
    OPTIONS,
    SCOPE,
    DualCloud,
    FakeBackend,
    FakeCloud,
    RateLimit,
    answer,
)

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
    build: Any, source: Any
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


class NotAGate:
    """Looks like a gate: `ask` and `model`. It would send with no source check at all."""

    model = "pretend-cloud"

    def __init__(self) -> None:
        self.sent: list[str] = []

    def ask(self, request: DecisionRequest, source: object) -> CloudAnswered:
        self.sent.append(request.context)
        return CloudAnswered(SendReason.ALLOWED_ACCOUNT, RawAnswer("urgent", 1.0))


class GateSubclass(CloudGate):
    """A subclass could override `ask` and skip the check, so it is refused too."""


def gate_for(cloud: Any) -> CloudGate:
    return CloudGate(SourcePolicy(enabled=True, sources=ENTRIES), cloud)


@pytest.mark.parametrize(
    "slot",
    [
        NotAGate(),
        GateSubclass(SourcePolicy(enabled=True, sources=ENTRIES), FakeCloud()),
        FakeCloud(),
    ],
)
def test_the_cloud_slot_takes_exactly_a_cloud_gate_or_nothing(slot: Any) -> None:
    with pytest.raises(TypeError, match="CloudGate"):
        DecisionSetup(
            threshold=0.8,
            local=FakeBackend("fake-local"),
            escalation=FakeBackend("fake-subagent"),
            logger=MemoryLogger(),
            cloud=slot,
        )
    if isinstance(slot, NotAGate):
        assert slot.sent == []
    if isinstance(slot, FakeCloud):
        assert slot.requests == []


@pytest.mark.parametrize("cloud_class", [FakeCloud, DualCloud])
@pytest.mark.parametrize("slot", ["local", "escalation"])
def test_a_cloud_backend_cannot_be_put_in_a_local_or_escalation_slot(
    cloud_class: type[FakeCloud], slot: str
) -> None:
    cloud = cloud_class([answer("urgent", 1.0)])
    backends: dict[str, Any] = {
        "local": FakeBackend("fake-local"),
        "escalation": FakeBackend("fake-subagent"),
    }
    backends[slot] = cloud
    with pytest.raises(TypeError, match="ask_cloud"):
        DecisionSetup(threshold=0.8, logger=MemoryLogger(), **backends)
    with pytest.raises(TypeError, match="ask_cloud"):
        DecisionSetup.from_config(
            DecisionConfig(cloud=CloudConfig(enabled=True, sources=ENTRIES)),
            logger=MemoryLogger(),
            cloud_backend=FakeCloud(),
            **backends,
        )
    assert cloud.requests == []


def test_a_cloud_backend_that_also_implements_answer_cannot_make_a_gate() -> None:
    dual = DualCloud([answer("urgent", 1.0)])
    with pytest.raises(TypeError, match="answer"):
        gate_for(dual)
    with pytest.raises(TypeError, match="answer"):
        DecisionSetup.from_config(
            DecisionConfig(cloud=CloudConfig(enabled=True, sources=ENTRIES)),
            local=FakeBackend("fake-local"),
            escalation=FakeBackend("fake-subagent"),
            logger=MemoryLogger(),
            cloud_backend=dual,
        )
    assert dual.requests == []


def test_a_gate_needs_a_real_policy() -> None:
    class AlwaysYes:
        def check(self, source: object) -> object:
            return None

    with pytest.raises(TypeError, match="SourcePolicy"):
        CloudGate(AlwaysYes(), FakeCloud())  # type: ignore[arg-type]


def test_the_gate_is_the_only_route_and_it_refuses_before_the_backend_sees_anything() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    gate = gate_for(cloud)
    request = DecisionRequest("q?", OPTIONS, CONTEXT)
    for source in [*NOT_ALLOWED, ForgedSource("other"), malformed_source(), renamed_source()]:
        assert isinstance(gate.ask(request, source), CloudRefused)
    assert cloud.requests == []
    assert cloud.permits == []
    assert isinstance(gate.ask(request, ALLOWED_ACCOUNT), CloudAnswered)
    assert len(cloud.requests) == 1


@pytest.mark.parametrize(
    ("cloud_reply", "local", "subagent"),
    [
        (answer("urgent", 0.3), [], [answer("ignore", 0.9)]),  # cloud unsure -> subagent
        (answer("nope", 1.0), [], [answer("ignore", 0.9)]),  # cloud invalid -> subagent
        (answer("urgent", 0.3), [], [answer("ignore", 0.1)]),  # -> needs the captain
        (RateLimit("429"), [answer("later", 0.9)], []),  # cloud fails -> local
        (BackendError("x"), [answer("later", 0.2)], [answer("ignore", 0.9)]),  # -> subagent
        (BackendError("x"), [BackendError("y")], [answer("ignore", 0.9)]),
        (BackendError("x"), [answer("later", 0.2)], [BackendError("z")]),  # -> needs the captain
    ],
)
def test_no_path_after_the_first_cloud_request_asks_the_cloud_again(
    cloud_reply: Any, local: list[Any], subagent: list[Any]
) -> None:
    cloud = FakeCloud([cloud_reply])
    setup = DecisionSetup(
        threshold=0.8,
        local=FakeBackend("fake-local", local),
        escalation=FakeBackend("fake-subagent", subagent),
        logger=MemoryLogger(),
        cloud=gate_for(cloud),
    )
    result = decide("q?", list(OPTIONS), CONTEXT, setup=setup, scope=SCOPE, source=ALLOWED_FOLDER)
    assert isinstance(result, Decided | NeedsCaptain)
    assert len(cloud.requests) == len(cloud.permits) == 1
    assert [p.source for p in cloud.permits] == [ALLOWED_FOLDER]


def test_a_caller_cannot_make_a_permit_to_call_the_backend_directly() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    for mint in (None, object(), "mint"):
        with pytest.raises(TypeError):
            CloudPermit(Source("other"), _mint=mint)
    assert cloud.requests == []
    policy = SourcePolicy(enabled=True, sources=ENTRIES)
    assert policy.check(Source("other")).permit is None
    assert policy.check(ALLOWED_ACCOUNT).permit is not None


# --- the one test that reads the production source ----------------------------------------

SRC = Path(back_office.__file__).parent
PRIVATE_TO_THE_SWITCH = {"ask_cloud", "_MINT"}


def references_to_the_cloud_method_or_the_mint(tree: ast.AST) -> list[int]:
    """Line numbers of every use of `ask_cloud` or `_MINT`. A `def ask_cloud` is not a use."""
    lines = []
    for node in ast.walk(tree):
        name = None
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.alias):
            name = node.name.split(".")[-1]
        elif isinstance(node, ast.keyword):
            name = node.arg
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            name = node.value  # getattr(obj, "ask_cloud")
        if name in PRIVATE_TO_THE_SWITCH:
            lines.append(getattr(node, "lineno", 0))
    return sorted(lines)


def test_the_scan_sees_references_and_ignores_definitions() -> None:
    tree = ast.parse(
        "from x import _MINT\n"
        "class Real:\n"
        "    def ask_cloud(self, request, permit): ...\n"
        "backend.ask_cloud(request, permit)\n"
        "getattr(switch, '_MINT')\n"
        "token = switch._MINT\n"
    )
    assert references_to_the_cloud_method_or_the_mint(tree) == [1, 4, 5, 6]


def test_only_the_switch_refers_to_the_cloud_method_or_the_permit_mint() -> None:
    """Behaviour tests above cover today's code. This covers a future caller that skips the gate.

    A real cloud backend defines `ask_cloud`, which is allowed. Only `decide/switch.py` may call
    it or touch `_MINT`. If this fails, route the new code through `CloudGate.ask` instead of
    editing this test.
    """
    users = {}
    for path in sorted(SRC.rglob("*.py")):
        lines = references_to_the_cloud_method_or_the_mint(ast.parse(path.read_text("utf-8")))
        if lines:
            users[path.relative_to(SRC).as_posix()] = lines
    assert set(users) == {"decide/switch.py"}, users
