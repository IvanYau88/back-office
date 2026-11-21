"""`decide(question, options, context)`: one judgment call with a fixed set of answers.

Use it for judgment only, such as an email category or which subagent takes a request. Anything
code can decide stays in code. It returns `Decided` with one of the options and a confidence, or
`NeedsCaptain`, which carries no answer so nothing can act on one that was not trusted.

The path is a plain state machine. Code, not a model, picks every transition:

```
CLOUD    only when the source is switched on (switch.py); else straight to LOCAL
CLOUD --failed or rate limited--> LOCAL        (the fallback)
CLOUD --answer below threshold or invalid--> ESCALATE
LOCAL --answer below threshold, invalid, or failed--> ESCALATE
ESCALATE (the subagent model) --below threshold, invalid, or failed--> NEEDS_CAPTAIN
any state --accepted answer--> DECIDED
```

An answer is accepted only if it is exactly one of the options and its confidence is a number
from 0 to 1 that is at or above the threshold. Each call writes one DECISION step-log record.
The context text is never logged, whichever backend answered.
"""

import math
import time
from dataclasses import dataclass
from enum import StrEnum, auto

from back_office.config import DecisionConfig, check_threshold
from back_office.decide.backends import (
    DecisionBackend,
    DecisionRequest,
    Problem,
    RawAnswer,
    problem_for,
)
from back_office.decide.source import Source, check_fields
from back_office.decide.switch import (
    CloudAnswered,
    CloudBackend,
    CloudFailed,
    CloudGate,
    CloudRefused,
    SendReason,
    SourcePolicy,
)
from back_office.logs import (
    DecisionAttemptLog,
    DecisionLogInput,
    DecisionLogOutput,
    DecisionSourceLog,
    LogRecord,
    StepLogger,
    StepStatus,
    StepType,
    now_iso,
)


class DecisionInputError(ValueError):
    """The call itself is wrong (bad question or options). This is a bug in the caller."""


class BackendSlot(StrEnum):
    CLOUD = "cloud"
    LOCAL = "local"  # the small local model, the default
    SUBAGENT = "subagent"  # the subagent model, asked when the first answer is not accepted


@dataclass(frozen=True)
class Attempt:
    """One backend that was tried. `option` and `confidence` are kept only for a valid answer."""

    backend: BackendSlot
    model: str
    problem: Problem | None  # None for the accepted answer
    option: str | None = None
    confidence: float | None = None
    error: str | None = None  # exception class name only


@dataclass(frozen=True)
class _Result:
    """What happened on the way, whatever the outcome."""

    cloud_send: SendReason  # why the cloud backend was or was not used
    fallback: Problem | None  # why a cloud failure fell back to local
    escalation: Problem | None  # why the first-pass answer was not accepted
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True)
class Decided(_Result):
    """An accepted answer: one of the options, at or above the threshold."""

    option: str
    confidence: float
    backend: BackendSlot  # which backend gave it


@dataclass(frozen=True)
class NeedsCaptain(_Result):
    """No backend gave a usable, confident answer. It goes on the board for the captain.

    There is deliberately no option here. Attempts keep what each backend said, for the board.
    """


type Decision = Decided | NeedsCaptain


@dataclass(frozen=True)
class DecisionSetup:
    """The backends and limits `decide` runs with. Fixed before any decision is made.

    `cloud` is None when there is no cloud backend. `decide` never sees the cloud backend itself,
    only its gate, so it cannot reach the backend without the per-source check.
    """

    threshold: float
    local: DecisionBackend
    escalation: DecisionBackend
    logger: StepLogger
    cloud: CloudGate | None = None

    def __post_init__(self) -> None:
        check_threshold(self.threshold)

    @classmethod
    def from_config(
        cls,
        config: DecisionConfig,
        *,
        local: DecisionBackend,
        escalation: DecisionBackend,
        logger: StepLogger,
        cloud_backend: CloudBackend | None = None,
    ) -> DecisionSetup:
        """The backend selection and switch from `[decision]`. Cloud is off unless enabled."""
        gate = None
        if config.cloud.enabled and cloud_backend is not None:
            policy = SourcePolicy(enabled=True, sources=config.cloud.sources)
            gate = CloudGate(policy, cloud_backend)
        return cls(
            threshold=config.threshold,
            local=local,
            escalation=escalation,
            logger=logger,
            cloud=gate,
        )


