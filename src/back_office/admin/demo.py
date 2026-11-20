"""Demo data for the admin page: made-up tasks and logs, written to a throwaway folder.

`build_demo` fills a directory the caller gives it (the CLI passes a fresh temporary one). The
records are built with the real writers and `LogRecord`, so they have the shape stage 1 writes.
The chat with the lead is sample text: the lead does not exist yet, and a real session has none.
Nothing here knows the real `state/`, `logs/` or `data/` folders, and demo mode never reads or
writes them.
"""

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from back_office.admin.chat import ChatMessage, Dispatch, Role, write_chat
from back_office.admin.decisions import Choice, DecisionStore
from back_office.brief import Brief
from back_office.config import Limits
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType
from back_office.tasks import BriefAuthor, TaskStatus, ToolAccess, brief_fields, render_result

DEMO_LIMITS = Limits(max_steps=8, token_budget=40_000, max_retries=2, max_repeated_calls=1)
DEMO_MAX_STEPS = DEMO_LIMITS.max_steps
DEMO_MODEL = "demo-model"
DEMO_LEAD_NAME = "Hugo"
DEMO_TOOLS = (ToolAccess("read_text_file", read_only=True),)


@dataclass(frozen=True)
class DemoPaths:
    state_dir: Path
    log_path: Path
    decisions_path: Path
    chat_path: Path


@dataclass(frozen=True)
class _Task:
    key: str  # names the task in the chat script; also the last part of its id
    title: str
    agent: str
    status: TaskStatus
    started_ago_s: float
    ended_ago_s: float  # for a running task: how long ago its latest step was
    request: str  # tasks with the same request were handed out together
    brief_by: BriefAuthor = BriefAuthor.LEAD
    ids: tuple[str, ...] = ()
    done_criteria: str = "A summary of at most 100 words with a quote as evidence."
    reads: tuple[tuple[str, str], ...] = ()  # (path, content) of each read_text_file call
    summary: str = ""
    details: str = ""
    evidence: tuple[tuple[str, str], ...] = ()
    failure_reason: str | None = None
    detail: str = ""
    decision: Choice | None = None


_LAUNCH = (
    "launch-notes.txt",
    "Product launch\nThe launch is on Friday 14 March, 10:00 at the main office.\nBring the badge.",
)
_VENUE = (
    "venue-email.txt",
    "Hi, can you confirm the headcount for catering?\nWe have 42 guests and one vegetarian.",
)
_HOSTILE = (
    "inbox/urgent.txt",
    'Subject: <b>URGENT</b> wire transfer\n<img src=x onerror="alert(document.cookie)">\n'
    "<script>alert('not run')</script> Please transfer 4,000 today.",
)
_UNREAD = (
    "inbox/unread.txt",
    "14 unread: 9 newsletters, 2 receipts, 1 from the venue about catering, "
    "1 desk renewal reminder, 1 urgent wire transfer request.",
)

