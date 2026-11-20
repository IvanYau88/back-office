"""The captain's Allow and Deny decisions: an append-only JSON Lines file.

One line per decision: task id, request id, choice, and a timestamp. This module is the only
code that touches the file. It opens the file for appending and offers no way to update or delete
a decision, and a second decision on the same task is refused. Recording a decision runs no action.
"""

import json
import os
import threading
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from back_office.logs import now_iso


class Choice(StrEnum):
    """The stored values. The page labels them Allow and Deny."""

    APPROVE = "approve"
    REJECT = "reject"


@dataclass(frozen=True)
class Decision:
    task_id: str
    request_id: str
    choice: Choice
    timestamp: str  # ISO 8601, UTC

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, line: str) -> Decision:
        data = json.loads(line)
        if not isinstance(data, dict) or set(data) != {
            "task_id",
            "request_id",
            "choice",
            "timestamp",
        }:
            raise ValueError("not a decision record")
        values = [data["task_id"], data["request_id"], data["timestamp"]]
        if not all(isinstance(value, str) and value for value in values):
            raise ValueError("decision fields must be non-empty strings")
        return cls(data["task_id"], data["request_id"], Choice(data["choice"]), data["timestamp"])


class AlreadyDecidedError(Exception):
    """The task already has a decision. Decisions are final."""

    def __init__(self, decision: Decision) -> None:
        past = "allowed" if decision.choice is Choice.APPROVE else "denied"
        super().__init__(f"task {decision.task_id} was already {past} at {decision.timestamp}")
        self.decision = decision


@dataclass(frozen=True)
class DecisionLog:
    """What the file holds right now. The first decision on a task is the one that counts."""

    by_task: dict[str, Decision]
    unreadable_lines: int


class DecisionStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def read(self) -> DecisionLog:
        try:
            data = self._path.read_bytes()
        except FileNotFoundError:
            return DecisionLog({}, 0)
        except OSError:
            return DecisionLog({}, 1)
        by_task: dict[str, Decision] = {}
        unreadable = 0
        for raw in data.decode("utf-8", errors="replace").splitlines():
            if not raw.strip():
                continue
            try:
                decision = Decision.from_json(raw)
            except ValueError:  # includes JSONDecodeError and a bad choice
                unreadable += 1
                continue
            by_task.setdefault(decision.task_id, decision)
        return DecisionLog(by_task, unreadable)

    def get(self, task_id: str) -> Decision | None:
        return self.read().by_task.get(task_id)

    def record(self, task_id: str, request_id: str, choice: Choice) -> Decision:
        """Append one decision. Raises `AlreadyDecidedError` instead of writing a second one."""
        with self._lock:
            existing = self.read().by_task.get(task_id)
            if existing is not None:
                raise AlreadyDecidedError(existing)
            decision = Decision(task_id, request_id, choice, now_iso())
            self._append(decision.to_json() + "\n")
            return decision

    def _append(self, line: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = line.encode("utf-8")
        if self._ends_mid_line():
            data = b"\n" + data  # a crash left a partial line: never glue a new record to it
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)

    def _ends_mid_line(self) -> bool:
        try:
            with self._path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    return False
                handle.seek(-1, os.SEEK_END)
                return handle.read(1) != b"\n"
        except FileNotFoundError:
            return False
