"""The per-source switch: default deny, and a denied source never reaches the cloud backend."""

from typing import Any

import pytest

from back_office.decide.backends import BackendError, DecisionRequest, Problem
from back_office.decide.core import BackendSlot, Decided, NeedsCaptain, decide
from back_office.decide.source import Content, MailSource, Source
from back_office.decide.switch import (
    CloudGate,
    CloudPermit,
    CloudRefused,
    SendReason,
    SourcePolicy,
)
from tests.decide_fakes import (
    CONTEXT,
    OPTIONS,
    SCOPE,
    FakeCloud,
    RateLimit,
    World,
    answer,
    entry,
    local,
    mail,
    mail_source,
)
from tests.gmail_fakes import EMAIL, WORK_EMAIL

PERSONAL = entry("personal")
WORK_RECEIPTS = entry("work", "Label_7")  # a folder entry is a Gmail label id


def policy(*sources: Source, enabled: bool = True) -> SourcePolicy:
    return SourcePolicy(enabled=enabled, sources=sources)


def src(account: str, *labels: str) -> MailSource:
    return mail_source(account, *labels)


def request(content: Content) -> DecisionRequest:
    return DecisionRequest("q?", OPTIONS, content)


def forced(source: object) -> Content:
    """Real mail content whose bound source was then swapped by force."""
    content = mail("other")
    object.__setattr__(content, "source", source)
    return content


# --- the policy itself -------------------------------------------------------------------


def test_the_default_is_deny_for_every_source() -> None:
    nothing = policy()
    allowed = {SendReason.ALLOWED_ACCOUNT, SendReason.ALLOWED_FOLDER}
    for source in (src("personal"), src("work", "Label_7"), src("a", "b"), None, "personal"):
        assert nothing.reason_for(source) not in allowed
    for content in (mail("personal"), mail("work", "Label_7"), local()):
        verdict = nothing.check(request(content))
        assert not verdict.allowed
        assert verdict.permit is None


@pytest.mark.parametrize(
    ("entries", "source", "reason"),
    [
        # a whole-account entry covers all mail of the account, whatever its labels
        ([PERSONAL], src("personal"), SendReason.ALLOWED_ACCOUNT),
        ([PERSONAL], src("personal", "INBOX"), SendReason.ALLOWED_ACCOUNT),
        ([PERSONAL], src("personal", "Anything at all", "UNREAD"), SendReason.ALLOWED_ACCOUNT),
        # the address decides, whatever label the sign-in was given
        ([PERSONAL], MailSource("home", EMAIL), SendReason.ALLOWED_ACCOUNT),
        ([PERSONAL], MailSource("personal", WORK_EMAIL), SendReason.NOT_LISTED),
        ([PERSONAL], MailSource("personal", "captain@example.co"), SendReason.NOT_LISTED),
        ([PERSONAL], MailSource("personal", f"x{EMAIL}"), SendReason.NOT_LISTED),
        (
            [WORK_RECEIPTS],
            MailSource("work", EMAIL, frozenset({"Label_7"})),
            SendReason.NOT_LISTED,
        ),
        (
            [WORK_RECEIPTS],
            MailSource("personal", WORK_EMAIL, frozenset({"Label_7"})),
            SendReason.ALLOWED_FOLDER,
        ),
        # a folder entry covers mail whose labels are all listed
        ([WORK_RECEIPTS], src("work", "Label_7"), SendReason.ALLOWED_FOLDER),
        ([PERSONAL, WORK_RECEIPTS], src("work", "Label_7"), SendReason.ALLOWED_FOLDER),
        # not listed
        ([PERSONAL], src("work"), SendReason.NOT_LISTED),
        ([PERSONAL], src("personal2"), SendReason.NOT_LISTED),
        ([PERSONAL], src("Personal".lower() + "-"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], src("work"), SendReason.NOT_LISTED),  # no label: not covered
        ([WORK_RECEIPTS], src("work", "INBOX"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], src("work", "label_7"), SendReason.NOT_LISTED),  # exact match only
        ([WORK_RECEIPTS], src("work", "Label_7/2026"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], src("work", "Label_70"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], src("personal", "Label_7"), SendReason.NOT_LISTED),
        ([], src("personal"), SendReason.NOT_LISTED),
        # several labels: every one must be listed
        ([WORK_RECEIPTS], src("work", "Label_7", "INBOX"), SendReason.LABEL_NOT_LISTED),
        (
            [WORK_RECEIPTS, entry("work", "INBOX")],
            src("work", "Label_7", "INBOX"),
            SendReason.ALLOWED_FOLDER,
        ),
        # missing and malformed sources
        ([PERSONAL], None, SendReason.NO_SOURCE),
        ([PERSONAL], "personal", SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], ("personal", None), SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], entry("personal"), SendReason.UNKNOWN_SOURCE),  # an entry, not mail
        ([PERSONAL], {"account": "personal"}, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], EMAIL, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], {"address": EMAIL}, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], b"personal", SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], 1, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], object(), SendReason.UNKNOWN_SOURCE),
    ],
)
def test_the_deny_by_default_matrix(
    entries: list[Source], source: object, reason: SendReason
) -> None:
    assert policy(*entries).reason_for(source) is reason


