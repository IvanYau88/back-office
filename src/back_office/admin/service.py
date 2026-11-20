"""Read-only views over task records and the step log, plus recording decisions.

Everything here treats the files as untrusted and possibly damaged: a task folder or log line that
cannot be read is reported as unreadable, and the rest of the page keeps working. Values are
returned as plain data. The page inserts them as text and never as HTML.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from back_office.admin.decisions import AlreadyDecidedError, Choice, Decision, DecisionStore
from back_office.admin.logindex import Entry, LogIndex, compact, parse_line
from back_office.logs import LogRecord, StepType, now_iso
from back_office.tasks import TaskStatus, make_title, one_line, parse_result

# Board columns, left to right: key, label, status shown in the column.
COLUMNS: tuple[tuple[str, str, TaskStatus], ...] = (
    ("working", "Working", TaskStatus.RUNNING),
    ("needs_you", "Needs you", TaskStatus.NEEDS_YOU),
    ("done", "Done", TaskStatus.DONE),
    ("failed", "Failed", TaskStatus.FAILED),
)

CARDS_PER_COLUMN = 100
LOG_ROWS = 200
SUMMARY_CHARS = 240
MAX_FILE_BYTES = 1_048_576
MAX_TIMELINE_STEPS = 500
PREVIEW_CHARS = 4000
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class UnreadableError(Exception):
    """A record on disk cannot be used. The message says why."""


class NotFoundError(Exception):
    """There is no task with that id."""


class DecisionRefusedError(Exception):
    """A decision cannot be recorded right now. The message is shown to the captain."""


@dataclass(frozen=True)
class Meta:
    title: str
    agent: str
    status: TaskStatus
    created_at: str
    finished_at: str | None
    failure_reason: str | None


def valid_task_id(task_id: str) -> bool:
    return bool(_TASK_ID.match(task_id))


def parse_meta(raw: Any) -> Meta:
    if not isinstance(raw, dict):
        raise UnreadableError("meta.json is not a JSON object")
    raw_status = raw.get("status")
    try:
        status = TaskStatus(raw_status if isinstance(raw_status, str) else "")
    except ValueError:
        raise UnreadableError(f"unknown status {compact(raw_status, 40)}") from None
    text_fields = {key: raw.get(key) for key in ("title", "agent", "created_at")}
    if any(value is not None and not isinstance(value, str) for value in text_fields.values()):
        raise UnreadableError("meta.json has a field of the wrong type")
    finished_at, reason = raw.get("finished_at"), raw.get("failure_reason")
    if finished_at is not None and not isinstance(finished_at, str):
        raise UnreadableError("finished_at is not text")
    if reason is not None and not isinstance(reason, str):
        raise UnreadableError("failure_reason is not text")
    return Meta(
        title=make_title(text_fields["title"] or "") or "Untitled task",
        agent=text_fields["agent"] or "unknown",
        status=status,
        created_at=text_fields["created_at"] or "",
        finished_at=finished_at,
        failure_reason=reason,
    )


def _read_text(path: Path, *, strict: bool) -> str:
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise UnreadableError(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
        data = path.read_bytes()
    except FileNotFoundError:
        raise UnreadableError(f"{path.name} is missing") from None
    except OSError as exc:
        raise UnreadableError(f"{path.name} cannot be read ({type(exc).__name__})") from None
    try:
        return data.decode("utf-8", errors="strict" if strict else "replace")
    except UnicodeDecodeError:
        raise UnreadableError(f"{path.name} is not valid UTF-8") from None


def _preview(value: Any) -> str:
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, indent=2, ensure_ascii=False, default=str)
    )
    if len(text) <= PREVIEW_CHARS:
        return text
    return f"{text[:PREVIEW_CHARS]}\n... ({len(text) - PREVIEW_CHARS} more characters)"


def _input_preview(record: LogRecord) -> str:
    """A model call's input is the whole conversation, so show its size and the last message."""
    payload = record.input
    if record.step_type is StepType.MODEL_CALL and isinstance(payload, dict):
        messages = payload.get("messages")
        if isinstance(messages, list) and messages:
            count = f"{len(messages)} message{'' if len(messages) == 1 else 's'}"
            return f"{count} in context. The last one:\n{_preview(messages[-1])}"
    return _preview(payload)


