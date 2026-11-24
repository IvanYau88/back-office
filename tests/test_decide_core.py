"""decide(): option and answer validation, threshold, and every branch of the state machine."""

import math
from decimal import Decimal
from typing import Any

import pytest

from back_office.config import ConfigError
from back_office.decide.backends import BackendError, DecisionRequest, Problem, RawAnswer
from back_office.decide.core import (
    BackendSlot,
    Decided,
    DecisionInputError,
    NeedsCaptain,
    check_options,
    decide,
    validate_answer,
)
from back_office.decide.source import Content
from back_office.decide.switch import SendReason
from tests.decide_fakes import (
    CONTEXT,
    OPTIONS,
    SCOPE,
    THRESHOLD,
    RateLimit,
    World,
    answer,
    local,
)


def run(world: World, **kwargs: Any) -> Decided | NeedsCaptain:
    return decide("How urgent?", list(OPTIONS), local(), setup=world.setup, scope=SCOPE, **kwargs)


# --- options -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "options",
    [
        [],
        (),
        "urgent",  # a string is a sequence of strings, and still not a set of options
        b"ab",
        None,
        {"urgent", "later"},  # unordered, so refused: options keep the caller's order
        ["urgent", "urgent"],
        ["urgent", ""],
        ["urgent", "   "],
        ["urgent", 1],
        ["urgent", None],
        ["urgent", b"later"],
        [["urgent"]],
    ],
)
def test_bad_options_are_refused_before_any_backend_is_called(options: Any) -> None:
    world = World()
    with pytest.raises(DecisionInputError):
        decide("q?", options, local(), setup=world.setup, scope=SCOPE)
    assert world.local.requests == []
    assert world.logger.records == []


def test_options_that_differ_only_by_case_are_distinct_and_matched_exactly() -> None:
    assert check_options(["Yes", "yes"]) == ("Yes", "yes")
    assert validate_answer(answer("YES"), ("Yes", "yes")) is Problem.INVALID_OPTION


@pytest.mark.parametrize("question", ["", "  ", None, 3])
def test_a_bad_question_is_refused(question: Any) -> None:
    world = World()
    with pytest.raises(DecisionInputError):
        decide(question, ["a"], local(), setup=world.setup, scope=SCOPE)


@pytest.mark.parametrize("content", [None, CONTEXT, 3])
def test_the_content_must_be_a_carrier(content: Any) -> None:
    world = World()
    with pytest.raises(DecisionInputError, match="Content"):
        decide("q?", ["a"], content, setup=world.setup, scope=SCOPE)


@pytest.mark.parametrize("text", [None, 3, b"x"])
def test_the_content_text_must_be_a_string(text: Any) -> None:
    with pytest.raises(TypeError, match="string"):
        Content(text)


# --- answers -----------------------------------------------------------------------------


class StrSubclass(str):
    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


@pytest.mark.parametrize(
    "option",
    [
        "other",
        "URGENT",
        " urgent",
        "urgent ",
        "",
        None,
        1,
        True,
        ["urgent"],
        b"urgent",
        StrSubclass("x"),
    ],
)
def test_an_option_outside_the_set_is_invalid(option: object) -> None:
    assert validate_answer(answer(option, 0.99), OPTIONS) is Problem.INVALID_OPTION


@pytest.mark.parametrize(
    "confidence",
    [
        -0.01,
        1.01,
        -1,
        2,
        math.nan,
        math.inf,
        -math.inf,
        "0.9",
        None,
        True,
        False,
        Decimal("0.9"),
        [0.9],
        10**400,
    ],
)
def test_a_confidence_outside_0_to_1_or_not_a_number_is_invalid(confidence: object) -> None:
    assert validate_answer(answer("urgent", confidence), OPTIONS) is Problem.INVALID_CONFIDENCE


@pytest.mark.parametrize(
    ("confidence", "expected"), [(0, 0.0), (1, 1.0), (0.0, 0.0), (1.0, 1.0), (0.5, 0.5)]
)
def test_a_number_from_0_to_1_is_valid(confidence: object, expected: float) -> None:
    assert validate_answer(answer("later", confidence), OPTIONS) == ("later", expected)


def test_an_invalid_answer_is_never_returned_as_a_decision() -> None:
    world = World(
        local=[answer("not-an-option", 1.0)],
        subagent=[answer("urgent", math.nan)],
    )
    result = run(world)
    assert isinstance(result, NeedsCaptain)
    assert not hasattr(result, "option")
    assert [a.problem for a in result.attempts] == [
        Problem.INVALID_OPTION,
        Problem.INVALID_CONFIDENCE,
    ]


# --- the state machine -------------------------------------------------------------------


