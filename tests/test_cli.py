import io
import json
from pathlib import Path

import pytest

from hugo.cli import main
from tests.skill_fakes import write_skill

CONFIG = """
[model]
name = "fake-model"
base_url = "http://127.0.0.1:11434"
num_ctx = 4096
temperature = 0.0
think = false
connect_timeout_s = 1.0
request_timeout_s = 1.0

[limits]
max_retries = 2

[paths]
data_dir = "data"
skills_dir = "skills"
"""


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "hugo.toml"
    path.write_text(CONFIG)
    return path


def hugo(config: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--config", str(config), *args], out=out)
    return code, out.getvalue()


def test_init_creates_the_brain_and_the_mirror(tmp_path: Path, config: Path) -> None:
    code, out = hugo(config, "brain", "init")
    assert code == 0
    assert (tmp_path / "data" / "state.db").is_file()
    assert (tmp_path / "data" / "MEMORY.md").read_text().startswith("# What Hugo knows")
    assert "brain ready" in out


def test_a_stated_fact_is_logged_listed_and_mirrored(tmp_path: Path, config: Path) -> None:
    assert hugo(config, "fact", "add", "My dentist is Dr Lee.")[0] == 0
    code, listing = hugo(config, "fact", "list")
    assert code == 0
    assert "approved general  My dentist is Dr Lee." in listing
    code, log = hugo(config, "log")
    kinds = [line.split()[3:5] for line in log.splitlines()]
    assert kinds == [["run_started", "code"], ["memory_change", "zoe"], ["run_finished", "code"]]
    assert "My dentist is Dr Lee." in (tmp_path / "data" / "MEMORY.md").read_text()
    code, status = hugo(config, "brain", "status")
    assert "facts     1" in status
    assert "cli  live  done" in status


def test_refusals_exit_1_with_the_reason(config: Path, capsys: pytest.CaptureFixture[str]) -> None:
    hugo(config, "fact", "add", "A fact.")
    assert hugo(config, "fact", "approve", "1")[0] == 1
    assert "not proposed" in capsys.readouterr().err
    assert hugo(config, "fact", "add", "A fact.", "--scope", "everyone")[0] == 1
    assert "is not a scope" in capsys.readouterr().err
    assert hugo(config, "fact", "retire", "99")[0] == 1
    assert "no fact 99" in capsys.readouterr().err


def test_a_bad_config_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text(CONFIG.replace("127.0.0.1", "example.com"))
    assert hugo(bad, "brain", "status")[0] == 2
    assert "loopback" in capsys.readouterr().err


def test_recall_shows_the_gate_decision(tmp_path: Path, config: Path) -> None:
    write_skill(tmp_path / "skills", "sorter")
    hugo(config, "fact", "add", "Lee is my doctor.", "--scope", "sender:lee@clinic.example")
    code, out = hugo(config, "memory", "recall", "sorter", "--sender", "lee@clinic.example")
    assert code == 0
    trace = json.loads(out.split("\nFact:")[0])
    assert trace["needed"] is True
    assert trace["facts"] == [1]
    assert out.rstrip().endswith("Fact: Lee is my doctor.")


def test_skill_check_reports_each_file(tmp_path: Path, config: Path) -> None:
    write_skill(tmp_path / "skills", "sorter")
    (tmp_path / "skills" / "broken.md").write_text("not a skill")
    code, out = hugo(config, "skill", "check")
    assert code == 1
    assert "FAIL broken:" in out
    assert "ok   sorter v1: 2 steps, 2 NEVER rules, 3 examples" in out
    assert hugo(config, "skill", "check", "sorter")[0] == 0
    assert hugo(config, "skill", "list")[1].split() == ["broken", "sorter"]


def test_lesson_list_and_mirror_commands_work_on_an_empty_brain(config: Path) -> None:
    assert hugo(config, "lesson", "list")[1].strip() == "no lessons"
    code, out = hugo(config, "memory", "mirror")
    assert code == 0
    assert "MEMORY.md" in out


def test_log_can_show_one_run(config: Path) -> None:
    hugo(config, "fact", "add", "First.")
    hugo(config, "fact", "add", "Second.")
    _, everything = hugo(config, "log")
    first_run = everything.splitlines()[0].split()[2]
    code, out = hugo(config, "log", "--run", first_run)
    assert code == 0
    assert len(out.splitlines()) == 3
    assert {line.split()[2] for line in out.splitlines()} == {first_run}


def test_status_lists_runs_newest_first_even_within_one_second(config: Path) -> None:
    for statement in ("First.", "Second.", "Third."):
        hugo(config, "fact", "add", statement)
    _, log = hugo(config, "log")
    started = [line.split()[2] for line in log.splitlines() if " run_started " in line]
    _, status = hugo(config, "brain", "status")
    listed = [line.split()[0] for line in status.splitlines() if line.startswith("  run-")]
    assert listed == list(reversed(started))
