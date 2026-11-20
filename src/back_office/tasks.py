"""Task records: state/<id>/meta.json and state/<id>/result.md."""

import json
import os
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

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


@dataclass(frozen=True)
class TaskRecord:
    id: str
    directory: Path

    @property
    def meta_path(self) -> Path:
        return self.directory / "meta.json"

    @property
    def result_path(self) -> Path:
        return self.directory / "result.md"


class TaskStore:
    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir

    def create(self, model: str, agent: str = "minion", title: str = "") -> TaskRecord:
        while True:
            task_id = new_task_id()
            directory = self._state_dir / task_id
            try:
                directory.mkdir(parents=True)
            except FileExistsError:
                continue
            break
        record = TaskRecord(task_id, directory)
        now = now_iso()
        self._write_meta(
            record,
            {
                "id": task_id,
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
