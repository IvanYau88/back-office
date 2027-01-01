"""What goes to CareerOps and what comes back, as code sees it.

`for_careerops` decides, from what the owner typed, whether it is for CareerOps. `message` is
those words exactly, then a fixed note that asks for one last line in a fixed form. `answer`
finds the reply to one request in the chat. The reply's text is shown to the owner and nothing
else reads it; only the last line, checked here field by field, can reach the Jobs board.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.jobsearch.store import (
    BOARD_STAGES,
    MAX_COMPANY,
    MAX_ROLE,
    JobsError,
    check_text,
)

MAX_JOBS = 50
MAX_TEXT = 20_000

_BEFORE = r"(?:(?:hey|hi|ok|okay|hugo|please|now|(?:can|could|would|will) you)[\s,]+)*"
_NAMED = re.compile(r"\bcareer[\s-]?ops\b", re.IGNORECASE)
_WINDOW = re.compile(
    _BEFORE + r"(?:open|launch|close|click|press|go to|switch to)\b", re.IGNORECASE
)
_FOR_IT = re.compile(
    _BEFORE + r"(?:(?:write|draft|compose)\b.*\b(?:recruiter|hiring manager)"
    r"|(?:find|search|look|scan|check)\b.*\bnew[\s-]grad)\b",
    re.IGNORECASE,
)

_NOTE = """

---
Sent from Hugo, the assistant on my PC. Request {request}.
Answer in plain text, without Markdown. Because of this request, do not send a message to \
anyone and do not submit an application: drafts are for me to send.
End your final answer with one last line in exactly this form:
HUGO-REPORT {request} {{"jobs": [{{"company": "...", "role": "...", "stage": "..."}}]}}
In it, list each job this request added to your tracker or moved to another stage, or an empty \
list when there is none. If I ask you to bring my board up to date, list every job you track.
stage is one of: lead (found, I have not applied), applied, screening, interviewing, offer, \
rejected, withdrawn, closed."""


@dataclass(frozen=True)
class ReportedJob:
    company: str
    role: str
    stage: str


@dataclass(frozen=True)
class Reply:
    text: str
    jobs: list[ReportedJob] | None  # None when the last line is missing or failed a check
    at: str = ""  # without the last line only: when it was said, as more may still follow


def for_careerops(text: str) -> bool:
    """Whether typed words are for CareerOps: they name it, ask for a message to a recruiter,
    or ask to look for new grad jobs. Opening it is a task for the PC."""
    line = text.strip()
    if _WINDOW.match(line):
        return False
    return _NAMED.search(line) is not None or _FOR_IT.match(line) is not None


def message(typed: str, request: str) -> str:
    return typed + _NOTE.format(request=request)


def delivered(entries: Sequence[Mapping[str, Any]], request: str) -> bool:
    return _asked_at(entries, request) is not None


def answer(entries: Sequence[Mapping[str, Any]], request: str) -> Reply | None:
    """The finished reply to `request`, or None while there is none. It is the last finished
    text that carries the request's own last line; failing that, the last finished text
    before the owner's next message."""
    asked = _asked_at(entries, request)
    if asked is None:
        return None
    line = re.compile(rf"^\W*HUGO-REPORT {re.escape(request)}\b(?P<report>.*)$", re.MULTILINE)
    plain: Reply | None = None
    open_turn = True
    for entry in entries[asked + 1 :]:
        if entry.get("isSidechain") or entry.get("isMeta"):
            continue
        if entry.get("type") == "user" and _typed(entry):
            open_turn = False
        text = _finished_text(entry)
        if not text:
            continue
        found = line.search(text)
        if found is not None:
            shown = (text[: found.start()] + text[found.end() :]).strip()
            return Reply(shown[:MAX_TEXT], _jobs(found["report"]))
        if open_turn:
            plain = Reply(text.strip()[:MAX_TEXT], None, str(entry.get("timestamp", "")))
    return plain


def _asked_at(entries: Sequence[Mapping[str, Any]], request: str) -> int | None:
    mark = f"Request {request}."
    return next(
        (n for n, e in enumerate(entries) if e.get("type") == "user" and mark in _typed(e)), None
    )


def _blocks(entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    said = entry.get("message")
    content = said.get("content") if isinstance(said, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _typed(entry: Mapping[str, Any]) -> str:
    return "\n".join(str(b.get("text", "")) for b in _blocks(entry) if b.get("type") == "text")


def _finished_text(entry: Mapping[str, Any]) -> str:
    if entry.get("type") != "assistant" or entry["message"].get("stop_reason") != "end_turn":
        return ""
    return _typed(entry)


def _jobs(report: str) -> list[ReportedJob] | None:
    """The reported jobs, all of them checked, or None if anything is not as asked."""
    try:
        raw = json.loads(report.strip().strip("`"))
        if not isinstance(raw, dict) or set(raw) != {"jobs"}:
            return None
        listed = raw["jobs"]
        if not isinstance(listed, list) or len(listed) > MAX_JOBS:
            return None
        return [_job(item) for item in listed]
    except ValueError, TypeError, JobsError:
        return None


def _job(item: Any) -> ReportedJob:
    if not isinstance(item, dict) or set(item) != {"company", "role", "stage"}:
        raise ValueError("not a job")
    if not all(isinstance(v, str) for v in item.values()) or item["stage"] not in BOARD_STAGES:
        raise ValueError("not a job")
    return ReportedJob(
        check_text(item["company"], MAX_COMPANY, "a company"),
        check_text(item["role"], MAX_ROLE, "a role", empty_ok=True),
        item["stage"],
    )


__all__ = ["Reply", "ReportedJob", "answer", "delivered", "for_careerops", "message"]