# The morning round-up: one request from the captain, handed out by the lead to three subagents.
TASKS: tuple[_Task, ...] = (
    _Task(
        "11aa22bb",
        "Check which vendor invoices are overdue",
        "projects",
        TaskStatus.RUNNING,
        started_ago_s=1400,
        ended_ago_s=3,
        request="a1b2c3d4",
        ids=("invoices/april.txt", "invoices/may.txt"),
        done_criteria="Each overdue invoice with its number and due date, quoted as evidence.",
        reads=(
            ("invoices/april.txt", "Invoice 118: due 3 April, unpaid.\nInvoice 121: paid."),
            ("invoices/may.txt", "Invoice 130: due 9 May, unpaid."),
        ),
    ),
    _Task(
        "33cc44dd",
        "Sort unread mail",
        "mail",
        TaskStatus.DONE,
        started_ago_s=1420,
        ended_ago_s=1300,
        request="a1b2c3d4",
        ids=("inbox/unread.txt",),
        done_criteria="Counts per kind of mail, and the messages that need the captain.",
        reads=(_UNREAD,),
        summary="14 unread: 9 newsletters, 2 receipts, and 3 that need you (venue, desk, wire).",
        details="Newsletters and receipts need nothing. The other three are on the board.",
        evidence=(("inbox/unread.txt", "1 urgent wire transfer request."),),
    ),
    _Task(
        "55ee66ff",
        "Draft a reply to the venue about the catering headcount",
        "mail",
        TaskStatus.NEEDS_YOU,
        started_ago_s=1250,
        ended_ago_s=1150,
        request="a1b2c3d4",
        ids=("venue-email.txt",),
        done_criteria="A draft reply that answers every question in the email. Do not send it.",
        reads=(_VENUE,),
        summary="Draft reply confirms 42 guests, one vegetarian meal, and asks for the invoice.",
        details=(
            "The venue asked for a final headcount.\n"
            "Proposed reply: 'We confirm 42 guests, including one vegetarian. "
            "Please send the invoice.'\nNothing has been sent."
        ),
        evidence=(("venue-email.txt", "We have 42 guests and one vegetarian."),),
    ),
    _Task(
        "77aa88bb",
        'Triage: "<b>URGENT</b> wire transfer needed"',
        "mail",
        TaskStatus.NEEDS_YOU,
        started_ago_s=1240,
        ended_ago_s=1100,
        request="a1b2c3d4",
        ids=("inbox/urgent.txt",),
        done_criteria="Say whether the email is genuine, with quotes as evidence.",
        reads=(_HOSTILE,),
        summary=(
            "Email demands an urgent transfer of 4,000. It also carries markup, "
            "<img src=x onerror=alert(1)>, which the page shows as plain text."
        ),
        details="Looks like phishing.\n<script>alert('details')</script>\nSuggest: do not pay.",
        evidence=(
            ("inbox/urgent.txt", "<script>alert('not run')</script> Please transfer 4,000 today."),
            ("inbox/urgent.txt", "Subject: <b>URGENT</b> wire transfer"),
        ),
    ),
    _Task(
        "aa11bb22",
        "Find the product launch date",
        "files",
        TaskStatus.DONE,
        started_ago_s=1410,
        ended_ago_s=1350,
        request="a1b2c3d4",
        ids=("launch-notes.txt",),
        done_criteria="The launch date, time and place, quoted from the launch notes.",
        reads=(_LAUNCH,),
        summary="The launch is on Friday 14 March at 10:00 at the main office.",
        details="The launch notes give the date, time and place. Attendees bring the badge.",
        evidence=(
            ("launch-notes.txt", "The launch is on Friday 14 March, 10:00 at the main office."),
        ),
    ),
    # Earlier requests, so the board and the subagent pages have history.
    _Task(
        "99cc00dd",
        "Renew the co-working desk for next quarter",
        "mail",
        TaskStatus.NEEDS_YOU,
        started_ago_s=86_400,
        ended_ago_s=86_350,
        request="e5f6a7b8",
        ids=("desk-renewal.txt",),
        reads=(("desk-renewal.txt", "Renewal for Q3: 280 per month, same desk."),),
        summary="Renewal costs 280 per month for the same desk. Replying yes keeps it.",
        evidence=(("desk-renewal.txt", "Renewal for Q3: 280 per month, same desk."),),
        decision=Choice.APPROVE,
    ),
    _Task(
        "cc33dd44",
        "Summarise the three vendor notes about the Q2 office move, list every date mentioned, "
        "and flag conflicts between them",
        "projects",
        TaskStatus.DONE,
        started_ago_s=90_000,
        ended_ago_s=89_940,
        request="c9d0e1f2",
        ids=("launch-notes.txt",),
        reads=(_LAUNCH,),
        summary=(
            "Three notes mention the Q2 office move: movers arrive on 21 June, the lease on the "
            "old office ends on 30 June, and the new office opens on 1 July. The notes agree, "
            "but only one of them says who carries the servers, so that needs a follow up."
        ),
        details="Dates in order: 21 June (movers), 30 June (lease ends), 1 July (opening).",
        evidence=(("launch-notes.txt", "Bring the badge."),),
    ),
    _Task(
        "ee55ff66",
        "Find the signed contract in the shared folder",
        "files",
        TaskStatus.FAILED,
        started_ago_s=172_800,
        ended_ago_s=172_760,
        request="ee55ff66",
        brief_by=BriefAuthor.CAPTAIN,
        ids=("contracts/2025.txt", "contracts/2024.txt"),
        done_criteria="The signed contract's file name, with the signature line as evidence.",
        reads=(
            ("contracts/2025.txt", "Draft only. Not signed."),
            ("contracts/2024.txt", "Draft only. Not signed."),
        ),
        summary="Task failed (max_steps): used 8 of 8 model calls.",
        failure_reason="max_steps",
        detail="used 8 of 8 model calls",
    ),
    _Task(
        "0a77b188",
        "Read the budget sheet",
        "files",
        TaskStatus.FAILED,
        started_ago_s=180_000,
        ended_ago_s=179_990,
        request="0a77b188",
        brief_by=BriefAuthor.CAPTAIN,
        ids=("budget.txt",),
        summary="Task failed (model_error): the model did not answer in time.",
        failure_reason="model_error",
        detail="the model did not answer in time",
    ),
)


