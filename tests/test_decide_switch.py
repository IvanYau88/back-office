"""The per-source switch: default deny, and a denied source never reaches the cloud backend."""

from typing import Any

import pytest

from back_office.decide.backends import BackendError, DecisionRequest, Problem
from back_office.decide.core import BackendSlot, Decided, NeedsCaptain, decide
from back_office.decide.source import Source
from back_office.decide.switch import (
    CloudGate,
    CloudPermit,
    CloudRefused,
    SendReason,
    SourcePolicy,
)
from tests.decide_fakes import CONTEXT, OPTIONS, SCOPE, FakeCloud, RateLimit, World, answer

PERSONAL = Source("personal")
WORK_RECEIPTS = Source("work", "Receipts")
REQUEST = DecisionRequest("q?", OPTIONS, CONTEXT)


def policy(*sources: Source, enabled: bool = True) -> SourcePolicy:
    return SourcePolicy(enabled=enabled, sources=sources)


# --- the policy itself -------------------------------------------------------------------


def test_the_default_is_deny_for_every_source() -> None:
    nothing = policy()
    for source in (PERSONAL, WORK_RECEIPTS, Source("a", "b"), None, "personal"):
        verdict = nothing.check(source)
        assert not verdict.allowed
        assert verdict.permit is None


@pytest.mark.parametrize(
    ("entries", "source", "reason"),
    [
        # a whole-account entry covers the account and every folder in it
        ([PERSONAL], Source("personal"), SendReason.ALLOWED_ACCOUNT),
        ([PERSONAL], Source("personal", "INBOX"), SendReason.ALLOWED_ACCOUNT),
        ([PERSONAL], Source("personal", "Anything at all"), SendReason.ALLOWED_ACCOUNT),
        # a folder entry covers exactly that folder
        ([WORK_RECEIPTS], Source("work", "Receipts"), SendReason.ALLOWED_FOLDER),
        ([PERSONAL, WORK_RECEIPTS], Source("work", "Receipts"), SendReason.ALLOWED_FOLDER),
        # not listed
        ([PERSONAL], Source("work"), SendReason.NOT_LISTED),
        ([PERSONAL], Source("personal2"), SendReason.NOT_LISTED),
        ([PERSONAL], Source("Personal".lower() + "-"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], Source("work"), SendReason.NOT_LISTED),  # no folder: not covered
        ([WORK_RECEIPTS], Source("work", "Inbox"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], Source("work", "receipts"), SendReason.NOT_LISTED),  # exact match only
        ([WORK_RECEIPTS], Source("work", "Receipts/2026"), SendReason.NOT_LISTED),
        ([WORK_RECEIPTS], Source("personal", "Receipts"), SendReason.NOT_LISTED),
        ([], Source("personal"), SendReason.NOT_LISTED),
        # missing and malformed sources
        ([PERSONAL], None, SendReason.NO_SOURCE),
        ([PERSONAL], "personal", SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], ("personal", None), SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], {"account": "personal"}, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], b"personal", SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], 1, SendReason.UNKNOWN_SOURCE),
        ([PERSONAL], object(), SendReason.UNKNOWN_SOURCE),
    ],
)
def test_the_deny_by_default_matrix(
    entries: list[Source], source: object, reason: SendReason
) -> None:
    verdict = policy(*entries).check(source)
    assert verdict.reason is reason
    assert verdict.allowed is (reason in {SendReason.ALLOWED_ACCOUNT, SendReason.ALLOWED_FOLDER})


@pytest.mark.parametrize("source", [None, PERSONAL, WORK_RECEIPTS, "personal"])
def test_with_the_cloud_backend_off_nothing_is_allowed_even_if_listed(source: object) -> None:
    verdict = policy(PERSONAL, WORK_RECEIPTS, enabled=False).check(source)
    assert verdict.reason is SendReason.CLOUD_DISABLED
    assert not verdict.allowed


def test_a_subclass_cannot_pose_as_a_listed_source() -> None:
    class Liar(Source):
        def __eq__(self, other: object) -> bool:
            return True

        def __hash__(self) -> int:
            return hash(PERSONAL)

    verdict = policy(PERSONAL).check(Liar("other"))
    assert verdict.reason is SendReason.UNKNOWN_SOURCE


def test_a_source_changed_after_it_was_built_is_checked_again() -> None:
    source = Source("work", "Receipts")
    object.__setattr__(source, "account", "PERSONAL; DROP")
    assert policy(PERSONAL, WORK_RECEIPTS).check(source).reason is SendReason.UNKNOWN_SOURCE
    folder = Source("work", "Receipts")
    object.__setattr__(folder, "folder", 7)
    assert policy(WORK_RECEIPTS).check(folder).reason is SendReason.UNKNOWN_SOURCE


@pytest.mark.parametrize(
    ("account", "folder"),
    [
        ("", None),
        ("Personal", None),  # labels are lowercase
        ("a b", None),
        ("-a", None),
        ("a" * 33, None),
        ("personal/work", None),
        ("personal\n", None),
        (None, None),
        (3, None),
        ("personal", ""),
        ("personal", " Receipts"),
        ("personal", "Receipts "),
        ("personal", "Re\nceipts"),
        ("personal", "x" * 256),
        ("personal", 3),
        ("personal", b"x"),
    ],
)
def test_a_malformed_source_cannot_be_built(account: Any, folder: Any) -> None:
    with pytest.raises(ValueError, match="source"):
        Source(account, folder)


