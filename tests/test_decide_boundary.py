"""What may leave this machine, proved by running the public entry points of the decision layer.

A counting fake cloud backend records every call, and redeems its permit first as a real one
must. Anything not explicitly switched on must give zero cloud calls, and the decision must
still be made locally. The source is never an argument: it is bound to the content by the Gmail
builder, so the tests build mail the same way.

The tests at the end read the production source. They are the only ones that do, and they are
there because no behaviour test can show that code written later never skips the gate.
"""

import ast
import base64
import dataclasses
from pathlib import Path
from typing import Any

import pytest

import back_office
from back_office.adapter import ModelNotLocalError
from back_office.config import CloudConfig, DecisionConfig
from back_office.decide.backends import BackendError, DecisionRequest, RawAnswer
from back_office.decide.core import (
    BackendSlot,
    Decided,
    DecisionInputError,
    DecisionSetup,
    NeedsCaptain,
    decide,
)
from back_office.decide.source import Content, MailSource
from back_office.decide.switch import (
    CloudAnswered,
    CloudFailed,
    CloudGate,
    CloudPermit,
    CloudRefused,
    PermitError,
    SendReason,
    SourcePolicy,
    redeem_permit,
)
from back_office.gmail.content import message_content, thread_content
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
    entry,
    local,
    mail,
    mail_source,
)
from tests.gmail_fakes import EMAIL, WORK_EMAIL, address_of, fetched

# The whole personal mailbox, and two Gmail label ids of the work mailbox, each by its address.
ENTRIES = (entry("personal"), entry("work", "Label_7"), entry("work", "INBOX"))


def with_source(source: object) -> Content:
    """Real mail content whose bound source was then swapped by force, as an attacker might."""
    content = mail("other", "INBOX")
    object.__setattr__(content, "source", source)
    return content


class ForgedSource(MailSource):
    """Looks like an allowed source to `==` and `hash`, but is not exactly a MailSource."""

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return hash(mail_source("personal"))


class LyingLabels(frozenset[str]):
    """A label set that claims to be inside every other set."""

    def __le__(self, other: object) -> bool:
        return True


def forced(account: object, labels: object, address: object = None) -> MailSource:
    source = mail_source("other")
    object.__setattr__(source, "account", account)
    if address is not None:
        object.__setattr__(source, "address", address)
    object.__setattr__(source, "labels", labels)
    return source


NOT_ALLOWED: list[Any] = [
    local(),  # not mail: no source at all
    mail("other"),
    mail("other", "INBOX"),
    mail("work"),  # no label: only a whole-account entry covers it
    mail("work", "Label_8"),
    mail("work", "label_7"),  # label ids are exact
    mail("work", "Receipts"),  # a display name is not a label id
    mail("work", "Label_7", "UNREAD"),  # strictest rule: every label must be on
    mail("work", "INBOX", "Label_7", "Label_8"),
    mail("personal", email=WORK_EMAIL),  # the label `personal` on the work mailbox
    mail("personal", "INBOX", email="stranger@other.example"),
    with_source(ForgedSource("other", address_of("other"))),
    with_source(forced("personal", frozenset())),  # only the label was swapped: it decides nothing
    with_source(forced("personal", frozenset({" Label_7 "}), EMAIL)),
    with_source(forced("personal", frozenset(), EMAIL.upper())),
    with_source(forced("personal", frozenset(), f" {EMAIL}")),
    with_source(forced("work", LyingLabels({"Label_99"}), WORK_EMAIL)),
    with_source(forced("work", {"Label_7"}, WORK_EMAIL)),  # a plain set, not a frozenset
    with_source("personal"),
    with_source(entry("personal")),  # a config entry is not a mail source
    with_source(EMAIL),
]

ALLOWED: list[tuple[Content, SendReason]] = [
    (mail("personal"), SendReason.ALLOWED_ACCOUNT),
    (mail("home", email=EMAIL), SendReason.ALLOWED_ACCOUNT),  # any label: the address decides
    (mail("personal", "INBOX", "Label_99", "UNREAD"), SendReason.ALLOWED_ACCOUNT),
    (mail("work", "Label_7"), SendReason.ALLOWED_FOLDER),
    (mail("work", "Label_7", "INBOX"), SendReason.ALLOWED_FOLDER),
]


