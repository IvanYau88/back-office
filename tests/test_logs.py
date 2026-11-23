import json
from pathlib import Path

from back_office.logs import JsonlLogger, LogRecord, StepStatus, StepType

FIELDS = {
    "request_id",
    "task_id",
    "timestamp",
    "agent",
    "model",
    "step",
    "step_type",
    "input",
    "output",
    "duration_ms",
    "status",
}


def record(n: int = 1) -> LogRecord:
    return LogRecord(
        request_id="r1",
        task_id="t1",
        timestamp="2026-01-01T00:00:00.000+00:00",
        agent="subagent",
        model="m",
        step=n,
        step_type=StepType.TOOL_CALL,
        input={"name": "read_text_file", "arguments": {"path": "é.txt"}},
        output={"content": "naïve"},
        duration_ms=1.5,
        status=StepStatus.OK,
    )


def test_one_json_object_per_line_with_all_fields(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "steps.jsonl"
    logger = JsonlLogger(path)
    logger.write(record(1))
    logger.write(record(2))
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        assert set(json.loads(line)) == FIELDS


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "steps.jsonl"
    JsonlLogger(path).write(record())
    assert LogRecord.from_json(path.read_text(encoding="utf-8")) == record()


def test_multiline_content_stays_on_one_line(tmp_path: Path) -> None:
    path = tmp_path / "steps.jsonl"
    rec = record()
    rec = LogRecord(**{**rec.__dict__, "output": "line one\nline two"})
    JsonlLogger(path).write(rec)
    assert len(path.read_text().splitlines()) == 1


def test_enums_serialise_as_plain_strings(tmp_path: Path) -> None:
    path = tmp_path / "steps.jsonl"
    JsonlLogger(path).write(record())
    data = json.loads(path.read_text())
    assert data["step_type"] == "tool_call"
    assert data["status"] == "ok"
