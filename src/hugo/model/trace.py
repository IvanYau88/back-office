"""One trace file per run, `data/traces/<run id>.jsonl`, with one line per model decision.

A trace line holds what Hugo needs to explain or replay a decision: the input as the model
saw it (each string cut to `MAX_TRACE_STRING` characters, so a whole email body never lands
here), the memory ids the retrieval gate allowed, every attempt with its answer, the checks
that failed, token counts and timings, and the final status. The model's thinking is stored
as a length only.

Traces live in the gitignored `data/` folder, readable by their owner only.
"""

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

MAX_TRACE_STRING = 2_000


class TraceWriter:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def path_for(self, run_id: str) -> Path:
        return self._directory / f"{run_id}.jsonl"

    def write(self, run_id: str, record: Mapping[str, Any]) -> Path:
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.path_for(run_id)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
            stream.write(line)
        return path


def read_trace(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
