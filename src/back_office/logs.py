"""Structured step logs: one JSON object per line.

`LogRecord` is the single definition of the record. The later admin page reads these lines
back with `LogRecord.from_json`.
"""

import json
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, NotRequired, Protocol, TypedDict


class StepType(StrEnum):
    MODEL_CALL = "model_call"
    TOOL_VALIDATION = "tool_validation"
    TOOL_CALL = "tool_call"
    DONE_CHECK = "done_check"
    TERMINAL = "terminal"
    HTTP_REQUEST = "http_request"  # an outbound call to an allow-listed Google host
    DECISION = "decision"  # one `decide()` call; input and output are the shapes below


class StepStatus(StrEnum):
    OK = "ok"
    ERROR = "error"  # the step ran and failed in a way the loop can recover from
    REJECTED = "rejected"  # code refused the step (invalid, not allowed, repeated)
    FAILED = "failed"  # the step ended the task unsuccessfully


class DecisionSourceLog(TypedDict):
    """The mailbox and Gmail label ids a decision is about. Never any mail text.

    `address` is the mailbox's address as Google proved it when the mailbox was opened: it is
    what the cloud switch matched, so it is what says which mailbox `cloud_send` is about.
    `account` is the captain's display label for that sign-in and decides nothing. Records
    written before the switch matched addresses have no `address`, so a reader must not
    require it. `labels` are label ids as the Gmail API returned them, sorted, and may be empty.
    """

    account: str
    address: NotRequired[str]
    labels: list[str]


class DecisionLogInput(TypedDict):
    """`input` of a DECISION record.

    The context text is never logged, whatever the source: only its length is. The question and
    the options are fixed text written by code, so they are safe to keep.
    """

    question: str
    options: list[str]
    context_chars: int
    source: DecisionSourceLog | None  # None when the content has no valid mail source
    threshold: float


class DecisionAttemptLog(TypedDict):
    """One backend tried during a decision, in the order tried.

    `backend` is the slot: "cloud", "local", or "subagent" (the escalation backend). `problem`
    is None for the accepted answer, otherwise why the answer was not used: "below_threshold",
    "invalid_option", "invalid_confidence", "backend_error", or "rate_limited". `option` and
    `confidence` are kept only when the answer was valid, so a rejected answer is never echoed.
    `error` is the exception class name only, never its text, which could quote a request.
    """

    backend: str
    model: str
    problem: str | None
    option: str | None
    confidence: float | None
    error: str | None


class DecisionLogOutput(TypedDict):
    """`output` of a DECISION record, and the source of the admin timeline's backend line.

    `outcome` is "decided", "needs_captain", or "aborted". Aborted means an exception that is
    not an `Exception`, such as `KeyboardInterrupt`, cut the call short: `error` is its class
    name, and `cloud_send` still says whether the cloud backend was allowed to be sent anything.
    `option` and `confidence` are None unless it is decided. `backend` is the slot that gave
    the accepted answer, None otherwise.
    `cloud_send` says why the cloud backend was or was not used: "allowed_account" or
    "allowed_folder" when the source is switched on, otherwise a denial reason such as
    "not_listed", or "label_not_listed" when only some of the mail's labels are switched on.
    `fallback` is why a cloud failure fell back to local ("backend_error" or "rate_limited").
    `escalation` is why the first-pass backend's answer was not accepted and the subagent model
    was asked. Each is None when it did not happen.
    """

    outcome: str
    option: str | None
    confidence: float | None
    backend: str | None
    cloud_send: str
    fallback: str | None
    escalation: str | None
    attempts: list[DecisionAttemptLog]
    error: str | None


@dataclass(frozen=True)
class LogRecord:
    request_id: str
    task_id: str
    timestamp: str  # ISO 8601, UTC
    agent: str
    model: str
    step: int  # model-call index the step belongs to, starting at 1
    step_type: StepType
    input: Any
    output: Any
    duration_ms: float
    status: StepStatus

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str, separators=(",", ":"))

    @classmethod
    def from_json(cls, line: str) -> LogRecord:
        data = json.loads(line)
        data["step_type"] = StepType(data["step_type"])
        data["status"] = StepStatus(data["status"])
        return cls(**data)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class StepLogger(Protocol):
    def write(self, record: LogRecord) -> None: ...


class JsonlLogger:
    """Appends records to a file, one line each. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def write(self, record: LogRecord) -> None:
        line = record.to_json() + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line)


class MemoryLogger:
    """Keeps records in memory. For tests."""

    def __init__(self) -> None:
        self.records: list[LogRecord] = []

    def write(self, record: LogRecord) -> None:
        self.records.append(record)