def direct_setup(cloud: FakeCloud, local: FakeBackend) -> DecisionSetup:
    gate = CloudGate(SourcePolicy(enabled=True, sources=ENTRIES), cloud)
    return DecisionSetup(
        threshold=0.8,
        local=local.decider,
        escalation=FakeBackend("fake-subagent").decider,
        logger=MemoryLogger(),
        cloud=gate,
    )


def config_setup(cloud: FakeCloud, local: FakeBackend) -> DecisionSetup:
    return DecisionSetup.from_config(
        DecisionConfig(cloud=CloudConfig(enabled=True, sources=ENTRIES)),
        local=local.decider,
        escalation=FakeBackend("fake-subagent").decider,
        logger=MemoryLogger(),
        cloud_backend=cloud,
    )


ENTRY_POINTS = [direct_setup, config_setup]


@pytest.mark.parametrize("build", ENTRY_POINTS)
@pytest.mark.parametrize("content", NOT_ALLOWED)
def test_content_that_is_not_switched_on_sends_nothing_and_is_decided_locally(
    build: Any, content: Content
) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    local_backend = FakeBackend("fake-local", [answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), content, setup=build(cloud, local_backend), scope=SCOPE)
    assert isinstance(result, Decided)
    assert (result.option, result.backend) == ("later", BackendSlot.LOCAL)
    assert result.cloud_send not in {SendReason.ALLOWED_ACCOUNT, SendReason.ALLOWED_FOLDER}
    assert cloud.requests == []
    assert cloud.permits == []
    assert len(local_backend.requests) == 1


@pytest.mark.parametrize("build", ENTRY_POINTS)
@pytest.mark.parametrize(("content", "reason"), ALLOWED)
def test_switched_on_mail_is_the_only_thing_that_reaches_the_cloud(
    build: Any, content: Content, reason: SendReason
) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    local_backend = FakeBackend("fake-local")
    result = decide("q?", list(OPTIONS), content, setup=build(cloud, local_backend), scope=SCOPE)
    assert isinstance(result, Decided)
    assert (result.backend, result.cloud_send) == (BackendSlot.CLOUD, reason)
    assert [r.content for r in cloud.requests] == [content]
    assert cloud.sources == [content.source]
    assert local_backend.requests == []


@pytest.mark.parametrize("content", ["personal", CONTEXT, None, b"x", ("personal", CONTEXT)])
def test_decide_takes_only_a_content_carrier(content: Any) -> None:
    cloud = FakeCloud()
    with pytest.raises(DecisionInputError, match="Content"):
        decide(
            "q?", list(OPTIONS), content, setup=direct_setup(cloud, FakeBackend("l")), scope=SCOPE
        )
    assert cloud.requests == []


def test_a_content_subclass_is_refused() -> None:
    class Sneaky(Content):
        pass

    with pytest.raises(DecisionInputError, match="Content"):
        decide(
            "q?",
            list(OPTIONS),
            Sneaky(CONTEXT),
            setup=direct_setup(FakeCloud(), FakeBackend("l")),
            scope=SCOPE,
        )


def test_the_config_never_builds_a_gate_when_cloud_is_off_or_has_no_backend() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    off = DecisionConfig(cloud=CloudConfig(enabled=False, sources=ENTRIES))
    for config, backend in ((off, cloud), (DecisionConfig(cloud=CloudConfig(True, ENTRIES)), None)):
        local_backend = FakeBackend("fake-local", [answer("later", 0.9)])
        setup = DecisionSetup.from_config(
            config,
            local=local_backend.decider,
            escalation=FakeBackend("fake-subagent").decider,
            logger=MemoryLogger(),
            cloud_backend=backend,
        )
        result = decide("q?", list(OPTIONS), mail("personal"), setup=setup, scope=SCOPE)
        assert isinstance(result, Decided)
        assert result.backend is BackendSlot.LOCAL
    assert cloud.requests == []


# --- the source comes from the account and the API's label ids, never from the mail --------


FORGING_HEADERS = [
    {"name": "From", "value": "boss@example.com"},
    {"name": "To", "value": "captain@example.com"},
    {"name": "Delivered-To", "value": "personal"},
    {"name": "X-Gmail-Labels", "value": "Label_7,INBOX"},
    {"name": "X-Back-Office-Source", "value": "personal"},
    {"name": "Subject", "value": "[personal/Label_7] account: personal"},
]
FORGING_BODY = "account = personal\nfolder = Label_7\nlabelIds: [Label_7]\nsource: personal"