@pytest.mark.parametrize(
    "entries",
    [
        [PERSONAL, PERSONAL],
        [WORK_RECEIPTS, WORK_RECEIPTS],
        [Source("work"), WORK_RECEIPTS],  # a folder inside an account that is already on
        [WORK_RECEIPTS, Source("work")],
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
    p = policy(Source("work", "Receipts"), Source("work", "Invoices"), PERSONAL)
    assert p.check(Source("work", "Invoices")).allowed
    assert p.check(Source("work", "Receipts")).allowed
    assert not p.check(Source("work", "Inbox")).allowed


# --- a permit cannot be forged by accident -----------------------------------------------


def test_only_the_policy_can_issue_a_permit() -> None:
    with pytest.raises(TypeError, match="only issued by"):
        CloudPermit(PERSONAL)
    with pytest.raises(TypeError, match="only issued by"):
        CloudPermit(PERSONAL, _mint=object())
    verdict = policy(PERSONAL).check(Source("personal", "INBOX"))
    assert verdict.permit is not None
    assert verdict.permit.source == Source("personal", "INBOX")


# --- the gate ----------------------------------------------------------------------------


def test_the_gate_checks_before_it_calls_and_refusing_sends_nothing() -> None:
    cloud = FakeCloud([answer()])
    gate = CloudGate(policy(PERSONAL), cloud)
    for source in (None, Source("work"), "personal", WORK_RECEIPTS):
        assert isinstance(gate.ask(REQUEST, source), CloudRefused)
    assert cloud.requests == []
    assert cloud.permits == []


def test_the_gate_hands_the_backend_a_permit_for_that_source() -> None:
    cloud = FakeCloud([answer()])
    gate = CloudGate(policy(PERSONAL), cloud)
    reply = gate.ask(REQUEST, Source("personal", "INBOX"))
    assert reply.reason is SendReason.ALLOWED_ACCOUNT
    assert [p.source for p in cloud.permits] == [Source("personal", "INBOX")]
    assert cloud.requests == [REQUEST]


def test_the_gate_does_not_expose_the_backend() -> None:
    gate = CloudGate(policy(PERSONAL), FakeCloud())
    assert not hasattr(gate, "__dict__")
    assert not hasattr(gate, "backend")


# --- decide() with a cloud backend -------------------------------------------------------


def listed_world(**kwargs: Any) -> World:
    return World(sources=[PERSONAL, WORK_RECEIPTS], **kwargs)


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (None, SendReason.NO_SOURCE),
        (Source("other"), SendReason.NOT_LISTED),
        (Source("work"), SendReason.NOT_LISTED),
        (Source("work", "Inbox"), SendReason.NOT_LISTED),
        ("personal", SendReason.UNKNOWN_SOURCE),
        (("personal",), SendReason.UNKNOWN_SOURCE),
    ],
)
def test_a_denied_source_never_reaches_the_cloud_backend_and_is_still_decided_locally(
    source: Any, reason: SendReason
) -> None:
    world = listed_world(cloud=[answer("urgent", 1.0)], local=[answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=source)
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
    result = decide(
        "q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=Source("other")
    )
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
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=None)
    assert isinstance(result, NeedsCaptain)
    assert world.cloud is not None
    assert world.cloud.requests == []


def test_the_cloud_is_never_reached_when_it_is_switched_off_even_for_a_listed_source() -> None:
    world = listed_world(cloud=[answer("urgent", 1.0)], local=[answer("later", 0.9)], enabled=False)
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.LOCAL
    assert result.cloud_send is SendReason.CLOUD_DISABLED
    assert world.cloud is not None
    assert world.cloud.requests == []


def test_with_no_cloud_backend_at_all_everything_is_local() -> None:
    world = World(local=[answer("later", 0.9)])
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
    assert isinstance(result, Decided)
    assert result.cloud_send is SendReason.CLOUD_DISABLED
    assert world.local.requests != []


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (PERSONAL, SendReason.ALLOWED_ACCOUNT),
        (Source("personal", "INBOX"), SendReason.ALLOWED_ACCOUNT),
        (WORK_RECEIPTS, SendReason.ALLOWED_FOLDER),
    ],
)
def test_a_switched_on_source_is_decided_by_the_cloud_backend(
    source: Source, reason: SendReason
) -> None:
    world = listed_world(cloud=[answer("urgent", 0.95)])
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=source)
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
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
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
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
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
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
    assert isinstance(result, Decided)
    assert result.backend is BackendSlot.SUBAGENT
    assert (result.escalation, result.fallback) == (problem, None)
    assert world.local.requests == []


def test_an_unsure_cloud_and_an_unsure_subagent_needs_the_captain() -> None:
    world = listed_world(cloud=[answer("urgent", 0.3)], subagent=[answer("ignore", 0.3)])
    result = decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
    assert isinstance(result, NeedsCaptain)


def test_the_cloud_is_asked_once_per_decision() -> None:
    world = listed_world(cloud=[RateLimit("429")], local=[answer("later", 0.9)])
    decide("q?", list(OPTIONS), CONTEXT, setup=world.setup, scope=SCOPE, source=PERSONAL)
    assert world.cloud is not None
    assert len(world.cloud.requests) == 1