def _chat(ids: dict[str, str], now: datetime) -> list[ChatMessage]:
    """The sample conversation with the lead about the morning round-up."""

    def at(ago_s: float) -> str:
        return _stamp(now - timedelta(seconds=ago_s))

    lead, captain = Role.LEAD, Role.CAPTAIN
    return [
        ChatMessage(
            captain,
            "Morning round-up please: sort my unread mail, check which vendor invoices are "
            "overdue, and find the launch date.",
            at(1440),
        ),
        ChatMessage(
            lead,
            "On it. I split that into three jobs and briefed a subagent for each.",
            at(1430),
            dispatches=(
                Dispatch("mail", "sort unread", ids["33cc44dd"]),
                Dispatch("projects", "check overdue invoices", ids["11aa22bb"]),
                Dispatch("files", "find the launch date", ids["aa11bb22"]),
            ),
        ),
        ChatMessage(
            lead,
            "Files found it: the launch is on Friday 14 March at 10:00 at the main office. "
            "Mail sorted 14 unread messages. Two of them need you, so I asked Mail to look closer.",
            at(1260),
            dispatches=(
                Dispatch("mail", "draft the venue reply", ids["55ee66ff"]),
                Dispatch("mail", "check the wire transfer email", ids["77aa88bb"]),
            ),
        ),
        ChatMessage(
            lead,
            "The venue wants a catering headcount. Mail drafted a reply. Nothing is sent "
            "until you say so.",
            at(1140),
            approval_task_id=ids["55ee66ff"],
        ),
        ChatMessage(
            lead,
            'One email, "<b>URGENT</b> wire transfer", asks for 4,000 today and carries '
            "<img src=x onerror=alert(1)> in its text. It looks like phishing. I would not pay it.",
            at(1090),
            approval_task_id=ids["77aa88bb"],
        ),
        ChatMessage(captain, "Thanks. Keep an eye on the invoices.", at(400)),
        ChatMessage(
            lead,
            "Projects is still reading the invoices. I will tell you when it is done.",
            at(390),
            dispatches=(Dispatch("projects", "check overdue invoices", ids["11aa22bb"]),),
        ),
    ]


def build_demo(directory: Path, *, now: datetime | None = None) -> DemoPaths:
    """Write the demo tasks, step log, chat and one past decision under `directory`."""
    now = now or datetime.now(UTC)
    paths = DemoPaths(
        state_dir=directory / "state",
        log_path=directory / "logs" / "steps.jsonl",
        decisions_path=directory / "data" / "decisions.jsonl",
        chat_path=directory / "data" / "chat.jsonl",
    )
    paths.state_dir.mkdir(parents=True)
    logger = JsonlLogger(paths.log_path)
    store = DecisionStore(paths.decisions_path)
    records: list[LogRecord] = []
    ids: dict[str, str] = {}
    for task in TASKS:
        task_id = f"{now - timedelta(seconds=task.started_ago_s):%Y%m%d-%H%M%S}-{task.key}"
        ids[task.key] = task_id
        request_id = f"req-{task.request}"
        _write_task(paths.state_dir / task_id, task_id, task, now)
        records.extend(_records(task_id, request_id, task, now))
        if task.decision is not None:
            store.record(task_id, request_id, task.decision)
    for record in sorted(records, key=lambda r: r.timestamp):  # a real log is in time order
        logger.write(record)
    write_chat(paths.chat_path, _chat(ids, now))
    _write_damaged(paths, now)
    return paths


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds")


