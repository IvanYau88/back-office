"""Task records: state/<id>/meta.json and state/<id>/result.md."""

import json
import os
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeGuard

from back_office.brief import Brief
from back_office.logs import now_iso

MAX_SUMMARY_WORDS = 100
MAX_TITLE_CHARS = 120
EVIDENCE_HEADING = "## Evidence"


class TaskStatus(StrEnum):
    RUNNING = "running"
    NEEDS_YOU = "needs_you"  # waiting for the captain; set by the triage stage, not by stage 1
    DONE = "done"
    FAILED = "failed"


class SummaryTooLongError(ValueError):
    """The summary is over the word cap."""


def count_words(text: str) -> int:
    return len(text.split())


def truncate_words(text: str, limit: int) -> str:
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit]) + " ..."


def new_task_id() -> str:
    """Sortable and unique: UTC timestamp plus 8 random hex characters.

    `TaskStore.create` also claims the folder atomically, so a collision cannot be reused.
    """
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(4)}"


def new_request_id() -> str:
    """One per request, never the task id: a request may own several subagent tasks."""
    return f"req-{secrets.token_hex(8)}"


def render_result(summary: str, details: str, evidence: list[tuple[str, str]]) -> str:
    """Build result.md. The summary comes first and is capped in code."""
    summary = one_line(summary)
    if not summary:
        raise ValueError("summary must not be empty")
    words = count_words(summary)
    if words > MAX_SUMMARY_WORDS:
        raise SummaryTooLongError(f"summary has {words} words, the cap is {MAX_SUMMARY_WORDS}")
    lines = [summary, "", "## Details", "", details.strip() or "(none)", "", EVIDENCE_HEADING, ""]
    if evidence:
        for source, quote in evidence:
            lines.append(f"- `{source}`: {one_line(quote)}")
    else:
        lines.append("(none)")
    return "\n".join(lines) + "\n"


def read_summary(result_md: str) -> str:
    """The summary is everything before the first '## ' heading."""
    return result_md.split("\n## ", 1)[0].strip()


def one_line(text: str) -> str:
    return " ".join(text.split())


def make_title(text: str) -> str:
    """A short single-line title for the board, cut at MAX_TITLE_CHARS."""
    title = one_line(text)
    return title if len(title) <= MAX_TITLE_CHARS else title[: MAX_TITLE_CHARS - 3].rstrip() + "..."


@dataclass(frozen=True)
class ParsedResult:
    """What `render_result` wrote, read back. `evidence` is (source, quote) pairs.

    A line in the evidence section that does not have the rendered shape keeps its whole text as
    the quote and has no source, so nothing in a damaged file is hidden.
    """

    summary: str
    details: str
    evidence: tuple[tuple[str | None, str], ...]


_DETAILS_HEADING = "## Details"
_EVIDENCE_LINE = re.compile(r"^- `(?P<source>[^`]+)`: (?P<quote>.*)$")


def parse_result(result_md: str) -> ParsedResult:
    """The inverse of `render_result`. Never raises: a damaged file yields what could be read.

    Details are model text and may mention the evidence heading, so the code-written evidence
    section is the one after the last heading line.
    """
    summary = read_summary(result_md)
    _, sep, rest = result_md.partition("\n## ")
    body = sep.lstrip() + rest  # everything from the first heading on
    head, found, tail = f"\n{body}".rpartition(f"\n{EVIDENCE_HEADING}\n")
    if not found:
        head, tail = body, ""
    details = head.strip().removeprefix(_DETAILS_HEADING).strip()
    evidence: list[tuple[str | None, str]] = []
    for line in tail.splitlines():
        if not line.strip() or line.strip() == "(none)":
            continue
        match = _EVIDENCE_LINE.match(line)
        evidence.append((match["source"], match["quote"]) if match else (None, line.strip()))
    return ParsedResult(summary, "" if details == "(none)" else details, tuple(evidence))


class BriefAuthor(StrEnum):
    """Who wrote a task's brief. Stored with the brief when the task is created."""

    CAPTAIN = "captain"  # a brief file run with `back-office run`
    LEAD = "lead"  # handed out by the lead (a later stage)


@dataclass(frozen=True)
class ToolAccess:
    """One tool a brief allowed, with its read-only flag from the registry at creation time."""

    name: str
    read_only: bool


@dataclass(frozen=True)
class StoredBrief:
    """The brief as `meta.json` keeps it, read back. Older records have none."""

    goal: str
    ids: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    done_criteria: str
    written_by: BriefAuthor
    tools: tuple[ToolAccess, ...]


