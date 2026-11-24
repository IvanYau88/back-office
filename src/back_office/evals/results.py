"""The results file: JSON lines, appended one record at a time.

Two record types share the file:
- `ModelRecord`: what a model is and how it was loaded (size, quantization, license, GPU share).
- `AttemptRecord`: one run of one case on one model, graded.

A run appends as it goes, so an interrupted run resumes where it stopped, and the report is
rendered from this file alone without calling any model.
"""

import json
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from back_office.evals.suites import ErrorKind, Outcome

FORMAT_VERSION = 1


class ResultsError(Exception):
    """The results file is unreadable, or does not match the cases and settings being run."""


@dataclass(frozen=True)
class ModelRecord:
    model: str
    settings: dict[str, Any]  # num_ctx, temperature, think
    ollama_version: str
    family: str
    parameter_size: str
    quantization: str
    license: str
    capabilities: list[str]
    disk_bytes: int
    loaded_bytes: int  # memory the loaded model uses, from Ollama's process listing
    vram_bytes: int  # the part of it on the GPU
    load_ms: float  # the first call, which loads the model
    skipped: str  # why the model was not evaluated, or "" when it was
    timestamp: str
    type: str = field(default="model", init=False)
    version: int = field(default=FORMAT_VERSION, init=False)

    @property
    def fully_on_gpu(self) -> bool:
        return self.loaded_bytes > 0 and self.vram_bytes >= self.loaded_bytes


@dataclass(frozen=True)
class AttemptRecord:
    model: str
    settings: dict[str, Any]
    suite: str
    case_id: str
    case_hash: str
    run: int  # 1-based
    outcome: Outcome
    error_kind: ErrorKind | None
    reasons: list[dict[str, str]]  # code and detail
    latency_ms: float
    model_calls: int
    retries: int
    prompt_tokens: int
    completion_tokens: int
    output: dict[str, Any]  # the last reply: content and tool calls
    input: dict[str, Any] | None  # messages and tool names; kept only when it did not pass
    timestamp: str
    # Which grading rules produced the outcome. Lines recorded before this field existed were
    # graded by version 1, so that is the default when reading them.
    grader_version: int = 1
    type: str = field(default="attempt", init=False)
    version: int = field(default=FORMAT_VERSION, init=False)

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.model, self.suite, self.case_id, self.run)


type Record = ModelRecord | AttemptRecord


def to_json(record: Record) -> str:
    """One compact JSON line.

    Model replies can hold an em dash. The project writes none, so that one character is stored
    as its JSON escape, which reads back as the same text.
    """
    line = json.dumps(asdict(record), ensure_ascii=False, separators=(",", ":"))
    return line.replace("\u2014", "\\u2014")


def from_json(line: str) -> Record:
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("a record is a JSON object")
    kind = data.pop("type", None)
    version = data.pop("version", None)
    if version != FORMAT_VERSION:
        raise ValueError(f"unsupported record version {version!r}")
    if kind == "model":
        return ModelRecord(**data)
    if kind == "attempt":
        data["outcome"] = Outcome(data["outcome"])
        data["error_kind"] = ErrorKind(data["error_kind"]) if data["error_kind"] else None
        return AttemptRecord(**data)
    raise ValueError(f"unknown record type {kind!r}")


def read_results(path: Path) -> list[Record]:
    """Every record in the file. A torn last line, from a run killed mid-write, is skipped."""
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ResultsError(f"cannot read {path}: {exc}") from exc
    records: list[Record] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            records.append(from_json(line))
        except (ValueError, TypeError, KeyError) as exc:
            if number == len(lines):
                break
            raise ResultsError(f"{path}:{number}: bad record: {exc}") from exc
    return records


class ResultsWriter:
    """Appends records and flushes each one to disk, so a crash loses at most one attempt."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        _drop_torn_tail(path)

    def write(self, record: Record) -> None:
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(to_json(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def write_all(self, records: Iterable[Record]) -> None:
        for record in records:
            self.write(record)


def _drop_torn_tail(path: Path) -> None:
    """Cut a partial last line so the next append starts on a fresh line."""
    if not path.exists():
        return
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        path.write_bytes(data[: data.rfind(b"\n") + 1])