@pytest.mark.parametrize("content", [local(), mail("personal"), mail("work", "Label_7")])
def test_with_the_cloud_backend_off_nothing_is_allowed_even_if_listed(content: Content) -> None:
    verdict = policy(PERSONAL, WORK_RECEIPTS, enabled=False).check(request(content))
    assert verdict.reason is SendReason.CLOUD_DISABLED
    assert not verdict.allowed


def test_a_subclass_cannot_pose_as_a_listed_source() -> None:
    class Liar(MailSource):
        def __eq__(self, other: object) -> bool:
            return True

        def __hash__(self) -> int:
            return hash(src("personal"))

    liar = Liar("personal", EMAIL)
    assert policy(PERSONAL).reason_for(liar) is SendReason.UNKNOWN_SOURCE
    assert policy(PERSONAL).check(request(forced(liar))).permit is None


def test_a_source_changed_after_it_was_built_is_checked_again() -> None:
    for address in ("CAPTAIN@WORK.EXAMPLE", f"{WORK_EMAIL} ", "work", 7, None):
        source = src("work", "Label_7")
        object.__setattr__(source, "address", address)
        assert policy(PERSONAL, WORK_RECEIPTS).reason_for(source) is SendReason.UNKNOWN_SOURCE
    relabelled = src("work", "Label_7")
    object.__setattr__(relabelled, "account", "personal")  # the label decides nothing
    assert policy(PERSONAL).reason_for(relabelled) is SendReason.NOT_LISTED
    for labels in (frozenset({7}), frozenset({" Label_7"}), {"Label_7"}, ["Label_7"], "Label_7"):
        bad = src("work", "Label_7")
        object.__setattr__(bad, "labels", labels)
        assert policy(WORK_RECEIPTS).reason_for(bad) is SendReason.UNKNOWN_SOURCE


@pytest.mark.parametrize(
    ("address", "folder"),
    [
        ("", None),
        ("personal", None),  # an account label is not an address
        ("Captain@example.com", None),  # one spelling only: lowercase
        ("captain@example.com ", None),
        (" captain@example.com", None),
        ("captain @example.com", None),
        ("captain@example.com\n", None),
        ("captain@@example.com", None),
        ("captain@a@example.com", None),
        ("@example.com", None),
        ("captain@", None),
        ("c" * 65 + "@example.com", None),
        ("captain@" + "e" * 256, None),
        ("captain\x00@example.com", None),
        (None, None),
        (3, None),
        (b"captain@example.com", None),
        (EMAIL, ""),
        (EMAIL, " Receipts"),
        (EMAIL, "Receipts "),
        (EMAIL, "Re\nceipts"),
        (EMAIL, "x" * 256),
        (EMAIL, 3),
        (EMAIL, b"x"),
    ],
)
def test_a_malformed_source_cannot_be_built(address: Any, folder: Any) -> None:
    with pytest.raises(ValueError, match="source"):
        Source(address, folder)
    with pytest.raises(ValueError, match="source"):
        MailSource("personal", address, frozenset() if folder is None else frozenset({folder}))


@pytest.mark.parametrize(
    "account", ["", "Personal", "a b", "-a", "a" * 33, "personal/work", "personal\n", None, 3]
)
def test_a_mail_source_with_a_malformed_label_cannot_be_built(account: Any) -> None:
    with pytest.raises(ValueError, match="source account"):
        MailSource(account, EMAIL)


def test_a_str_subclass_cannot_pose_as_an_address() -> None:
    class Shifty(str):
        def casefold(self) -> str:
            return EMAIL

    for build in (Source, lambda address: MailSource("personal", address)):
        with pytest.raises(ValueError, match="source address"):
            build(Shifty(WORK_EMAIL))


@pytest.mark.parametrize("labels", [{"INBOX"}, ["INBOX"], ("INBOX",), "INBOX", None])
def test_mail_labels_must_be_a_frozenset(labels: Any) -> None:
    with pytest.raises(ValueError, match="frozenset"):
        MailSource("personal", EMAIL, labels)