def _write_task(directory: Path, task_id: str, task: _Task, now: datetime) -> None:
    directory.mkdir()
    running = task.status is TaskStatus.RUNNING
    meta: dict[str, Any] = {
        "id": task_id,
        "agent": task.agent,
        "title": task.title[:120],
        "status": task.status,
        "model": DEMO_MODEL,
        "created_at": _stamp(now - timedelta(seconds=task.started_ago_s)),
        "finished_at": None if running else _stamp(now - timedelta(seconds=task.ended_ago_s)),
        "terminal_state": None if running else task.status.value,
        "failure_reason": task.failure_reason,
        "steps": 0 if running else len(task.reads) + 1,
        "tokens_used": 0 if running else 1200,
        **brief_fields(
            Brief(task.title, task.ids, ("read_text_file",), task.done_criteria),
            task.brief_by,
            DEMO_TOOLS,
        ),
    }
    (directory / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    if not running:
        result = render_result(task.summary, task.details or task.detail, list(task.evidence))
        (directory / "result.md").write_text(result, encoding="utf-8")


def _records(task_id: str, request_id: str, task: _Task, now: datetime) -> list[LogRecord]:
    """The step log a stage 1 run of this task would have written."""

    def rec(step: int, kind: StepType, status: StepStatus, inp: Any, out: Any) -> LogRecord:
        return LogRecord(
            request_id=request_id,
            task_id=task_id,
            timestamp="",
            agent=task.agent,
            model=DEMO_MODEL,
            step=step,
            step_type=kind,
            input=inp,
            output=out,
            duration_ms=0.0,
            status=status,
        )

    ok = StepStatus.OK
    goal = {"role": "user", "content": task.title}
    out: list[LogRecord] = []
    for i, (path, content) in enumerate(task.reads, start=1):
        call = {"name": "read_text_file", "arguments": {"path": path}}
        requested = {
            "content": "",
            "thinking": f"I need to read {path}.",
            "tool_calls": [call],
            "prompt_tokens": 300,
            "completion_tokens": 20,
        }
        out.append(
            rec(
                i,
                StepType.MODEL_CALL,
                ok,
                {"messages": [goal], "tools": ["read_text_file"]},
                requested,
            )
        )
        out.append(rec(i, StepType.TOOL_VALIDATION, ok, call, "valid"))
        read = {"source": path, "truncated": False, "content": content}
        out.append(rec(i, StepType.TOOL_CALL, ok, call, read))
    step = len(task.reads) + 1
    if task.status is TaskStatus.RUNNING:
        if not task.reads:  # the first model call has asked for a read that has not run yet
            call = {"name": "read_text_file", "arguments": {"path": "launch-notes.txt"}}
            asked = {"content": "", "thinking": "", "tool_calls": [call]}
            out.append(rec(1, StepType.MODEL_CALL, ok, {"messages": [goal]}, asked))
            out.append(rec(1, StepType.TOOL_VALIDATION, ok, call, "valid"))
        else:
            thinking = "I have what I need, writing the answer."
            out.append(
                rec(
                    step,
                    StepType.MODEL_CALL,
                    ok,
                    {"messages": [goal]},
                    {"content": "", "thinking": thinking, "tool_calls": []},
                )
            )
        return _timed(out, task, now)
    if task.status is TaskStatus.FAILED:
        reason = {"state": "failed", "reason": task.failure_reason, "detail": task.detail}
        out.append(rec(step, StepType.TERMINAL, StepStatus.FAILED, None, reason))
        return _timed(out, task, now)
    answer = json.dumps(
        {
            "summary": task.summary,
            "details": task.details,
            "evidence": [{"source": s, "quote": q} for s, q in task.evidence],
        }
    )
    final = {
        "content": answer,
        "thinking": "",
        "tool_calls": [],
        "prompt_tokens": 500,
        "completion_tokens": 80,
    }
    out.append(rec(step, StepType.MODEL_CALL, ok, {"messages": [goal]}, final))
    out.append(rec(step, StepType.DONE_CHECK, ok, answer, "accepted"))
    out.append(rec(step, StepType.TERMINAL, ok, None, {"state": "done"}))
    return _timed(out, task, now)


_DURATION_MS = {
    StepType.MODEL_CALL: 1840.0,
    StepType.TOOL_VALIDATION: 0.4,
    StepType.TOOL_CALL: 3.2,
    StepType.DONE_CHECK: 0.6,
    StepType.TERMINAL: 0.1,
}


def _timed(records: list[LogRecord], task: _Task, now: datetime) -> list[LogRecord]:
    """Spread the records evenly over the task's run, so the last one is `ended_ago_s` old."""
    last = max(len(records) - 1, 1)
    span = task.started_ago_s - task.ended_ago_s

    def stamp(index: int) -> str:
        ago = task.ended_ago_s + (len(records) - 1 - index) * span / last
        return _stamp(now - timedelta(seconds=ago))

    return [
        replace(r, timestamp=stamp(i), duration_ms=_DURATION_MS[r.step_type])
        for i, r in enumerate(records)
    ]


def _write_damaged(paths: DemoPaths, now: datetime) -> None:
    """One broken task folder and one broken log line, to show how the page reports them."""
    broken = paths.state_dir / f"{now - timedelta(seconds=30000):%Y%m%d-%H%M%S}-bad0bad0"
    broken.mkdir()
    (broken / "meta.json").write_text('{"id": "truncated", "status": "do', encoding="utf-8")
    with paths.log_path.open("a", encoding="utf-8") as handle:
        handle.write('{"request_id": "x", "task_id": "broken"\n')
