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
from typing import Any, Protocol


class StepType(StrEnum):
    MODEL_CALL = "model_call"
    TOOL_VALIDATION = "tool_validation"
    TOOL_CALL = "tool_call"
    DONE_CHECK = "done_check"
    TERMINAL = "terminal"
    HTTP_REQUEST = "http_request"  # an outbound call to an allow-listed Google host


class StepStatus(StrEnum):
    OK = "ok"
    ERROR = "error"  # the step ran and failed in a way the loop can recover from
    REJECTED = "rejected"  # code refused the step (invalid, not allowed, repeated)
    FAILED = "failed"  # the step ended the task unsuccessfully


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