@pytest.mark.parametrize(
    "entries",
    [
        [PERSONAL, PERSONAL],
        [WORK_RECEIPTS, WORK_RECEIPTS],
        [entry("work"), WORK_RECEIPTS],  # a folder inside an account that is already on
        [WORK_RECEIPTS, entry("work")],
        ["personal"],
        [None],
    ],
)
def test_repeated_ambiguous_or_malformed_entries_are_refused(entries: list[Any]) -> None:
    with pytest.raises(ValueError, match=r"source|ambiguous|more than once"):
        SourcePolicy(enabled=True, sources=entries)


@pytest.mark.parametrize("enabled", [1, "true", None, 0])
def test_the_enabled_flag_must_be_a_real_bool(enabled: Any) -> None:
    with pytest.raises(TypeError):
        SourcePolicy(enabled=enabled, sources=[PERSONAL])


def test_two_folders_of_one_account_and_the_account_alone_elsewhere_is_fine() -> None:
    p = policy(entry("work", "Label_7"), entry("work", "Label_8"), PERSONAL)
    assert p.reason_for(src("work", "Label_8")) is SendReason.ALLOWED_FOLDER
    assert p.reason_for(src("work", "Label_7")) is SendReason.ALLOWED_FOLDER
    assert p.reason_for(src("work", "Label_7", "Label_8")) is SendReason.ALLOWED_FOLDER
    assert p.reason_for(src("work", "INBOX")) is SendReason.NOT_LISTED


# --- a permit cannot be forged by accident -----------------------------------------------


def test_only_the_policy_can_issue_a_permit() -> None:
    allowed = request(mail("personal", "INBOX"))
    with pytest.raises(TypeError, match="only issued by"):
        CloudPermit(allowed, SendReason.ALLOWED_ACCOUNT)
    with pytest.raises(TypeError, match="only issued by"):
        CloudPermit(allowed, SendReason.ALLOWED_ACCOUNT, _mint=object())
    verdict = policy(PERSONAL).check(allowed)
    assert verdict.permit is not None
    assert verdict.permit.request is allowed
    assert verdict.permit.source == src("personal", "INBOX")


# --- the gate ----------------------------------------------------------------------------


def test_the_gate_checks_before_it_calls_and_refusing_sends_nothing() -> None:
    cloud = FakeCloud([answer()])
    gate = CloudGate(policy(PERSONAL), cloud)
    for content in (local(), mail("work"), forced("personal"), mail("work", "Label_7")):
        assert isinstance(gate.ask(request(content)), CloudRefused)
    assert cloud.requests == []
    assert cloud.permits == []


def test_the_gate_hands_the_backend_a_permit_for_that_source() -> None:
    cloud = FakeCloud([answer()])
    gate = CloudGate(policy(PERSONAL), cloud)
    sent = request(mail("personal", "INBOX"))
    reply = gate.ask(sent)
    assert reply.reason is SendReason.ALLOWED_ACCOUNT
    assert [p.request for p in cloud.permits] == [sent]
    assert cloud.sources == [src("personal", "INBOX")]
    assert cloud.requests == [sent]


# --- decide() with a cloud backend -------------------------------------------------------