@dataclass(frozen=True)
class LogScope:
    """Where the step-log record belongs on the admin page timeline."""

    request_id: str
    task_id: str
    agent: str  # "lead", or the subagent that is deciding
    step: int = 1


def decide(
    question: str,
    options: list[str] | tuple[str, ...],
    context: str,
    *,
    setup: DecisionSetup,
    scope: LogScope,
    source: Source | None = None,
) -> Decision:
    """Make one judgment call.

    `question` and `options` are fixed text written by code and are logged. `context` is the
    content to judge: it may be mail text, it goes only to a backend, and it is never logged.
    `source` says where the content came from. Without one, or when the source is not switched
    on for the cloud backend, the decision is made by the local backend.
    """
    request = DecisionRequest(
        _check_question(question), check_options(options), _check_text(context)
    )
    started = time.perf_counter()
    result = _Machine(setup, request, source).run()
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    _write_log(setup, scope, request, source=source, result=result, elapsed_ms=elapsed_ms)
    return result


def check_options(options: object) -> tuple[str, ...]:
    """Options must be a non-empty list or tuple of distinct, non-blank strings."""
    if not isinstance(options, list | tuple) or not options:
        raise DecisionInputError("options must be a non-empty list of strings")
    for option in options:
        if type(option) is not str or not option.strip():
            raise DecisionInputError("every option must be a non-blank string")
    if len(set(options)) != len(options):
        raise DecisionInputError("options must be distinct")
    return tuple(options)


def _check_question(question: object) -> str:
    if type(question) is not str or not question.strip():
        raise DecisionInputError("the question must be a non-blank string")
    return question


def _check_text(context: object) -> str:
    if type(context) is not str:
        raise DecisionInputError("the context must be a string")
    return context


def validate_answer(raw: RawAnswer, options: tuple[str, ...]) -> tuple[str, float] | Problem:
    """A backend answer is valid only if it is exactly one of `options`, and its confidence is
    an int or float (not a bool, string, or anything else) from 0 to 1. NaN fails the range."""
    option = raw.option
    if type(option) is not str or option not in options:
        return Problem.INVALID_OPTION
    confidence = raw.confidence
    if type(confidence) not in (int, float):
        return Problem.INVALID_CONFIDENCE
    try:
        value = float(confidence)  # type: ignore[arg-type]
    except OverflowError:
        return Problem.INVALID_CONFIDENCE
    if not 0.0 <= value <= 1.0 or math.isnan(value):
        return Problem.INVALID_CONFIDENCE
    return option, value


class _State(StrEnum):
    CLOUD = auto()
    LOCAL = auto()
    ESCALATE = auto()
    DECIDED = auto()
    NEEDS_CAPTAIN = auto()


