"""What a decision backend looks like, and the errors it may raise.

No real backend lives here. The local model through Ollama and the cloud backend are later work,
and unit tests use fakes. A backend returns whatever it got as a `RawAnswer`, unchecked: code in
`core.py` decides whether the answer is valid.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class BackendError(Exception):
    """A backend could not answer. Nothing reads the message, because it could quote a request.

    Only the exception class name is ever logged.
    """


class BackendRateLimited(BackendError):
    """A backend refused because it is rate limited."""


class Problem(StrEnum):
    """Why an answer from one backend was not used."""

    BELOW_THRESHOLD = "below_threshold"
    INVALID_OPTION = "invalid_option"  # not exactly one of the allowed options
    INVALID_CONFIDENCE = "invalid_confidence"  # not a number from 0 to 1
    BACKEND_ERROR = "backend_error"  # the backend raised
    RATE_LIMITED = "rate_limited"  # the backend raised BackendRateLimited


def problem_for(error: Exception) -> Problem:
    return Problem.RATE_LIMITED if isinstance(error, BackendRateLimited) else Problem.BACKEND_ERROR


@dataclass(frozen=True)
class DecisionRequest:
    """One judgment call. `options` is already checked: distinct, non-blank strings."""

    question: str
    options: tuple[str, ...]
    context: str = field(repr=False)  # may be mail text; never printed or logged


@dataclass(frozen=True)
class RawAnswer:
    """An answer exactly as the backend produced it. Any type can arrive here, so it is `object`.

    It is never returned to a caller. `core.validate_answer` turns it into a checked answer or
    a reason it was refused.
    """

    option: object
    confidence: object


class DecisionBackend(Protocol):
    """A backend on this machine: the small local model, or the subagent model for escalation.

    `model` names the model for the step log. A backend raises `BackendError` when it cannot
    answer, and `BackendRateLimited` when it is rate limited.
    """

    @property
    def model(self) -> str: ...

    def answer(self, request: DecisionRequest) -> RawAnswer: ...