def listed_world(**kwargs: Any) -> World:
    return World(sources=[PERSONAL, WORK_RECEIPTS], **kwargs)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (local(), SendReason.NO_SOURCE),
        (mail("other"), SendReason.NOT_LISTED),
        (mail("work"), SendReason.NOT_LISTED),
        (mail("work", "INBOX"), SendReason.NOT_LISTED),
        (mail("work", "Label_7", "INBOX"), SendReason.LABEL_NOT_LISTED),
        (forced("personal"), SendReason.UNKNOWN_SOURCE),
        (forced(("personal",)), SendReason.UNKNOWN_SOURCE),
    ],
)
def test_a_denied_source_never_reaches_the_cloud_backend_and_is_still_decided_locally(
    content: Content, reason: SendReason
) -> None:
    world = listed_world(cloud=[answer("urgent", 1.0)], local=[answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), content, setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert (result.option, result.backend) == ("later", BackendSlot.LOCAL)
    assert result.cloud_send is reason
    assert result.fallback is None
    assert world.cloud is not None
    assert world.cloud.requests == []
    assert world.cloud.permits == []
    assert [a.backend for a in result.attempts] == [BackendSlot.LOCAL]


def test_a_denied_source_that_local_is_unsure_about_goes_to_the_subagent_not_the_cloud() -> None:
    world = listed_world(
        cloud=[answer("urgent", 1.0)],
        local=[answer("later", 0.1)],
        subagent=[answer("ignore", 0.9)],
    )
    result = decide("q?", list(OPTIONS), mail("other"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.SUBAGENT
    assert world.cloud is not None
    assert world.cloud.requests == []


def test_a_denied_source_that_nobody_is_sure_about_needs_the_captain_without_cloud() -> None:
    world = listed_world(
        cloud=[answer("urgent", 1.0)],
        local=[answer("later", 0.1)],
        subagent=[answer("ignore", 0.1)],
    )
    result = decide("q?", list(OPTIONS), local(), setup=world.setup, scope=SCOPE)
    assert isinstance(result, NeedsCaptain)
    assert world.cloud is not None
    assert world.cloud.requests == []


def test_the_cloud_is_never_reached_when_it_is_switched_off_even_for_a_listed_source() -> None:
    world = listed_world(cloud=[answer("urgent", 1.0)], local=[answer("later", 0.9)], enabled=False)
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert result.cloud_send is SendReason.CLOUD_DISABLED
    assert world.cloud is not None
    assert world.cloud.requests == []


def test_with_no_cloud_backend_at_all_everything_is_local() -> None:
    world = World(local=[answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.cloud_send is SendReason.CLOUD_DISABLED
    assert world.local.requests != []


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (mail("personal"), SendReason.ALLOWED_ACCOUNT),
        (mail("personal", "INBOX"), SendReason.ALLOWED_ACCOUNT),
        (mail("work", "Label_7"), SendReason.ALLOWED_FOLDER),
    ],
)
def test_a_switched_on_source_is_decided_by_the_cloud_backend(
    content: Content, reason: SendReason
) -> None:
    world = listed_world(cloud=[answer("urgent", 0.95)])
    result = decide("q?", list(OPTIONS), content, setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert (result.option, result.backend, result.cloud_send) == (
        "urgent",
        BackendSlot.CLOUD,
        reason,
    )
    assert world.cloud is not None
    assert [r.context for r in world.cloud.requests] == [CONTEXT]
    assert world.local.requests == []


@pytest.mark.parametrize(
    ("failure", "problem"),
    [
        (BackendError("boom"), Problem.BACKEND_ERROR),
        (RateLimit("429"), Problem.RATE_LIMITED),
        (RuntimeError("anything else"), Problem.BACKEND_ERROR),
        (TimeoutError(), Problem.BACKEND_ERROR),
    ],
)
def test_a_cloud_failure_or_rate_limit_falls_back_to_local_and_is_recorded(
    failure: Exception, problem: Problem
) -> None:
    world = listed_world(cloud=[failure], local=[answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert (result.option, result.backend) == ("later", BackendSlot.LOCAL)
    assert result.fallback is problem
    assert result.escalation is None
    assert result.cloud_send is SendReason.ALLOWED_ACCOUNT
    assert [(a.backend, a.problem) for a in result.attempts] == [
        (BackendSlot.CLOUD, problem),
        (BackendSlot.LOCAL, None),
    ]
    assert result.attempts[0].error == type(failure).__name__


def test_a_cloud_failure_then_an_unsure_local_answer_records_both() -> None:
    world = listed_world(
        cloud=[RateLimit("429")], local=[answer("later", 0.2)], subagent=[answer("ignore", 0.9)]
    )
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.SUBAGENT
    assert result.fallback is Problem.RATE_LIMITED
    assert result.escalation is Problem.BELOW_THRESHOLD


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (answer("urgent", 0.3), Problem.BELOW_THRESHOLD),
        (answer("nope", 0.99), Problem.INVALID_OPTION),
        (answer("urgent", 5), Problem.INVALID_CONFIDENCE),
    ],
)
def test_an_unsure_or_invalid_cloud_answer_escalates_to_the_subagent_not_to_local(
    reply: Any, problem: Problem
) -> None:
    world = listed_world(cloud=[reply], subagent=[answer("ignore", 0.9)])
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.SUBAGENT
    assert (result.escalation, result.fallback) == (problem, None)
    assert world.local.requests == []


def test_an_unsure_cloud_and_an_unsure_subagent_needs_the_captain() -> None:
    world = listed_world(cloud=[answer("urgent", 0.3)], subagent=[answer("ignore", 0.3)])
    result = decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert isinstance(result, NeedsCaptain)
    assert world.cloud is not None
    assert len(world.cloud.requests) == 1


def test_the_cloud_is_asked_once_per_decision() -> None:
    world = listed_world(cloud=[RateLimit("429")], local=[answer("later", 0.9)])
    decide("q?", list(OPTIONS), mail("personal"), setup=world.setup, scope=SCOPE)
    assert world.cloud is not None
    assert len(world.cloud.requests) == 1
