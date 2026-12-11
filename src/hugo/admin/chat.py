"""The conversation with the lead, read from a JSON Lines file. One message per line.

The lead does not exist yet, so only demo mode has such a file. A real session passes no chat
file, and the page shows an empty chat. Each line is untrusted: a line that does not have the
expected shape is counted as unreadable and skipped, and the rest of the chat still shows.
"""

import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

MAX_CHAT_BYTES = 1_048_576
MAX_MESSAGES = 200


class Role(StrEnum):
    CAPTAIN = "captain"
    LEAD = "lead"


@dataclass(frozen=True)
class Dispatch:
    """The lead handed a task to a subagent. Its state comes from the task record, not here."""

    subagent: str
    label: str
    task_id: str


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    text: str
    timestamp: str  # ISO 8601, UTC
    dispatches: tuple[Dispatch, ...] = ()
    approval_task_id: str | None = None  # a task that needs the captain, shown inline

    def to_json(self) -> str:
        data = asdict(self)
        data["dispatches"] = [asdict(d) for d in self.dispatches]
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, line: str) -> ChatMessage:
        data = json.loads(line)
        if not isinstance(data, dict):
            raise ValueError("not a chat message")
        role, text, stamp = data.get("role"), data.get("text"), data.get("timestamp")
        approval = data.get("approval_task_id")
        raw_dispatches = data.get("dispatches", [])
        if not isinstance(text, str) or not isinstance(stamp, str):
            raise ValueError("text and timestamp must be text")
        if approval is not None and not isinstance(approval, str):
            raise ValueError("approval_task_id must be text")
        if not isinstance(raw_dispatches, list):
            raise ValueError("dispatches must be a list")
        return cls(
            Role(role if isinstance(role, str) else ""),
            text,
            stamp,
            tuple(_dispatch(item) for item in raw_dispatches),
            approval,
        )


def _dispatch(item: Any) -> Dispatch:
    if not isinstance(item, dict):
        raise ValueError("a dispatch must be an object")
    subagent, label, task_id = item.get("subagent"), item.get("label"), item.get("task_id")
    if not (isinstance(subagent, str) and isinstance(label, str) and isinstance(task_id, str)):
        raise ValueError("a dispatch needs a subagent, a label and a task id")
    if not (subagent and label and task_id):
        raise ValueError("a dispatch needs a subagent, a label and a task id")
    return Dispatch(subagent, label, task_id)


@dataclass(frozen=True)
class Chat:
    messages: tuple[ChatMessage, ...]
    unreadable_lines: int
    problem: str | None = None  # the whole file could not be read


def read_chat(path: Path) -> Chat:
    """The newest `MAX_MESSAGES` messages. Never raises for a missing or damaged file."""
    try:
        if path.stat().st_size > MAX_CHAT_BYTES:
            return Chat((), 0, f"the chat file is larger than {MAX_CHAT_BYTES} bytes")
        data = path.read_bytes()
    except FileNotFoundError:
        return Chat((), 0)
    except OSError as exc:
        return Chat((), 0, f"the chat file cannot be read ({type(exc).__name__})")
    messages: list[ChatMessage] = []
    unreadable = 0
    for line in data.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            messages.append(ChatMessage.from_json(line))
        except ValueError:  # includes JSONDecodeError and an unknown role
            unreadable += 1
    return Chat(tuple(messages[-MAX_MESSAGES:]), unreadable)


def write_chat(path: Path, messages: list[ChatMessage]) -> None:
    """For demo mode only: write a whole sample conversation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(m.to_json() + "\n" for m in messages), encoding="utf-8")
