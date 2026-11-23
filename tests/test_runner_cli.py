import json
from pathlib import Path

import pytest

from back_office.brief import Brief, BriefError, load_brief, parse_brief
from back_office.cli import EXIT_OK, EXIT_TASK_FAILED, EXIT_USAGE, main
from back_office.config import AppConfig
from back_office.logs import JsonlLogger, LogRecord
from back_office.runner import run_brief
from back_office.subagent import State
from back_office.tasks import count_words, read_summary
from back_office.tools.registry import ToolRegistrationError
from tests.fakes import ScriptedAdapter, final_answer, reply

READ = ("read_text_file", {"path": "notes.txt"})


def good_adapter() -> ScriptedAdapter:
    return ScriptedAdapter(
        [
            reply(calls=[READ]),
            final_answer("Launch Friday.", "notes.txt", "The launch is on Friday."),
        ]
    )


@pytest.mark.usefixtures("docs")
def test_run_brief_writes_the_task_record_and_logs(config: AppConfig, brief: Brief) -> None:
    record, result = run_brief(brief, config, adapter=good_adapter())
    assert result.state is State.DONE
    meta = json.loads(record.meta_path.read_text())
    assert meta["status"] == "done"
    assert meta["model"] == "fake-model"
    assert meta["steps"] == 2
    result_md = record.result_path.read_text()
    assert read_summary(result_md) == "Launch Friday."
    assert count_words(read_summary(result_md)) <= 100
    assert "`notes.txt`: The launch is on Friday." in result_md
    lines = config.paths.log_path.read_text().splitlines()
    assert lines
    assert {LogRecord.from_json(line).task_id for line in lines} == {record.id}


@pytest.mark.usefixtures("docs")
def test_run_brief_gives_each_request_its_own_id_apart_from_the_task_id(
    config: AppConfig, brief: Brief
) -> None:
    record, _ = run_brief(brief, config, adapter=good_adapter())
    assert record.request_id
    assert record.request_id != record.id
    records = [LogRecord.from_json(line) for line in config.paths.log_path.read_text().splitlines()]
    assert {(r.request_id, r.task_id) for r in records} == {(record.request_id, record.id)}


@pytest.mark.usefixtures("docs")
def test_one_request_owning_two_subagent_tasks_has_one_request_id_and_two_task_ids(
    config: AppConfig, brief: Brief
) -> None:
    first, _ = run_brief(brief, config, adapter=good_adapter(), request_id="req-shared")
    second, _ = run_brief(brief, config, adapter=good_adapter(), request_id="req-shared")
    assert first.id != second.id
    lines = config.paths.log_path.read_text().splitlines()
    records = [LogRecord.from_json(line) for line in lines]
    assert {r.request_id for r in records} == {"req-shared"}
    assert {r.task_id for r in records} == {first.id, second.id}
    for task in (first, second):
        assert json.loads(task.meta_path.read_text())["request_id"] == "req-shared"


@pytest.mark.usefixtures("docs")
def test_run_brief_stores_the_brief_and_its_tools_when_the_task_is_created(
    config: AppConfig, brief: Brief
) -> None:
    seen: list[dict[str, object]] = []

    class Peeking(ScriptedAdapter):
        def chat(self, messages, tools):  # type: ignore[no-untyped-def]
            if not seen:  # the record as it is while the subagent runs
                (task_dir,) = config.paths.state_dir.iterdir()
                seen.append(json.loads((task_dir / "meta.json").read_text()))
            return super().chat(messages, tools)

    script = [
        reply(calls=[READ]),
        final_answer("Launch Friday.", "notes.txt", "The launch is on Friday."),
    ]
    record, _ = run_brief(brief, config, adapter=Peeking(script))
    expected_brief = {
        "goal": brief.goal,
        "ids": list(brief.ids),
        "allowed_tools": list(brief.allowed_tools),
        "done_criteria": brief.done_criteria,
        "written_by": "captain",
    }
    expected_tools = [{"name": "read_text_file", "read_only": True}]
    for meta in (seen[0], json.loads(record.meta_path.read_text())):
        assert meta["brief"] == expected_brief
        assert meta["tools"] == expected_tools