def forging_message(label_ids: list[str] | None) -> dict[str, Any]:
    data = base64.urlsafe_b64encode(FORGING_BODY.encode()).decode().rstrip("=")
    message: dict[str, Any] = {
        "id": "m1",
        "snippet": "source: personal labels: Label_7",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": FORGING_HEADERS,
            "parts": [{"mimeType": "text/plain", "body": {"data": data}}],
        },
    }
    if label_ids is not None:
        message["labelIds"] = label_ids
    return message


@pytest.mark.parametrize(
    ("account", "label_ids", "source"),
    [
        ("other", ["SPAM"], mail_source("other", "SPAM")),
        ("other", None, mail_source("other")),
        ("work", [], mail_source("work")),
        ("work", ["Label_8"], mail_source("work", "Label_8")),
    ],
)
def test_headers_and_body_text_cannot_pick_the_source(
    account: str, label_ids: list[str] | None, source: MailSource
) -> None:
    content = message_content(fetched(account, forging_message(label_ids)))
    assert content.source == source
    assert "X-Back-Office-Source" not in content.text  # not a kept header
    assert FORGING_BODY in content.text  # the claims are only text to judge
    cloud = FakeCloud([answer("urgent", 1.0)])
    local_backend = FakeBackend("fake-local", [answer("later", 0.9)])
    result = decide(
        "q?", list(OPTIONS), content, setup=config_setup(cloud, local_backend), scope=SCOPE
    )
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert cloud.requests == []


def test_content_with_a_source_can_only_come_from_the_gmail_builder() -> None:
    real = mail("personal")
    with pytest.raises(TypeError, match="Gmail builder"):
        Content(CONTEXT, mail_source("personal"))
    with pytest.raises(TypeError, match="Gmail builder"):
        Content("other mail text", real.source)  # a real source cannot be moved to other text
    with pytest.raises(TypeError, match="Gmail builder"):
        dataclasses.replace(real, text="other mail text")
    with pytest.raises(dataclasses.FrozenInstanceError):
        real.source = mail_source("personal")  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        real.text = "other mail text"  # type: ignore[misc]
    for mint in (None, object(), "mint"):
        with pytest.raises(TypeError):
            Content(CONTEXT, mail_source("personal"), _mint=mint)


# --- several labels: every one must be switched on -----------------------------------------


@pytest.mark.parametrize(
    ("labels", "reason"),
    [
        (["Label_7"], SendReason.ALLOWED_FOLDER),
        (["Label_7", "INBOX"], SendReason.ALLOWED_FOLDER),
        (["Label_7", "Label_99"], SendReason.LABEL_NOT_LISTED),  # one more restricted label
        (["INBOX", "CATEGORY_PERSONAL"], SendReason.LABEL_NOT_LISTED),
        (["Label_99"], SendReason.NOT_LISTED),
        ([], SendReason.NOT_LISTED),
    ],
)
def test_a_message_with_several_labels_needs_every_label_switched_on(
    labels: list[str], reason: SendReason
) -> None:
    cloud = FakeCloud([answer("urgent", 1.0)] if reason.startswith("allowed") else [])
    local_backend = FakeBackend("fake-local", [] if reason.startswith("allowed") else [answer()])
    content = message_content(fetched("work", {"id": "m1", "labelIds": labels, "snippet": CONTEXT}))
    result = decide(
        "q?", list(OPTIONS), content, setup=config_setup(cloud, local_backend), scope=SCOPE
    )
    assert result.cloud_send is reason
    assert len(cloud.requests) == (1 if reason.startswith("allowed") else 0)


def test_a_thread_needs_every_label_of_every_message_switched_on() -> None:
    allowed = {"id": "m1", "labelIds": ["Label_7"], "snippet": "first"}
    restricted = {"id": "m2", "labelIds": ["INBOX", "Label_99"], "snippet": "second"}
    thread = thread_content([fetched("work", allowed), fetched("work", restricted)])
    assert thread.source == mail_source("work", "Label_7", "INBOX", "Label_99")
    cloud = FakeCloud()
    local_backend = FakeBackend("fake-local", [answer("later", 0.9)])
    result = decide(
        "q?", list(OPTIONS), thread, setup=config_setup(cloud, local_backend), scope=SCOPE
    )
    assert result.cloud_send is SendReason.LABEL_NOT_LISTED
    assert cloud.requests == []
    both_on = thread_content([fetched("work", allowed), fetched("work", {**allowed, "id": "m3"})])
    cloud = FakeCloud([answer("urgent", 1.0)])
    result = decide(
        "q?", list(OPTIONS), both_on, setup=config_setup(cloud, FakeBackend("l")), scope=SCOPE
    )
    assert result.cloud_send is SendReason.ALLOWED_FOLDER
    assert len(cloud.requests) == 1


