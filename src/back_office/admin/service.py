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

from back_office.admin.chat import Chat, Dispatch, read_chat
from back_office.admin.decisions import (
    AlreadyDecidedError,
    Choice,
    Decision,
    DecisionLog,
    DecisionStore,
)
from back_office.admin.logindex import Entry, LogIndex, compact, parse_line
from back_office.config import Limits
from back_office.logs import LogRecord, StepStatus, StepType, now_iso
from back_office.tasks import (
    BriefAuthor,
    StoredBrief,
    TaskStatus,
    make_title,
    one_line,
    parse_result,
    read_stored_brief,
)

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
RECENT_RUNS = 10
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def is_decided(task_id: str, decided: DecisionLog) -> bool:
    """The one definition of "decided": the append-only decisions record has a line for the task."""
    return task_id in decided.by_task


def needs_captain(task_id: str, meta: Meta, decided: DecisionLog) -> bool:
    """A task needs the captain when it is in needs-you and has no decision yet.

    The rail badge, the "Needs you" column, the chat cards, the subagent status and "Next
    decision" all read this, so they cannot disagree.
    """
    return meta.status is TaskStatus.NEEDS_YOU and not is_decided(task_id, decided)


def board_status(task_id: str, meta: Meta, decided: DecisionLog) -> TaskStatus:
    """The column a task is shown in. A decided needs-you task moves to Done."""
    if meta.status is TaskStatus.NEEDS_YOU and is_decided(task_id, decided):
        return TaskStatus.DONE
    return meta.status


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
    model: str = ""
    steps: int | None = None  # model calls used, written when the task finishes
    brief: StoredBrief | None = None  # tasks created before briefs were stored have none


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
    text_fields = {key: raw.get(key) for key in ("title", "agent", "created_at", "model")}
    if any(value is not None and not isinstance(value, str) for value in text_fields.values()):
        raise UnreadableError("meta.json has a field of the wrong type")
    finished_at, reason = raw.get("finished_at"), raw.get("failure_reason")
    if finished_at is not None and not isinstance(finished_at, str):
        raise UnreadableError("finished_at is not text")
    if reason is not None and not isinstance(reason, str):
        raise UnreadableError("failure_reason is not text")
    steps = raw.get("steps")
    return Meta(
        title=make_title(text_fields["title"] or "") or "Untitled task",
        agent=one_line(text_fields["agent"] or "") or "unknown",
        status=status,
        created_at=text_fields["created_at"] or "",
        finished_at=finished_at,
        failure_reason=reason,
        model=text_fields["model"] or "",
        steps=steps if isinstance(steps, int) and not isinstance(steps, bool) else None,
        brief=read_stored_brief(raw),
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
        limits: Limits,
        decisions: DecisionStore,
        lead_name: str,
        subagent_model: str,
        lead_model: str | None = None,
        chat_path: Path | None = None,
        demo: bool = False,
    ) -> None:
        self._state_dir = state_dir
        self._logs = LogIndex(log_path)
        self._limits = limits
        self._max_steps = limits.max_steps
        self._decisions = decisions
        self._lead_name = lead_name
        self._subagent_model = subagent_model
        self._lead_model = lead_model
        self._chat_path = chat_path  # None until the lead exists: the chat is an empty shell
        self._demo = demo

    # ---- reads -------------------------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        decided = self._decisions.read()
        loaded, unreadable = self._load_tasks()
        tasks: dict[TaskStatus, list[tuple[str, Meta]]] = {status: [] for _, _, status in COLUMNS}
        for task_id, meta in loaded:
            tasks[board_status(task_id, meta, decided)].append((task_id, meta))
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
        waiting = tasks[TaskStatus.NEEDS_YOU]  # every task in this column is undecided
        chat = self._read_chat()
        return {
            "generated_at": now_iso(),
            "columns": columns,
            "needs_you_count": len(waiting),
            "next_decision": _oldest(waiting),
            "lead": self._lead_row(chat),
            "subagents": self._subagent_rows(loaded, decided),
            "models": {"subagent": self._subagent_model, "lead": self._lead_model},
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
            "brief": _brief_view(meta.brief),
        }

    def logs(self) -> dict[str, Any]:
        entries = self._logs.latest(LOG_ROWS)
        ids = {e.task_id for e in entries if e.task_id is not None}
        existing = {task_id for task_id in ids if self._task_exists(task_id)}
        return {
            "entries": [self._log_row(e, e.task_id in existing) for e in entries],
            "unreadable_total": self._logs.unreadable_count(),
        }

    def chat(self) -> dict[str, Any]:
        """The conversation with the lead, or, before the lead exists, what still waits on you.

        Dispatch and approval states come from the task records and the decisions file, so the
        chat can never show a task as done when its record says otherwise.
        """
        decided = self._decisions.read()
        if self._chat_path is None:
            loaded, _ = self._load_tasks()
            waiting = [
                (task_id, meta) for task_id, meta in loaded if needs_captain(task_id, meta, decided)
            ]
            waiting.sort(key=lambda item: (item[1].created_at, item[0]))
            return {
                "available": False,
                "messages": [],
                "waiting": [self._approval(task_id, decided) for task_id, _ in waiting],
                "unreadable_lines": 0,
                "problem": None,
            }
        chat = read_chat(self._chat_path)
        return {
            "available": True,
            "messages": [
                {
                    "role": m.role.value,
                    "text": m.text,
                    "timestamp": m.timestamp,
                    "dispatches": [self._dispatch(d) for d in m.dispatches],
                    "approval": None
                    if m.approval_task_id is None
                    else self._approval(m.approval_task_id, decided),
                }
                for m in chat.messages
            ],
            "waiting": [],
            "unreadable_lines": chat.unreadable_lines,
            "problem": chat.problem,
        }

    def activity(self) -> dict[str, Any]:
        """How the newest request ran, step by step, and the guardrails it ran under."""
        request_id = self._logs.latest_request(self._task_exists)
        guardrails = [
            f"Step limit {self._limits.max_steps}",
            f"Up to {self._limits.max_retries} retries",
            "Subagents read-only",
            "You approve writes",
        ]
        if request_id is None:
            return {"request_id": None, "steps": [], "guardrails": guardrails}
        entries = [e for e in self._logs.for_request(request_id) if e.readable]
        task_ids = list(dict.fromkeys(e.task_id for e in entries if e.task_id))
        tasks: list[tuple[str, Meta, list[Entry]]] = []
        for task_id in task_ids:
            if not self._task_exists(task_id):
                continue
            try:
                meta = self._load_meta(task_id)
            except UnreadableError:
                continue
            tasks.append((task_id, meta, [e for e in entries if e.task_id == task_id]))
        decided = self._decisions.read()
        return {
            "request_id": request_id,
            "steps": _request_steps(tasks, decided.by_task, self._lead_name),
            "guardrails": [*guardrails, f"Logged under {request_id}"],
        }

    def subagent(self, name: str) -> dict[str, Any]:
        """Everything the read-only subagent page shows, from its task records and step log."""
        loaded, _ = self._load_tasks()
        mine = [(task_id, meta) for task_id, meta in loaded if meta.agent == name]
        if not mine:
            raise NotFoundError(f"no subagent {name!r}")
        decided = self._decisions.read()
        row = self._subagent_row(name, mine, decided)
        task_id, meta = next((t, m) for t, m in mine if t == row["latest_task_id"])
        entries = [e for e in self._logs.for_task(task_id) if e.readable]
        checks = [e for e in entries if e.step_type is StepType.DONE_CHECK]
        result = None
        if meta.status is not TaskStatus.RUNNING:
            summary, note = self._summary(task_id)
            evidence = self._first_evidence(task_id)
            result = {"summary": summary, "summary_note": note, "evidence": evidence}
        tools = meta.brief.tools if meta.brief else ()
        return {
            **row,
            "runs": len(mine),
            "latest": {
                "card": self._card(task_id, meta, decided.by_task.get(task_id)),
                "brief": _brief_view(meta.brief),
                "tool_calls": [
                    self._tool_chip(e) for e in entries if e.step_type is StepType.TOOL_CALL
                ],
                "result": result,
                "done_check": None
                if not checks
                else ("passed" if checks[-1].status is StepStatus.OK else "rejected"),
            },
            "model": meta.model or None,
            "max_steps": self._max_steps,
            "read_only": all(t.read_only for t in tools) if tools else None,
            "allowed_tools": [{"name": t.name, "read_only": t.read_only} for t in tools],
            "recent_runs": [
                {
                    "id": run_id,
                    "title": run.title,
                    "status": run.status.value,
                    "created_at": run.created_at,
                    "request_id": self._request_id(self._logs.for_task(run_id)),
                    "decision": decision.choice.value
                    if (decision := decided.by_task.get(run_id))
                    else None,
                }
                for run_id, run in mine[:RECENT_RUNS]
            ],
            "limits": self._limit_chips(),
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

    def _load_tasks(self) -> tuple[list[tuple[str, Meta]], list[dict[str, str]]]:
        """Every readable task, newest first, and the problems of the ones that are not."""
        loaded: list[tuple[str, Meta]] = []
        unreadable: list[dict[str, str]] = []
        for task_id in self._task_ids():
            try:
                loaded.append((task_id, self._load_meta(task_id)))
            except UnreadableError as exc:
                unreadable.append({"id": task_id, "problem": str(exc)})
        return loaded, unreadable

    def _load_meta(self, task_id: str) -> Meta:
        text = _read_text(self._state_dir / task_id / "meta.json", strict=True)
        try:
            return parse_meta(json.loads(text))
        except ValueError as exc:
            if isinstance(exc, UnreadableError):
                raise
            raise UnreadableError("meta.json is not valid JSON") from None

    def _read_chat(self) -> Chat | None:
        return None if self._chat_path is None else read_chat(self._chat_path)

    def _lead_row(self, chat: Chat | None) -> dict[str, Any]:
        latest = chat.messages[-1] if chat and chat.messages else None
        return {
            "name": self._lead_name,
            "chat_available": chat is not None,
            "latest_at": latest.timestamp if latest else None,
            "preview": compact(latest.text, SUMMARY_CHARS) if latest else None,
        }

    def _subagent_rows(
        self, loaded: list[tuple[str, Meta]], decided: DecisionLog
    ) -> list[dict[str, Any]]:
        """One row per subagent found in the task records, the most recently busy first."""
        by_agent: dict[str, list[tuple[str, Meta]]] = {}
        for task_id, meta in loaded:  # newest first, so each list is too
            by_agent.setdefault(meta.agent, []).append((task_id, meta))
        return [self._subagent_row(name, mine, decided) for name, mine in by_agent.items()]

    def _subagent_row(
        self, name: str, mine: list[tuple[str, Meta]], decided: DecisionLog
    ) -> dict[str, Any]:
        """Status, first match wins: waiting on you, working, then the focus task's outcome.

        The focus task is the oldest undecided needs-you task, else the newest running task,
        else the newest task. The page and the row both describe it.
        """
        undecided = [(i, m) for i, m in mine if needs_captain(i, m, decided)]
        waiting = len(undecided)
        running = [(task_id, meta) for task_id, meta in mine if meta.status is TaskStatus.RUNNING]
        latest_id, latest = undecided[-1] if undecided else (running or mine)[0]
        if waiting:
            state = "waiting"
        elif running:
            state = "working"
        elif latest.status in {TaskStatus.DONE, TaskStatus.FAILED}:
            state = latest.status.value
        else:
            state = "idle"
        entries = [e for e in self._logs.for_task(latest_id) if e.readable]
        return {
            "name": name,
            "display_name": display_name(name),
            "state": state,
            "waiting": waiting,
            "latest_task_id": latest_id,
            "preview": latest.title,
            "step": max((e.step for e in entries), default=0),
            "max_steps": self._max_steps,
            "last_activity": entries[-1].timestamp if entries else latest.created_at,
        }

    def _summary(self, task_id: str) -> tuple[str | None, str | None]:
        try:
            text = _read_text(self._state_dir / task_id / "result.md", strict=False)
        except UnreadableError as exc:
            return None, str(exc)
        summary = one_line(parse_result(text).summary)
        if not summary:
            return None, "result.md has no summary"
        return compact(summary, SUMMARY_CHARS), None

    def _first_evidence(self, task_id: str) -> dict[str, str | None] | None:
        try:
            text = _read_text(self._state_dir / task_id / "result.md", strict=False)
        except UnreadableError:
            return None
        evidence = parse_result(text).evidence
        if not evidence:
            return None
        source, quote = evidence[0]
        return {"source": source, "quote": quote}

    def _card(self, task_id: str, meta: Meta, decision: Decision | None) -> dict[str, Any]:
        summary: str | None = None
        note: str | None = "No result yet."
        if meta.status is not TaskStatus.RUNNING:
            summary, note = self._summary(task_id)
        entries = self._logs.for_task(task_id)
        logged_step = max((e.step for e in entries if e.readable), default=0)
        return {
            "id": task_id,
            "title": meta.title,
            "agent": meta.agent,
            "agent_display": display_name(meta.agent),
            "status": meta.status.value,
            "summary": summary,
            "summary_note": note,
            "created_at": meta.created_at,
            "finished_at": meta.finished_at,
            "model": meta.model or None,
            "step": meta.steps if meta.steps is not None and meta.finished_at else logged_step,
            "max_steps": self._max_steps,
            "request_id": self._request_id(entries),
            "decision": None
            if decision is None
            else {"choice": decision.choice.value, "timestamp": decision.timestamp},
        }

    def _dispatch(self, dispatch: Dispatch) -> dict[str, Any]:
        status: str | None = None
        if self._task_exists(dispatch.task_id):
            try:
                status = self._load_meta(dispatch.task_id).status.value
            except UnreadableError:
                status = None
        return {
            "subagent": dispatch.subagent,
            "display_name": display_name(dispatch.subagent),
            "label": dispatch.label,
            "task_id": dispatch.task_id,
            "task_exists": status is not None,
            "status": status,
        }

    def _approval(self, task_id: str, decided: DecisionLog) -> dict[str, Any]:
        """An inline "Needs your OK" card. A missing or unreadable task says so."""
        if not self._task_exists(task_id):
            return {"task_id": task_id, "readable": False, "problem": "this task does not exist"}
        try:
            meta = self._load_meta(task_id)
        except UnreadableError as exc:
            return {"task_id": task_id, "readable": False, "problem": str(exc)}
        card = self._card(task_id, meta, decided.by_task.get(task_id))
        return {
            "task_id": task_id,
            "readable": True,
            "card": card,
            "decision_block": self._decision_block(meta, card),
        }

    def _tool_chip(self, entry: Entry) -> dict[str, Any]:
        """A short label for a tool call: its name and its first text argument."""
        label = "tool call"
        raw = self._logs.read_raw(entry)
        record = parse_line(raw)[0] if raw is not None else None
        payload = record.input if record is not None else None
        if isinstance(payload, dict) and isinstance(payload.get("name"), str):
            arguments = payload.get("arguments")
            first = (
                next(
                    (v for v in arguments.values() if isinstance(v, str)),
                    None,
                )
                if isinstance(arguments, dict)
                else None
            )
            label = compact(f"{payload['name']} {first}" if first else payload["name"], 80)
        return {
            "label": label,
            "status": entry.status.value if entry.status else None,
            "line_no": entry.line_no,
        }

    def _limit_chips(self) -> list[str]:
        limits = self._limits
        return [
            f"{limits.max_steps} model calls",
            f"{limits.token_budget:,} tokens",
            f"Up to {limits.max_retries} retries",
            f"Repeated calls: {limits.max_repeated_calls}",
        ]

    @staticmethod
    def _request_id(entries: list[Entry]) -> str | None:
        ids = [e.request_id for e in entries if e.readable and e.request_id]
        return ids[-1] if ids else None

    @staticmethod
    def _decision_block(meta: Meta, card: dict[str, Any]) -> str | None:
        """Why Allow and Deny are not offered for a task that needs the captain."""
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


def display_name(agent: str) -> str:
    """How a subagent's name is shown: its record name with a capital first letter."""
    return agent[:1].upper() + agent[1:]


def _oldest(waiting: list[tuple[str, Meta]]) -> str | None:
    """The task that has waited longest. Ids sort by creation time, so they break ties."""
    if not waiting:
        return None
    return min(waiting, key=lambda item: (item[1].created_at, item[0]))[0]


def _brief_view(brief: StoredBrief | None) -> dict[str, Any] | None:
    if brief is None:
        return None
    return {
        "goal": brief.goal,
        "ids": list(brief.ids),
        "allowed_tools": list(brief.allowed_tools),
        "done_criteria": brief.done_criteria,
        "written_by": brief.written_by.value,
        "tools": [{"name": t.name, "read_only": t.read_only} for t in brief.tools],
    }


def _request_steps(
    tasks: list[tuple[str, Meta, list[Entry]]],
    decisions: dict[str, Decision],
    lead_name: str,
) -> list[dict[str, Any]]:
    """The steps of one request, each marked done, waiting, or failed. Nothing is invented:
    a step with no record behind it (such as the lead's plan, before the lead exists) is left out.
    """
    steps: list[dict[str, Any]] = []
    briefs = [meta.brief for _, meta, _ in tasks if meta.brief is not None]
    if briefs:
        authors = {b.written_by for b in briefs}
        who = (
            lead_name
            if authors == {BriefAuthor.LEAD}
            else "you"
            if authors == {BriefAuthor.CAPTAIN}
            else f"you and {lead_name}"
        )
        count = f"{len(briefs)} brief{'' if len(briefs) == 1 else 's'}"
        steps.append(
            {"key": "briefs", "state": "done", "label": f"{count} from {who}", "detail": "sent"}
        )
    for task_id, meta, entries in tasks:
        tool_calls = sum(1 for e in entries if e.step_type is StepType.TOOL_CALL)
        name = display_name(meta.agent)
        state = {
            TaskStatus.RUNNING: "waiting",
            TaskStatus.FAILED: "failed",
        }.get(meta.status, "done")
        detail = f"{tool_calls} tool call{'' if tool_calls == 1 else 's'}"
        if meta.status is TaskStatus.RUNNING:
            detail = f"working, {detail}"
        elif meta.status is TaskStatus.FAILED:
            detail = f"failed ({meta.failure_reason or 'unknown reason'})"
        steps.append(
            {
                "key": f"task-{task_id}",
                "state": state,
                "label": f"{name}: {meta.title}",
                "detail": detail,
                "task_id": task_id,
            }
        )
    checks = [_done_check(meta, entries) for _, meta, entries in tasks]
    if checks:
        passed = checks.count("done")
        state = "failed" if "failed" in checks else "done" if passed == len(checks) else "waiting"
        steps.append(
            {
                "key": "done-check",
                "state": state,
                "label": "Done check",
                "detail": f"passed for {passed} of {len(checks)}",
            }
        )
    needs_you = [task_id for task_id, meta, _ in tasks if meta.status is TaskStatus.NEEDS_YOU]
    if needs_you:
        open_ids = [task_id for task_id in needs_you if task_id not in decisions]
        if open_ids:
            detail = f"{len(open_ids)} waiting on you"
        else:
            words = {d.choice for task_id, d in decisions.items() if task_id in needs_you}
            detail = (
                "You allowed"
                if words == {Choice.APPROVE}
                else ("You denied" if words == {Choice.REJECT} else "You decided")
            )
        steps.append(
            {
                "key": "approval",
                "state": "waiting" if open_ids else "done",
                "label": "Your OK",
                "detail": detail,
                "task_id": open_ids[0] if open_ids else None,
            }
        )
    return steps


def _done_check(meta: Meta, entries: list[Entry]) -> str:
    checks = [e for e in entries if e.step_type is StepType.DONE_CHECK]
    if checks and checks[-1].status is StepStatus.OK:
        return "done"
    if meta.status is TaskStatus.FAILED:
        return "failed"
    return "waiting"