class AdminService:
    def __init__(
        self,
        *,
        state_dir: Path,
        log_path: Path,
        max_steps: int,
        decisions: DecisionStore,
        lead_name: str,
        demo: bool = False,
    ) -> None:
        self._state_dir = state_dir
        self._logs = LogIndex(log_path)
        self._max_steps = max_steps
        self._decisions = decisions
        self._lead_name = lead_name
        self._demo = demo

    # ---- reads -------------------------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        decided = self._decisions.read()
        tasks: dict[TaskStatus, list[tuple[str, Meta]]] = {status: [] for _, _, status in COLUMNS}
        unreadable: list[dict[str, str]] = []
        for task_id in self._task_ids():
            try:
                meta = self._load_meta(task_id)
            except UnreadableError as exc:
                unreadable.append({"id": task_id, "problem": str(exc)})
                continue
            tasks[meta.status].append((task_id, meta))
        columns = [
            {
                "key": key,
                "label": label,
                "status": status.value,
                "total": len(tasks[status]),
                "cards": [
                    self._card(task_id, meta, decided.by_task.get(task_id))
                    for task_id, meta in tasks[status][:CARDS_PER_COLUMN]
                ],
            }
            for key, label, status in COLUMNS
        ]
        subagents = [self._subagent(task_id, meta) for task_id, meta in tasks[TaskStatus.RUNNING]]
        needs_you = sum(
            1 for task_id, _ in tasks[TaskStatus.NEEDS_YOU] if task_id not in decided.by_task
        )
        return {
            "generated_at": now_iso(),
            "columns": columns,
            "needs_you_count": needs_you,
            "subagents": subagents,
            "unreadable_tasks": unreadable,
            "unreadable_log_lines": self._logs.unreadable_count(),
            "unreadable_decision_lines": decided.unreadable_lines,
            "max_steps": self._max_steps,
            "lead_name": self._lead_name,
            "demo": self._demo,
        }

    def task_detail(self, task_id: str) -> dict[str, Any]:
        if not self._task_exists(task_id):
            raise NotFoundError(f"no task {task_id!r}")
        try:
            meta = self._load_meta(task_id)
        except UnreadableError as exc:
            return {"id": task_id, "readable": False, "problem": str(exc), "timeline": []}
        card = self._card(task_id, meta, self._decisions.get(task_id))
        details, evidence, result_problem = "", [], None
        try:
            parsed = parse_result(_read_text(self._state_dir / task_id / "result.md", strict=False))
            details = parsed.details
            evidence = [{"source": source, "quote": quote} for source, quote in parsed.evidence]
        except UnreadableError as exc:
            result_problem = str(exc)
        entries = self._logs.for_task(task_id)
        return {
            "id": task_id,
            "readable": True,
            "card": card,
            "details": details,
            "evidence": evidence,
            "result_problem": result_problem,
            "timeline": [self._timeline_step(e) for e in entries[-MAX_TIMELINE_STEPS:]],
            "timeline_total": len(entries),
            "decision_block": self._decision_block(meta, card),
            "failure_reason": meta.failure_reason,
            "max_steps": self._max_steps,
        }

    def logs(self) -> dict[str, Any]:
        entries = self._logs.latest(LOG_ROWS)
        ids = {e.task_id for e in entries if e.task_id is not None}
        existing = {task_id for task_id in ids if self._task_exists(task_id)}
        return {
            "entries": [self._log_row(e, e.task_id in existing) for e in entries],
            "unreadable_total": self._logs.unreadable_count(),
        }

    # ---- decisions ---------------------------------------------------------------------

    def decide(self, task_id: str, choice: Choice, request_id: str) -> Decision:
        """Record the captain's decision. It changes nothing else: no action runs."""
        if not self._task_exists(task_id):
            raise NotFoundError(f"no task {task_id!r}")
        try:
            meta = self._load_meta(task_id)
        except UnreadableError as exc:
            raise DecisionRefusedError(f"this task cannot be read: {exc}") from None
        if meta.status is not TaskStatus.NEEDS_YOU:
            raise DecisionRefusedError(
                f"only a 'needs you' task can be decided, and this one is {meta.status.value}"
            )
        current = self._request_id(self._logs.for_task(task_id))
        if current is None:
            raise DecisionRefusedError("this task has no request id in the step log yet")
        if request_id != current:
            raise DecisionRefusedError("this page is out of date: the request id changed")
        try:
            return self._decisions.record(task_id, current, choice)
        except AlreadyDecidedError as exc:
            raise DecisionRefusedError(str(exc)) from None

    # ---- helpers -----------------------------------------------------------------------

    def _task_exists(self, task_id: str) -> bool:
        return valid_task_id(task_id) and (self._state_dir / task_id).is_dir()

    def _task_ids(self) -> list[str]:
        try:
            names = [p.name for p in self._state_dir.iterdir() if p.is_dir()]
        except OSError:
            return []
        return sorted((n for n in names if valid_task_id(n)), reverse=True)  # newest first

    def _load_meta(self, task_id: str) -> Meta:
        text = _read_text(self._state_dir / task_id / "meta.json", strict=True)
        try:
            return parse_meta(json.loads(text))
        except ValueError as exc:
            if isinstance(exc, UnreadableError):
                raise
            raise UnreadableError("meta.json is not valid JSON") from None

    def _summary(self, task_id: str) -> tuple[str | None, str | None]:
        try:
            text = _read_text(self._state_dir / task_id / "result.md", strict=False)
        except UnreadableError as exc:
            return None, str(exc)
        summary = one_line(parse_result(text).summary)
        if not summary:
            return None, "result.md has no summary"
        return compact(summary, SUMMARY_CHARS), None

    def _card(self, task_id: str, meta: Meta, decision: Decision | None) -> dict[str, Any]:
        summary: str | None = None
        note: str | None = "No result yet."
        if meta.status is not TaskStatus.RUNNING:
            summary, note = self._summary(task_id)
        return {
            "id": task_id,
            "title": meta.title,
            "agent": meta.agent,
            "status": meta.status.value,
            "summary": summary,
            "summary_note": note,
            "created_at": meta.created_at,
            "finished_at": meta.finished_at,
            "request_id": self._request_id(self._logs.for_task(task_id)),
            "decision": None
            if decision is None
            else {"choice": decision.choice.value, "timestamp": decision.timestamp},
        }

    def _subagent(self, task_id: str, meta: Meta) -> dict[str, Any]:
        entries = [e for e in self._logs.for_task(task_id) if e.readable]
        tools = [e for e in entries if e.step_type is StepType.TOOL_CALL]
        latest = tools[-1] if tools else None
        return {
            "task_id": task_id,
            "title": meta.title,
            "agent": meta.agent,
            "status": meta.status.value,
            "step": max((e.step for e in entries), default=0),
            "max_steps": self._max_steps,
            "latest_tool": None
            if latest is None
            else {
                "summary": latest.gist,
                "status": latest.status.value if latest.status else "",
                "timestamp": latest.timestamp,
            },
            "last_activity": entries[-1].timestamp if entries else meta.created_at,
        }

    @staticmethod
    def _request_id(entries: list[Entry]) -> str | None:
        ids = [e.request_id for e in entries if e.readable and e.request_id]
        return ids[-1] if ids else None

    @staticmethod
    def _decision_block(meta: Meta, card: dict[str, Any]) -> str | None:
        """Why Approve and Reject are not offered for a task that needs the captain."""
        if meta.status is not TaskStatus.NEEDS_YOU or card["decision"] is not None:
            return None
        if card["request_id"] is None:
            return "No request id was found in the step log, so a decision cannot be recorded."
        return None

    def _log_row(self, entry: Entry, task_exists: bool) -> dict[str, Any]:
        return {
            "line_no": entry.line_no,
            "task_id": entry.task_id,
            "task_exists": task_exists,  # False for a record with no task folder, such as Gmail's
            "problem": entry.problem,
            "timestamp": entry.timestamp,
            "agent": entry.agent,
            "step": entry.step,
            "step_type": entry.step_type.value if entry.step_type else None,
            "status": entry.status.value if entry.status else None,
            "duration_ms": entry.duration_ms,
            "gist": entry.gist if entry.readable else self._raw_preview(entry),
        }

    def _raw_preview(self, entry: Entry) -> str:
        raw = self._logs.read_raw(entry)
        return "(the line is no longer in the file)" if raw is None else compact(raw, 240)

    def _timeline_step(self, entry: Entry) -> dict[str, Any]:
        base = {"line_no": entry.line_no}
        raw = self._logs.read_raw(entry)
        if raw is None:
            return {**base, "readable": False, "problem": "the line is no longer in the file"}
        record, problem, _ = parse_line(raw)
        if record is None:
            return {**base, "readable": False, "problem": problem, "raw": _preview(raw)}
        return {
            **base,
            "readable": True,
            "timestamp": record.timestamp,
            "step": record.step,
            "step_type": record.step_type.value,
            "status": record.status.value,
            "duration_ms": record.duration_ms,
            "agent": record.agent,
            "model": record.model,
            "gist": entry.gist,
            "input": _input_preview(record),
            "output": _preview(record.output),
        }