def brief_fields(
    brief: Brief, written_by: BriefAuthor, tools: Sequence[ToolAccess]
) -> dict[str, Any]:
    """The `brief` and `tools` fields of `meta.json`. `tools` must match the brief's tools."""
    if tuple(t.name for t in tools) != brief.allowed_tools:
        raise ValueError("tools must list exactly the brief's allowed tools, in order")
    return {
        "brief": {
            "goal": brief.goal,
            "ids": list(brief.ids),
            "allowed_tools": list(brief.allowed_tools),
            "done_criteria": brief.done_criteria,
            "written_by": written_by.value,
        },
        "tools": [{"name": t.name, "read_only": t.read_only} for t in tools],
    }


def read_stored_brief(meta: Any) -> StoredBrief | None:
    """The brief stored in a `meta.json` object, or None when it is missing or damaged."""
    try:
        return _parse_stored_brief(meta)
    except ValueError:
        return None


def _parse_stored_brief(meta: Any) -> StoredBrief:
    raw = meta.get("brief") if isinstance(meta, dict) else None
    raw_tools = meta.get("tools") if isinstance(meta, dict) else None
    if not isinstance(raw, dict) or not isinstance(raw_tools, list):
        raise ValueError("no stored brief")
    goal, criteria, author = raw.get("goal"), raw.get("done_criteria"), raw.get("written_by")
    ids, allowed = raw.get("ids"), raw.get("allowed_tools")
    if not (isinstance(goal, str) and isinstance(criteria, str) and isinstance(author, str)):
        raise ValueError("a brief text field has the wrong type")
    if not (_all_strings(ids) and _all_strings(allowed)):
        raise ValueError("brief ids and allowed_tools must be lists of text")
    tools = tuple(_tool_access(item) for item in raw_tools)
    return StoredBrief(goal, tuple(ids), tuple(allowed), criteria, BriefAuthor(author), tools)


def _tool_access(item: Any) -> ToolAccess:
    name = item.get("name") if isinstance(item, dict) else None
    read_only = item.get("read_only") if isinstance(item, dict) else None
    if not isinstance(name, str) or not isinstance(read_only, bool):
        raise ValueError("a stored tool needs a name and a read_only flag")
    return ToolAccess(name, read_only)


def _all_strings(value: Any) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


@dataclass(frozen=True)
class TaskRecord:
    id: str
    directory: Path
    request_id: str = ""

    @property
    def meta_path(self) -> Path:
        return self.directory / "meta.json"

    @property
    def result_path(self) -> Path:
        return self.directory / "result.md"


class TaskStore:
    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir

    def create(
        self,
        model: str,
        agent: str = "subagent",
        title: str = "",
        *,
        brief: Brief | None = None,
        brief_by: BriefAuthor = BriefAuthor.CAPTAIN,
        tools: Sequence[ToolAccess] = (),
        request_id: str | None = None,
    ) -> TaskRecord:
        """Claim a task folder and write its running `meta.json`.

        With a brief, the record keeps it in full, who wrote it, and the tools it allowed with
        their read-only flags, so the admin page can show them without importing the registry.
        `request_id` names the request this task belongs to; several tasks may share one.
        Without it the task gets a request id of its own, never its task id.
        """
        stored = brief_fields(brief, brief_by, tools) if brief is not None else {}
        while True:
            task_id = new_task_id()
            directory = self._state_dir / task_id
            try:
                directory.mkdir(parents=True)
            except FileExistsError:
                continue
            break
        request_id = request_id or new_request_id()
        record = TaskRecord(task_id, directory, request_id)
        now = now_iso()
        self._write_meta(
            record,
            {
                "id": task_id,
                "request_id": request_id,
                "agent": agent,
                "title": make_title(title),
                "status": TaskStatus.RUNNING,
                "model": model,
                "created_at": now,
                "finished_at": None,
                "terminal_state": None,
                "failure_reason": None,
                "steps": 0,
                "tokens_used": 0,
                **stored,
            },
        )
        return record

    def finish(
        self,
        record: TaskRecord,
        *,
        status: TaskStatus,
        result_md: str,
        terminal_state: str,
        failure_reason: str | None,
        steps: int,
        tokens_used: int,
    ) -> None:
        # Write result.md first so a task never reads as finished without its result.
        _atomic_write(record.result_path, result_md)
        meta = self.read_meta(record)
        meta.update(
            status=status,
            finished_at=now_iso(),
            terminal_state=terminal_state,
            failure_reason=failure_reason,
            steps=steps,
            tokens_used=tokens_used,
        )
        self._write_meta(record, meta)

    def read_meta(self, record: TaskRecord) -> dict[str, Any]:
        meta: dict[str, Any] = json.loads(record.meta_path.read_text(encoding="utf-8"))
        return meta

    def _write_meta(self, record: TaskRecord, meta: dict[str, Any]) -> None:
        _atomic_write(record.meta_path, json.dumps(meta, indent=2) + "\n")


def _atomic_write(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)
