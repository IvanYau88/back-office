"""What a decision backend looks like, and the errors it may raise.

No real backend lives here. The local model through Ollama and the cloud backend are later work,
and unit tests use fakes. A backend returns whatever it got as a `RawAnswer`, unchecked: code in
`core.py` decides whether the answer is valid.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from back_office.decide.source import Content, MailSource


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


@dataclass(frozen=True, eq=False)
class DecisionRequest:
    """One judgment call. `options` is already checked: distinct, non-blank strings.

    `content` carries the text to judge and the source it came from, bound together, so the
    switch checks the source of exactly the text that would be sent. Requests compare by
    identity: a cloud permit names one request object, never an equal-looking copy.
    """

    question: str
    options: tuple[str, ...]
    content: Content

    @property
    def context(self) -> str:
        """The text to judge. It may be mail text: never printed or logged."""
        return self.content.text

    @property
    def source(self) -> MailSource | None:
        """Where the text came from, or None if it is not mail the Gmail builder fetched."""
        return self.content.source


class RawAnswer:
    """An answer exactly as the backend produced it. Any type can arrive here, so it is `object`.

    It is never returned to a caller. `core.validate_answer` turns it into a checked answer or
    a reason it was refused. Both values are raw model output, which can echo the mail it was
    given, so the repr shows neither, and it is deliberately not a dataclass: `asdict`, which
    `LogRecord.to_json` uses, would otherwise copy the values into a log line. It cannot be
    changed after it is made.
    """

    __slots__ = ("confidence", "option")

    option: object
    confidence: object

    def __init__(self, option: object, confidence: object) -> None:
        object.__setattr__(self, "option", option)
        object.__setattr__(self, "confidence", confidence)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("a RawAnswer cannot be changed")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("a RawAnswer cannot be changed")

    def __repr__(self) -> str:
        return "RawAnswer()"

    def __copy__(self) -> RawAnswer:
        return self  # immutable, so a copy is the same answer

    def __deepcopy__(self, memo: dict[int, object]) -> RawAnswer:
        return self


class DecisionBackend(Protocol):
    """A backend on this machine: the small local model, or the subagent model for escalation.

    `model` names the model for the step log. A backend raises `BackendError` when it cannot
    answer, and `BackendRateLimited` when it is rate limited. It must never implement
    `ask_cloud`: `DecisionSetup` refuses a backend that does, so a cloud backend cannot be
    put in a local slot.
    """

    @property
    def model(self) -> str: ...

    def answer(self, request: DecisionRequest) -> RawAnswer: ...


def read_model(backend: object) -> str:
    """Read a backend's `model` once, and check it is a non-blank string.

    Callers do this before the backend is ever asked anything and keep the string, so a
    `model` that fails or changes later can neither break a step log nor hide a send.
    """
    model = getattr(backend, "model", None)
    if type(model) is not str or not model.strip():
        raise TypeError("a backend must have a non-blank string `model`")
    return model
