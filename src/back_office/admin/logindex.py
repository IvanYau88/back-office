"""An incremental, read-only index over the step log (`logs/steps.jsonl`).

The log is append-only and its lines can be large (every model call logs its messages), so the
page indexes each line once and keeps only small summaries in memory. Full payloads are read back
from the file by offset when a task's timeline is opened. A line that cannot be read becomes an
"unreadable" entry instead of an error. The record shape comes from `LogRecord` in `logs.py`.
"""

import json
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from back_office.logs import LogRecord, StepStatus, StepType

GIST_CHARS = 160
RAW_PREVIEW_CHARS = 240


@dataclass(frozen=True, slots=True)
class Entry:
    """One line of the log: either a readable record's summary or an unreadable line."""

    line_no: int
    offset: int
    length: int
    task_id: str | None  # None when even the task could not be recovered
    problem: str | None  # why the line is unreadable; None for a readable record
    timestamp: str = ""
    agent: str = ""
    request_id: str = ""
    step: int = 0
    step_type: StepType | None = None
    status: StepStatus | None = None
    duration_ms: float = 0.0
    gist: str = ""

    @property
    def readable(self) -> bool:
        return self.problem is None


def compact(value: Any, limit: int) -> str:
    """JSON-ish text of `value` cut to `limit` characters, for one-line summaries."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def check_record(record: LogRecord) -> str | None:
    """`LogRecord.from_json` does not check field types, and a damaged line may have wrong ones."""
    strings = (record.request_id, record.task_id, record.timestamp, record.agent, record.model)
    if not all(isinstance(value, str) for value in strings):
        return "a text field has the wrong type"
    if isinstance(record.step, bool) or not isinstance(record.step, int):
        return "step is not an integer"
    if isinstance(record.duration_ms, bool) or not isinstance(record.duration_ms, int | float):
        return "duration_ms is not a number"
    try:
        finite = math.isfinite(record.duration_ms)
    except OverflowError:
        finite = False
    if not finite:
        return "duration_ms is not a finite number"
    return None


def parse_line(line: str) -> tuple[LogRecord | None, str | None, str | None]:
    """Returns (record, problem, task_id). The task id is recovered even from a bad record."""
    try:
        record = LogRecord.from_json(line)
    except (ValueError, KeyError, TypeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"[:200], _recover_task_id(line)
    problem = check_record(record)
    if problem is not None:
        return None, problem, record.task_id if isinstance(record.task_id, str) else None
    return record, None, record.task_id


def _recover_task_id(line: str) -> str | None:
    try:
        data = json.loads(line)
    except ValueError:
        return None
    task_id = data.get("task_id") if isinstance(data, dict) else None
    return task_id if isinstance(task_id, str) else None


def gist(record: LogRecord) -> str:
    """A one-line description of a step, for the timeline and the Logs view."""
    payload = record.input
    if record.step_type in {StepType.TOOL_CALL, StepType.TOOL_VALIDATION}:
        if isinstance(payload, dict) and isinstance(payload.get("name"), str):
            call = f"{payload['name']}({compact(payload.get('arguments'), 100)})"
        else:
            call = "tool call"
        return compact(f"{call} - {_outcome(record.output)}", GIST_CHARS)
    if record.step_type is StepType.DECISION and isinstance(record.output, dict):
        return compact(_decision_gist(record.output), GIST_CHARS)
    if record.step_type is StepType.MODEL_CALL and isinstance(record.output, dict):
        calls = record.output.get("tool_calls")
        if isinstance(calls, list) and calls:
            return compact("requested " + ", ".join(_call_name(c) for c in calls), GIST_CHARS)
        if record.output.get("content"):
            return compact(record.output["content"], GIST_CHARS)
    return compact(_outcome(record.output), GIST_CHARS) if record.output is not None else ""


def _call_name(call: Any) -> str:
    name = call.get("name") if isinstance(call, dict) else None
    return name if isinstance(name, str) else "a tool"


def _outcome(output: Any) -> str:
    if isinstance(output, dict):
        for key in ("error", "problem", "reason", "code", "source", "state"):
            if output.get(key) is not None:
                return compact(output[key], GIST_CHARS)
    return compact(output, GIST_CHARS)


def _decision_gist(output: dict[str, Any]) -> str:
    """What a decision came to, from its short fixed fields only: never context or mail text."""
    outcome = output.get("outcome")
    if outcome == "decided":
        parts = ["decided", output.get("option"), output.get("confidence"), output.get("backend")]
        return " ".join(str(p) for p in parts if isinstance(p, str | int | float))
    if outcome == "needs_captain":
        return "needs the captain"
    if outcome == "aborted":
        return f"aborted: {output['error']}" if isinstance(output.get("error"), str) else "aborted"
    return _outcome(output)


class LogIndex:
    """Reads new complete lines on each `refresh`. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._entries: list[Entry] = []
        self._by_task: dict[str, list[int]] = {}
        self._by_request: dict[str, list[int]] = {}
        self._unreadable = 0
        self._offset = 0
        self._line_no = 0
        self._identity: tuple[int, int] | None = None

    def refresh(self) -> None:
        with self._lock:
            self._refresh()

    def _refresh(self) -> None:
        try:
            stat = self._path.stat()
        except OSError:
            self._reset()
            return
        identity = (stat.st_dev, stat.st_ino)
        if identity != self._identity or stat.st_size < self._offset:
            self._reset()  # replaced or truncated: the log is only ever appended to
            self._identity = identity
        if stat.st_size == self._offset:
            return
        try:
            with self._path.open("rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read(stat.st_size - self._offset)
        except OSError:
            return
        complete = chunk[: chunk.rfind(b"\n") + 1]  # a line still being written waits
        position = self._offset
        for raw in complete.splitlines(keepends=True):
            self._line_no += 1
            text = raw.decode("utf-8", errors="replace")
            if text.strip():
                self._add(self._line_no, position, len(raw), text.strip())
            position += len(raw)
        self._offset += len(complete)

    def _add(self, line_no: int, offset: int, length: int, text: str) -> None:
        record, problem, task_id = parse_line(text)
        if record is None:
            entry = Entry(line_no, offset, length, task_id, problem or "unreadable")
            self._unreadable += 1
        else:
            entry = Entry(
                line_no,
                offset,
                length,
                task_id,
                None,
                timestamp=record.timestamp,
                agent=record.agent,
                request_id=record.request_id,
                step=record.step,
                step_type=record.step_type,
                status=record.status,
                duration_ms=float(record.duration_ms),
                gist=gist(record),
            )
        if task_id is not None:
            self._by_task.setdefault(task_id, []).append(len(self._entries))
        if record is not None and record.request_id:
            self._by_request.setdefault(record.request_id, []).append(len(self._entries))
        self._entries.append(entry)

    def for_task(self, task_id: str) -> list[Entry]:
        with self._lock:
            self._refresh()
            return [self._entries[i] for i in self._by_task.get(task_id, [])]

    def for_request(self, request_id: str) -> list[Entry]:
        """Every readable entry logged under `request_id`, in file order."""
        with self._lock:
            self._refresh()
            return [self._entries[i] for i in self._by_request.get(request_id, [])]

    def latest_request(self, has_task: Callable[[str], bool]) -> str | None:
        """The request id of the newest readable entry whose task passes `has_task`."""
        with self._lock:
            self._refresh()
            newest = reversed(self._entries)
            return next(
                (
                    e.request_id
                    for e in newest
                    if e.readable and e.request_id and e.task_id and has_task(e.task_id)
                ),
                None,
            )

    def latest(self, limit: int) -> list[Entry]:
        """The newest `limit` entries across all tasks, newest first."""
        with self._lock:
            self._refresh()
            return (
                self._entries[::-1][:limit] if limit < len(self._entries) else self._entries[::-1]
            )

    def unreadable_count(self) -> int:
        with self._lock:
            self._refresh()
            return self._unreadable

    def read_raw(self, entry: Entry) -> str | None:
        """The original text of a line, or None when the file no longer has it."""
        try:
            with self._path.open("rb") as handle:
                handle.seek(entry.offset)
                raw = handle.read(entry.length)
        except OSError:
            return None
        if len(raw) != entry.length:
            return None
        return raw.decode("utf-8", errors="replace").strip()
