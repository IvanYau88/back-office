"""Demo data for the admin page: made-up tasks and logs, written to a throwaway folder.

`build_demo` fills a directory the caller gives it (the CLI passes a fresh temporary one). The
records are built with the real writers and `LogRecord`, so they have the shape stage 1 writes.
Nothing here knows the real `state/`, `logs/` or `data/` folders, and demo mode never reads or
writes them.
"""

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from back_office.admin.decisions import Choice, DecisionStore
from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType
from back_office.tasks import TaskStatus, render_result

DEMO_MAX_STEPS = 8
DEMO_MODEL = "demo-model"
DEMO_LEAD_NAME = "Hugo"


@dataclass(frozen=True)
class DemoPaths:
    state_dir: Path
    log_path: Path
    decisions_path: Path


@dataclass(frozen=True)
class _Task:
    suffix: str
    title: str
    agent: str
    status: TaskStatus
    started_ago_s: float
    ended_ago_s: float  # for a running task: how long ago its latest step was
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

TASKS: tuple[_Task, ...] = (
    _Task(
        "11aa22bb",
        "Check which vendor invoices are overdue",
        "invoice-checker",
        TaskStatus.RUNNING,
        started_ago_s=40,
        ended_ago_s=3,
        reads=(
            ("invoices/april.txt", "Invoice 118: due 3 April, unpaid.\nInvoice 121: paid."),
            ("invoices/may.txt", "Invoice 130: due 9 May, unpaid."),
        ),
    ),
    _Task(
        "33cc44dd",
        "Find the launch date in the launch notes",
        "file-reader",
        TaskStatus.RUNNING,
        started_ago_s=9,
        ended_ago_s=1,
    ),
    _Task(
        "55ee66ff",
        "Draft a reply to the venue about the catering headcount",
        "mail-drafter",
        TaskStatus.NEEDS_YOU,
        started_ago_s=600,
        ended_ago_s=560,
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
        "mail-triage",
        TaskStatus.NEEDS_YOU,
        started_ago_s=1500,
        ended_ago_s=1460,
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
        "99cc00dd",
        "Renew the co-working desk for next quarter",
        "mail-drafter",
        TaskStatus.NEEDS_YOU,
        started_ago_s=4000,
        ended_ago_s=3950,
        reads=(("desk-renewal.txt", "Renewal for Q3: 280 per month, same desk."),),
        summary="Renewal costs 280 per month for the same desk. Replying yes keeps it.",
        evidence=(("desk-renewal.txt", "Renewal for Q3: 280 per month, same desk."),),
        decision=Choice.APPROVE,
    ),
    _Task(
        "aa11bb22",
        "Find the product launch date",
        "file-reader",
        TaskStatus.DONE,
        started_ago_s=7300,
        ended_ago_s=7280,
        reads=(_LAUNCH,),
        summary="The launch is on Friday 14 March at 10:00 at the main office.",
        details="The launch notes give the date, time and place. Attendees bring the badge.",
        evidence=(
            ("launch-notes.txt", "The launch is on Friday 14 March, 10:00 at the main office."),
        ),
    ),
    _Task(
        "cc33dd44",
        "Summarise the three vendor notes about the Q2 office move, list every date mentioned, "
        "and flag conflicts between them",
        "file-reader",
        TaskStatus.DONE,
        started_ago_s=9100,
        ended_ago_s=9060,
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
        "file-reader",
        TaskStatus.FAILED,
        started_ago_s=12000,
        ended_ago_s=11960,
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
        "file-reader",
        TaskStatus.FAILED,
        started_ago_s=20000,
        ended_ago_s=19990,
        summary="Task failed (model_error): the model did not answer in time.",
        failure_reason="model_error",
        detail="the model did not answer in time",
    ),
)


def build_demo(directory: Path, *, now: datetime | None = None) -> DemoPaths:
    """Write the demo tasks, step log and one past decision under `directory`."""
    now = now or datetime.now(UTC)
    paths = DemoPaths(
        state_dir=directory / "state",
        log_path=directory / "logs" / "steps.jsonl",
        decisions_path=directory / "data" / "decisions.jsonl",
    )
    paths.state_dir.mkdir(parents=True)
    logger = JsonlLogger(paths.log_path)
    store = DecisionStore(paths.decisions_path)
    records: list[LogRecord] = []
    for task in TASKS:
        task_id = f"{now - timedelta(seconds=task.started_ago_s):%Y%m%d-%H%M%S}-{task.suffix}"
        _write_task(paths.state_dir / task_id, task_id, task, now)
        records.extend(_records(task_id, task, now))
        if task.decision is not None:
            store.record(task_id, task_id, task.decision)
    for record in sorted(records, key=lambda r: r.timestamp):  # a real log is in time order
        logger.write(record)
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
    }
    (directory / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    if not running:
        result = render_result(task.summary, task.details or task.detail, list(task.evidence))
        (directory / "result.md").write_text(result, encoding="utf-8")


def _records(task_id: str, task: _Task, now: datetime) -> list[LogRecord]:
    """The step log a stage 1 run of this task would have written."""

    def rec(step: int, kind: StepType, status: StepStatus, inp: Any, out: Any) -> LogRecord:
        return LogRecord(
            request_id=task_id,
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