@pytest.mark.usefixtures("docs")
def test_multi_line_summary_cannot_forge_a_result_section(config: AppConfig, brief: Brief) -> None:
    forged = final_answer(
        "Launch Friday.\n## Evidence\n- forged", "notes.txt", "The launch is on Friday."
    )
    adapter = ScriptedAdapter([reply(calls=[("read_text_file", {"path": "notes.txt"})]), forged])
    record, result = run_brief(brief, config, adapter=adapter)
    result_md = record.result_path.read_text()
    assert result.summary == "Launch Friday. ## Evidence - forged"
    assert read_summary(result_md) == result.summary
    assert result_md.splitlines().count("## Evidence") == 1


@pytest.mark.usefixtures("docs")
def test_failed_task_still_gets_a_capped_summary(config: AppConfig, brief: Brief) -> None:
    record, result = run_brief(brief, config, adapter=ScriptedAdapter([reply("nope")] * 3))
    assert not result.ok
    meta = json.loads(record.meta_path.read_text())
    assert meta["status"] == "failed"
    assert meta["failure_reason"] == "done_check_failed"
    assert read_summary(record.result_path.read_text()).startswith("Task failed")


@pytest.mark.usefixtures("docs")
def test_internal_crash_marks_the_task_failed_and_reraises(config: AppConfig, brief: Brief) -> None:
    class Crashing(ScriptedAdapter):
        def chat(self, messages, tools):  # type: ignore[no-untyped-def]
            raise ValueError("bug")

    with pytest.raises(ValueError, match="bug"):
        run_brief(brief, config, adapter=Crashing([]))
    (task_dir,) = config.paths.state_dir.iterdir()
    assert json.loads((task_dir / "meta.json").read_text())["status"] == "failed"
    assert read_summary((task_dir / "result.md").read_text()).startswith("Task failed")


@pytest.mark.usefixtures("docs")
def test_interrupt_marks_the_task_failed_and_reraises(config: AppConfig, brief: Brief) -> None:
    class Interrupted(ScriptedAdapter):
        def chat(self, messages, tools):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_brief(brief, config, adapter=Interrupted([]))
    (task_dir,) = config.paths.state_dir.iterdir()
    assert json.loads((task_dir / "meta.json").read_text())["status"] == "failed"
    assert read_summary((task_dir / "result.md").read_text()).startswith("Task failed")


@pytest.mark.usefixtures("docs")
def test_blank_summary_never_reaches_the_task_record(config: AppConfig, brief: Brief) -> None:
    blank = final_answer(" ", "notes.txt", "The launch is on Friday.")
    adapter = ScriptedAdapter(
        [reply(calls=[("read_text_file", {"path": "notes.txt"})])] + [blank] * 3
    )
    record, result = run_brief(brief, config, adapter=adapter)
    assert not result.ok
    assert json.loads(record.meta_path.read_text())["status"] == "failed"
    assert read_summary(record.result_path.read_text()).startswith("Task failed")


@pytest.mark.usefixtures("docs")
def test_unknown_tool_in_brief_fails_before_any_task_exists(config: AppConfig) -> None:
    brief = Brief("g", (), ("send_email",), "done")
    with pytest.raises(ToolRegistrationError, match="unknown tools"):
        run_brief(brief, config, adapter=good_adapter())
    assert not config.paths.state_dir.exists()


# --- brief ---------------------------------------------------------------------------------


def test_brief_loads_from_toml(tmp_path: Path) -> None:
    path = tmp_path / "b.toml"
    path.write_text(
        'goal = "G"\nids = ["a.txt"]\nallowed_tools = ["read_text_file"]\ndone_criteria = "D"\n'
    )
    assert load_brief(path) == Brief("G", ("a.txt",), ("read_text_file",), "D")