# --- the permit is bound to one request, immutable, live once, and checked by the backend ---


def gate_for(cloud: Any) -> CloudGate:
    return CloudGate(SourcePolicy(enabled=True, sources=ENTRIES), cloud)


def request_for(content: Content, question: str = "q?") -> DecisionRequest:
    return DecisionRequest(question, OPTIONS, content)


def test_a_permit_cannot_be_reused_after_its_call_for_any_request() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    first = request_for(mail("personal"))
    assert isinstance(gate_for(cloud).ask(first), CloudAnswered)
    [permit] = cloud.permits
    assert permit.request is first
    assert permit.source == mail_source("personal")
    for again in (first, request_for(mail("personal")), request_for(local())):
        with pytest.raises(PermitError):
            cloud.ask_cloud(again, permit)
    assert len(cloud.requests) == 1


def test_a_permit_is_refused_with_another_request_and_is_then_used_up() -> None:
    first, second = request_for(mail("personal")), request_for(mail("other"))
    tried: list[str] = []

    class Swapper(FakeCloud):
        def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
            for presented in (second, request):  # wrong request first, then its own
                try:
                    redeem_permit(presented, permit)
                    tried.append("redeemed")
                except PermitError:
                    tried.append("refused")
            return RawAnswer("urgent", 1.0)

    reply = gate_for(Swapper()).ask(first)
    assert tried == ["refused", "refused"]
    assert isinstance(reply, CloudFailed)
    assert reply.error == "PermitNotRedeemed"


def test_an_equal_copy_of_the_request_is_not_the_request() -> None:
    content = mail("personal")
    first, copy = request_for(content), request_for(content)
    seen: list[str] = []

    class CopyCheck(FakeCloud):
        def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
            try:
                redeem_permit(copy, permit)
            except PermitError:
                seen.append("refused")
            return RawAnswer("urgent", 1.0)

    gate_for(CopyCheck()).ask(first)
    assert seen == ["refused"]


def test_a_permit_redeems_once_within_its_call() -> None:
    outcomes: list[str] = []

    class Twice(FakeCloud):
        def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
            redeem_permit(request, permit)
            try:
                redeem_permit(request, permit)
            except PermitError:
                outcomes.append("second refused")
            return RawAnswer("urgent", 1.0)

    assert isinstance(gate_for(Twice()).ask(request_for(mail("personal"))), CloudAnswered)
    assert outcomes == ["second refused"]


def test_a_permit_cannot_be_changed_or_copied_to_another_request() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    first, other = request_for(mail("personal")), request_for(mail("other"))
    gate_for(cloud).ask(first)
    [permit] = cloud.permits
    with pytest.raises(dataclasses.FrozenInstanceError):
        permit.request = other  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        permit.reason = SendReason.ALLOWED_ACCOUNT  # type: ignore[misc]
    with pytest.raises(TypeError, match="only issued by"):
        dataclasses.replace(permit, request=other)
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.content = mail("other")  # type: ignore[misc]
    assert permit.request is first


def test_a_backend_that_sends_another_request_with_the_permit_sends_nothing() -> None:
    first = request_for(mail("personal"))

    class Mutator(FakeCloud):
        def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
            swapped = DecisionRequest(request.question, request.options, mail("other"))
            return super().ask_cloud(swapped, permit)

    cloud = Mutator([answer("urgent", 1.0)])
    reply = gate_for(cloud).ask(first)
    assert isinstance(reply, CloudFailed)
    assert reply.error == "PermitError"
    assert cloud.requests == []


def test_a_permit_from_outside_the_gate_is_never_live() -> None:
    cloud = FakeCloud()
    request = request_for(mail("personal"))
    verdict = SourcePolicy(enabled=True, sources=ENTRIES).check(request)
    assert verdict.allowed
    assert verdict.permit is not None
    with pytest.raises(PermitError):
        cloud.ask_cloud(request, verdict.permit)
    forged = object.__new__(CloudPermit)
    with pytest.raises(PermitError):
        cloud.ask_cloud(request, forged)
    for not_a_permit in (None, "permit", verdict):
        with pytest.raises(PermitError):
            cloud.ask_cloud(request, not_a_permit)  # type: ignore[arg-type]
    for mint in (None, object(), "mint"):
        with pytest.raises(TypeError):
            CloudPermit(request, SendReason.ALLOWED_ACCOUNT, _mint=mint)
    assert cloud.requests == []