class _Machine:
    def __init__(self, setup: DecisionSetup, request: DecisionRequest, source: object) -> None:
        self._setup = setup
        self._request = request
        self._source = source
        self._cloud_send = SendReason.CLOUD_DISABLED
        self._fallback: Problem | None = None
        self._escalation: Problem | None = None
        self._attempts: list[Attempt] = []
        self._accepted: tuple[str, float, BackendSlot] | None = None

    def run(self) -> Decision:
        state = _State.CLOUD if self._setup.cloud is not None else _State.LOCAL
        while state not in {_State.DECIDED, _State.NEEDS_CAPTAIN}:
            match state:
                case _State.CLOUD:
                    state = self._cloud()
                case _State.LOCAL:
                    state = self._local_or_subagent(BackendSlot.LOCAL, self._setup.local)
                case _State.ESCALATE:
                    state = self._local_or_subagent(BackendSlot.SUBAGENT, self._setup.escalation)
        if self._accepted is None:
            return NeedsCaptain(
                cloud_send=self._cloud_send,
                fallback=self._fallback,
                escalation=self._escalation,
                attempts=tuple(self._attempts),
            )
        option, confidence, backend = self._accepted
        return Decided(
            cloud_send=self._cloud_send,
            fallback=self._fallback,
            escalation=self._escalation,
            attempts=tuple(self._attempts),
            option=option,
            confidence=confidence,
            backend=backend,
        )

    def _cloud(self) -> _State:
        gate = self._setup.cloud
        if gate is None:
            return _State.LOCAL
        reply = gate.ask(self._request, self._source)
        self._cloud_send = reply.reason
        match reply:
            case CloudRefused():
                return _State.LOCAL  # nothing was sent, and the decision is still made
            case CloudFailed():
                self._attempts.append(
                    Attempt(BackendSlot.CLOUD, gate.model, reply.problem, error=reply.error)
                )
                self._fallback = reply.problem
                return _State.LOCAL
            case CloudAnswered():
                return self._judge(BackendSlot.CLOUD, gate.model, reply.answer, _State.ESCALATE)

    def _local_or_subagent(self, slot: BackendSlot, backend: DecisionBackend) -> _State:
        after_problem = _State.ESCALATE if slot is BackendSlot.LOCAL else _State.NEEDS_CAPTAIN
        try:
            raw = backend.answer(self._request)
        except Exception as exc:
            problem = problem_for(exc)
            self._attempts.append(Attempt(slot, backend.model, problem, error=type(exc).__name__))
            return self._after_problem(after_problem, problem)
        return self._judge(slot, backend.model, raw, after_problem)

    def _judge(self, slot: BackendSlot, model: str, raw: RawAnswer, after: _State) -> _State:
        checked = validate_answer(raw, self._request.options)
        if isinstance(checked, Problem):
            self._attempts.append(Attempt(slot, model, checked))
            return self._after_problem(after, checked)
        option, confidence = checked
        if confidence < self._setup.threshold:
            problem = Problem.BELOW_THRESHOLD
            self._attempts.append(Attempt(slot, model, problem, option, confidence))
            return self._after_problem(after, problem)
        self._attempts.append(Attempt(slot, model, None, option, confidence))
        self._accepted = (option, confidence, slot)
        return _State.DECIDED

    def _after_problem(self, state: _State, problem: Problem) -> _State:
        if state is _State.ESCALATE:
            self._escalation = problem
        return state


def _write_log(
    setup: DecisionSetup,
    scope: LogScope,
    request: DecisionRequest,
    *,
    source: object,
    result: Decision,
    elapsed_ms: float,
) -> None:
    decided = isinstance(result, Decided)
    attempts: list[DecisionAttemptLog] = [
        {
            "backend": a.backend.value,
            "model": a.model,
            "problem": a.problem.value if a.problem else None,
            "option": a.option,
            "confidence": a.confidence,
            "error": a.error,
        }
        for a in result.attempts
    ]
    log_input: DecisionLogInput = {
        "question": request.question,
        "options": list(request.options),
        "context_chars": len(request.context),
        "source": _source_log(source),
        "threshold": setup.threshold,
    }
    log_output: DecisionLogOutput = {
        "outcome": "decided" if decided else "needs_captain",
        "option": result.option if isinstance(result, Decided) else None,
        "confidence": result.confidence if isinstance(result, Decided) else None,
        "backend": result.backend.value if isinstance(result, Decided) else None,
        "cloud_send": result.cloud_send.value,
        "fallback": result.fallback.value if result.fallback else None,
        "escalation": result.escalation.value if result.escalation else None,
        "attempts": attempts,
    }
    setup.logger.write(
        LogRecord(
            request_id=scope.request_id,
            task_id=scope.task_id,
            timestamp=now_iso(),
            agent=scope.agent,
            model=result.attempts[-1].model if result.attempts else "none",
            step=scope.step,
            step_type=StepType.DECISION,
            input=log_input,
            output=log_output,
            duration_ms=elapsed_ms,
            status=StepStatus.OK if decided else StepStatus.REJECTED,
        )
    )


def _source_log(source: object) -> DecisionSourceLog | None:
    if type(source) is not Source:
        return None
    try:
        account, folder = check_fields(source.account, source.folder)
    except ValueError:
        return None
    return {"account": account, "folder": folder}