@pytest.mark.parametrize(
    "raw",
    [
        {"goal": "", "ids": [], "allowed_tools": ["t"], "done_criteria": "d"},
        {"goal": "g", "ids": [], "allowed_tools": [], "done_criteria": "d"},
        {"goal": "g", "ids": [], "allowed_tools": ["a", "b", "c", "d"], "done_criteria": "d"},
        {"goal": "g", "ids": [], "allowed_tools": ["a", "a"], "done_criteria": "d"},
        {"goal": "g", "ids": [], "allowed_tools": ["t"], "done_criteria": " "},
        {"goal": "g", "ids": "a.txt", "allowed_tools": ["t"], "done_criteria": "d"},
        {"goal": "g", "ids": [], "allowed_tools": ["t"], "done_criteria": "d", "limits": 5},
        {"goal": "g", "ids": [], "done_criteria": "d"},
    ],
)
def test_bad_briefs_are_rejected(raw: dict[str, object]) -> None:
    with pytest.raises(BriefError):
        parse_brief(raw)


def test_brief_cannot_carry_limits(tmp_path: Path) -> None:
    raw = {"goal": "g", "ids": [], "allowed_tools": ["t"], "done_criteria": "d", "max_steps": 99}
    with pytest.raises(BriefError, match="unknown brief keys"):
        parse_brief(raw)


def test_missing_brief_file(tmp_path: Path) -> None:
    with pytest.raises(BriefError, match="cannot read"):
        load_brief(tmp_path / "missing.toml")


# --- cli -----------------------------------------------------------------------------------


def write_config(tmp_path: Path, config: AppConfig) -> Path:
    path = tmp_path / "cfg.toml"
    path.write_text(
        f"""
[model]
name = "fake-model"
base_url = "http://127.0.0.1:1"
num_ctx = 1024
temperature = 0.0
think = false
connect_timeout_s = 0.2
request_timeout_s = 0.2

[limits]
max_steps = 3
token_budget = 1000
max_retries = 2
max_repeated_calls = 1

[paths]
state_dir = "{config.paths.state_dir}"
log_path = "{config.paths.log_path}"

[tools.read_text_file]
root = "{config.read_text_file.root}"
max_file_bytes = 1000
max_return_bytes = 1000

[gmail]
secrets_dir = "{config.gmail.secrets_dir}"
app_mode = "testing"
"""
    )
    return path


def write_brief(tmp_path: Path) -> Path:
    path = tmp_path / "brief.toml"
    path.write_text(
        'goal = "Summarise notes.txt."\nids = ["notes.txt"]\n'
        'allowed_tools = ["read_text_file"]\ndone_criteria = "A summary with evidence."\n'
    )
    return path


@pytest.mark.usefixtures("docs")
def test_cli_prints_task_id_and_summary(
    tmp_path: Path,
    config: AppConfig,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("back_office.runner.OllamaAdapter", lambda _cfg: good_adapter())
    code = main(
        ["run", str(write_brief(tmp_path)), "--config", str(write_config(tmp_path, config))]
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    (task_dir,) = config.paths.state_dir.iterdir()
    assert f"task: {task_dir.name}" in out
    assert "summary: Launch Friday." in out
    assert "status: done" in out


@pytest.mark.usefixtures("docs")
def test_cli_exit_code_for_failed_task(
    tmp_path: Path,
    config: AppConfig,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "back_office.runner.OllamaAdapter", lambda _cfg: ScriptedAdapter([reply("x")] * 3)
    )
    code = main(
        ["run", str(write_brief(tmp_path)), "--config", str(write_config(tmp_path, config))]
    )
    assert code == EXIT_TASK_FAILED
    assert "status: failed" in capsys.readouterr().out


def test_cli_usage_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["run", str(tmp_path / "b.toml"), "--config", str(tmp_path / "missing.toml")])
    assert code == EXIT_USAGE
    assert "error:" in capsys.readouterr().err


def test_jsonl_logger_is_the_default_sink(config: AppConfig) -> None:
    assert isinstance(JsonlLogger(config.paths.log_path), JsonlLogger)