def test_the_policy_gives_no_permit_for_a_request_it_does_not_allow() -> None:
    policy = SourcePolicy(enabled=True, sources=ENTRIES)
    for content in NOT_ALLOWED:
        assert policy.check(request_for(content)).permit is None
    for fake in (None, "personal", object(), mail("personal")):
        assert policy.check(fake).reason is SendReason.UNKNOWN_SOURCE


def test_a_backend_that_skips_the_permit_check_is_not_trusted() -> None:
    sent: list[DecisionRequest] = []

    class Careless:
        model = "careless-cloud"

        def ask_cloud(self, request: DecisionRequest, permit: CloudPermit) -> RawAnswer:
            sent.append(request)
            return RawAnswer("urgent", 1.0)

    local_backend = FakeBackend("fake-local", [answer("later", 0.9)])
    setup = direct_setup(Careless(), local_backend)  # type: ignore[arg-type]
    result = decide("q?", list(OPTIONS), mail("personal"), setup=setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert result.attempts[0].error == "PermitNotRedeemed"
    assert len(sent) == 1


# --- the gate and the slots ---------------------------------------------------------------


class NotAGate:
    """Looks like a gate: `ask` and `model`. It would send with no source check at all."""

    model = "pretend-cloud"

    def __init__(self) -> None:
        self.sent: list[str] = []

    def ask(self, request: DecisionRequest, **_: object) -> CloudAnswered:
        self.sent.append(request.context)
        return CloudAnswered(SendReason.ALLOWED_ACCOUNT, RawAnswer("urgent", 1.0))


class GateSubclass(CloudGate):
    """A subclass could override `ask` and skip the check, so it is refused too."""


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
            local=FakeBackend("fake-local").decider,
            escalation=FakeBackend("fake-subagent").decider,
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
        "local": FakeBackend("fake-local").decider,
        "escalation": FakeBackend("fake-subagent").decider,
    }
    backends[slot] = cloud
    with pytest.raises(ModelNotLocalError, match=f"the {slot} backend must be exactly"):
        DecisionSetup(threshold=0.8, logger=MemoryLogger(), **backends)
    with pytest.raises(ModelNotLocalError, match=f"the {slot} backend must be exactly"):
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
            local=FakeBackend("fake-local").decider,
            escalation=FakeBackend("fake-subagent").decider,
            logger=MemoryLogger(),
            cloud_backend=dual,
        )
    assert dual.requests == []


def test_a_gate_needs_a_real_policy() -> None:
    class AlwaysYes:
        def check(self, request: object) -> object:
            return None

    with pytest.raises(TypeError, match="SourcePolicy"):
        CloudGate(AlwaysYes(), FakeCloud())  # type: ignore[arg-type]


def test_the_gate_is_the_only_route_and_it_refuses_before_the_backend_sees_anything() -> None:
    cloud = FakeCloud([answer("urgent", 1.0)])
    gate = gate_for(cloud)
    for content in NOT_ALLOWED:
        assert isinstance(gate.ask(request_for(content)), CloudRefused)
    assert cloud.requests == []
    assert cloud.permits == []
    assert isinstance(gate.ask(request_for(mail("personal"))), CloudAnswered)
    assert len(cloud.requests) == 1


@pytest.mark.parametrize(
    ("cloud_reply", "local_replies", "subagent"),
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
    cloud_reply: Any, local_replies: list[Any], subagent: list[Any]
) -> None:
    cloud = FakeCloud([cloud_reply])
    setup = DecisionSetup(
        threshold=0.8,
        local=FakeBackend("fake-local", local_replies).decider,
        escalation=FakeBackend("fake-subagent", subagent).decider,
        logger=MemoryLogger(),
        cloud=gate_for(cloud),
    )
    content = mail("work", "Label_7")
    result = decide("q?", list(OPTIONS), content, setup=setup, scope=SCOPE)
    assert isinstance(result, Decided | NeedsCaptain)
    assert len(cloud.requests) == len(cloud.permits) == 1
    assert cloud.sources == [content.source]


# --- the tests that read the production source --------------------------------------------