def test_a_confident_local_answer_is_accepted_without_escalation() -> None:
    world = World(local=[answer("later", 0.95)])
    result = run(world)
    assert result == Decided(
        cloud_send=SendReason.CLOUD_DISABLED,
        fallback=None,
        escalation=None,
        attempts=result.attempts,
        option="later",
        confidence=0.95,
        backend=BackendSlot.LOCAL,
    )
    assert len(world.local.requests) == 1
    assert world.subagent.requests == []


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (answer("urgent", 0.5), Problem.BELOW_THRESHOLD),
        (answer("nope", 0.99), Problem.INVALID_OPTION),
        (answer("urgent", 7), Problem.INVALID_CONFIDENCE),
        (BackendError("down"), Problem.BACKEND_ERROR),
        (ValueError("anything"), Problem.BACKEND_ERROR),
    ],
)
def test_an_unusable_local_answer_escalates_to_the_subagent_model(
    reply: RawAnswer | Exception, problem: Problem
) -> None:
    world = World(local=[reply], subagent=[answer("ignore", 0.9)])
    result = run(world)
    assert isinstance(result, Decided)
    assert (result.option, result.backend, result.escalation) == (
        "ignore",
        BackendSlot.SUBAGENT,
        problem,
    )
    assert [a.backend for a in result.attempts] == [BackendSlot.LOCAL, BackendSlot.SUBAGENT]
    assert result.fallback is None


def test_a_rate_limited_local_backend_escalates_with_that_reason() -> None:
    world = World(local=[RateLimit("slow down")], subagent=[answer("urgent", 0.9)])
    result = run(world)
    assert isinstance(result, Decided)
    assert result.escalation is Problem.RATE_LIMITED


@pytest.mark.parametrize(
    "second",
    [
        answer("urgent", 0.1),
        answer("nope", 0.9),
        answer("urgent", "high"),
        BackendError("down"),
    ],
)
def test_still_unsure_after_escalation_needs_the_captain(second: RawAnswer | Exception) -> None:
    world = World(local=[answer("urgent", 0.4)], subagent=[second])
    result = run(world)
    assert isinstance(result, NeedsCaptain)
    assert result.escalation is Problem.BELOW_THRESHOLD
    assert [a.backend for a in result.attempts] == [BackendSlot.LOCAL, BackendSlot.SUBAGENT]
    assert len(world.local.requests) == len(world.subagent.requests) == 1


def test_a_below_threshold_answer_is_never_acted_on_even_when_both_agree() -> None:
    world = World(local=[answer("urgent", 0.79)], subagent=[answer("urgent", 0.79)])
    result = run(world)
    assert isinstance(result, NeedsCaptain)
    assert not hasattr(result, "option")
    assert not hasattr(result, "confidence")
    # What each backend said is kept for the board, but only as attempts.
    assert [(a.option, a.confidence) for a in result.attempts] == [("urgent", 0.79)] * 2


# --- the threshold boundary --------------------------------------------------------------


@pytest.mark.parametrize(
    ("confidence", "accepted"),
    [
        (THRESHOLD, True),  # at the threshold is enough
        (math.nextafter(THRESHOLD, 1), True),
        (1.0, True),
        (math.nextafter(THRESHOLD, 0), False),
        (0.0, False),
    ],
)
def test_the_threshold_boundary_is_inclusive(confidence: float, accepted: bool) -> None:
    world = World(local=[answer("urgent", confidence)], subagent=[answer("urgent", 0.0)])
    result = run(world)
    assert isinstance(result, Decided) is accepted
    assert (world.subagent.requests == []) is accepted


@pytest.mark.parametrize("threshold", [1.0, 0.01])
def test_threshold_extremes(threshold: float) -> None:
    world = World(local=[answer("urgent", 1.0)], threshold=threshold)
    assert isinstance(run(world), Decided)
    world = World(local=[answer("urgent", 0.99)], subagent=[answer("urgent", 0.99)], threshold=1.0)
    assert isinstance(run(world), NeedsCaptain)


@pytest.mark.parametrize("threshold", [0, 0.0, -0.1, 1.5, math.nan, math.inf, True, "0.8", None])
def test_a_bad_threshold_cannot_build_a_setup(threshold: Any) -> None:
    with pytest.raises(ConfigError):
        World(threshold=threshold)


# --- the call carries the context to a backend, and only to a backend --------------------


def test_the_backend_receives_the_request_unchanged() -> None:
    world = World(local=[answer("urgent", 0.9)])
    run(world)
    seen = world.local.requests[0]  # read back from what the local model was sent
    assert (seen.question, seen.options, seen.text) == ("How urgent?", OPTIONS, CONTEXT)
    request = DecisionRequest("How urgent?", OPTIONS, local())
    assert "CANARY" not in repr(request)