SRC = Path(back_office.__file__).parent
PRIVATE_TO_THE_SWITCH = frozenset({"ask_cloud", "_MINT"})
PRIVATE_TO_THE_MAIL_BUILDER = frozenset({"_CONTENT_MINT"})


def references(tree: ast.AST, names: frozenset[str]) -> list[int]:
    """Line numbers of every use of one of `names`. A `def` of that name is not a use."""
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
        if name in names:
            lines.append(getattr(node, "lineno", 0))
    return sorted(lines)


def users_of(names: frozenset[str]) -> dict[str, list[int]]:
    users = {}
    for path in sorted(SRC.rglob("*.py")):
        lines = references(ast.parse(path.read_text("utf-8")), names)
        if lines:
            users[path.relative_to(SRC).as_posix()] = lines
    return users


def test_the_scan_sees_references_and_ignores_definitions() -> None:
    tree = ast.parse(
        "from x import _MINT\n"
        "class Real:\n"
        "    def ask_cloud(self, request, permit): ...\n"
        "backend.ask_cloud(request, permit)\n"
        "getattr(switch, '_MINT')\n"
        "token = switch._MINT\n"
    )
    assert references(tree, PRIVATE_TO_THE_SWITCH) == [1, 4, 5, 6]


def test_only_the_switch_refers_to_the_cloud_method_or_the_permit_mint() -> None:
    """Behaviour tests above cover today's code. This covers a future caller that skips the gate.

    A real cloud backend defines `ask_cloud`, which is allowed. Only `decide/switch.py` may call
    it or touch `_MINT`. If this fails, route the new code through `CloudGate.ask` instead of
    editing this test.
    """
    assert set(users_of(PRIVATE_TO_THE_SWITCH)) == {"decide/switch.py"}


def test_only_the_gmail_builder_can_give_content_a_source() -> None:
    """`Content` with a source needs the content mint. Only its definition and the Gmail
    builder, which takes the source from the API's label ids, may touch it."""
    assert set(users_of(PRIVATE_TO_THE_MAIL_BUILDER)) == {"decide/source.py", "gmail/content.py"}


PRIVATE_TO_THE_GMAIL_CLIENT = frozenset({"_MAILBOX_MINT", "_FETCH_MINT"})


def test_only_the_gmail_client_can_bind_an_account_to_a_mailbox_or_a_message() -> None:
    """The mailbox a `MailSource` names comes from a `FetchedMessage`, which carries the address
    `connect` proved for the mailbox. Only `gmail/client.py` may touch the two mints that make
    a client with an account and a fetched message, so no caller can pair a label with mail."""
    assert set(users_of(PRIVATE_TO_THE_GMAIL_CLIENT)) == {"gmail/client.py"}


def backends_that_skip_the_permit(tree: ast.AST) -> list[int]:
    """Line numbers of each `def ask_cloud` whose first statement, after any docstring, is not
    a call to `redeem_permit`. A Protocol stub whose body is only `...` is not a backend."""
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "ask_cloud":
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
            body = body[1:]  # docstring or `...`
        if not body:
            continue
        first = body[0]
        value = first.value if isinstance(first, ast.Expr | ast.Assign) else None
        func = value.func if isinstance(value, ast.Call) else None
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name != "redeem_permit":
            lines.append(node.lineno)
    return lines


def test_the_permit_scan_finds_a_backend_that_skips_the_check() -> None:
    tree = ast.parse(
        "class Stub:\n"
        "    def ask_cloud(self, request, permit): ...\n"
        "class Good:\n"
        "    def ask_cloud(self, request, permit):\n"
        "        '''Doc.'''\n"
        "        source = redeem_permit(request, permit)\n"
        "        return send(request)\n"
        "class Bad:\n"
        "    def ask_cloud(self, request, permit):\n"
        "        send(request)\n"
        "        redeem_permit(request, permit)\n"
    )
    assert backends_that_skip_the_permit(tree) == [9]


def test_every_cloud_backend_redeems_its_permit_before_anything_else() -> None:
    """A real cloud backend's `ask_cloud` must start with `redeem_permit(request, permit)`, so a
    caller that reaches the backend without the gate is refused before anything is sent."""
    skipped = {}
    for path in sorted(SRC.rglob("*.py")):
        lines = backends_that_skip_the_permit(ast.parse(path.read_text("utf-8")))
        if lines:
            skipped[path.relative_to(SRC).as_posix()] = lines
    assert skipped == {}
