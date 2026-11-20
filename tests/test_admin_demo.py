"""Demo mode: made-up data in a temporary folder, never in the real state, logs or data."""

import argparse
import json
import os
import select
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from back_office.admin.decisions import DecisionStore
from back_office.admin.demo import DEMO_LIMITS, DEMO_MAX_STEPS, build_demo
from back_office.admin.launch import AdminUsageError, admin_server
from back_office.admin.service import COLUMNS, AdminService
from back_office.cli import main
from back_office.logs import LogRecord
from back_office.tasks import TaskStatus
from tests.admin_world import Client

# SIGHUP is what a closed terminal sends. Windows does not have it.
STOP_SIGNALS = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]


def tree(root: Path) -> dict[str, bytes | None]:
    """Every path under `root` with its bytes (None for a folder)."""
    return {
        str(p.relative_to(root)): None if p.is_dir() else p.read_bytes()
        for p in sorted(root.rglob("*"))
    }


def demo_args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {"demo": True, "config": None, "port": 0}
    return argparse.Namespace(**{**values, **overrides})


def test_the_fixture_covers_all_four_columns_and_a_running_subagent(tmp_path: Path) -> None:
    paths = build_demo(tmp_path)
    statuses = {
        json.loads((d / "meta.json").read_text()).get("status")
        for d in paths.state_dir.iterdir()
        if (d / "meta.json").read_text().startswith("{\n")
    }
    assert statuses == {status.value for _, _, status in COLUMNS}
    assert TaskStatus.NEEDS_YOU.value in statuses
    assert TaskStatus.RUNNING.value in statuses


def test_the_demo_log_has_the_shape_stage_one_writes(tmp_path: Path) -> None:
    paths = build_demo(tmp_path)
    lines = paths.log_path.read_text().splitlines()
    readable = 0
    for line in lines:
        try:
            LogRecord.from_json(line)
        except ValueError, KeyError:
            continue
        readable += 1
    assert readable == len(lines) - 1  # all but the deliberately broken line
    assert DEMO_MAX_STEPS >= 3


def test_the_demo_shows_how_damaged_records_look(tmp_path: Path) -> None:
    paths = build_demo(tmp_path / "demo")
    service = AdminService(
        state_dir=paths.state_dir,
        log_path=paths.log_path,
        limits=DEMO_LIMITS,
        decisions=DecisionStore(paths.decisions_path),
        lead_name="Hugo",
        subagent_model="demo-model",
        chat_path=paths.chat_path,
        demo=True,
    )
    overview = service.overview()
    assert overview["demo"] is True
    assert len(overview["unreadable_tasks"]) == 1
    assert overview["unreadable_log_lines"] == 1
    assert len(overview["subagents"]) >= 1
    assert overview["needs_you_count"] >= 1
    assert all(c["total"] >= 1 for c in overview["columns"])


def test_a_demo_session_leaves_the_real_folders_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "project"
    for folder in ("state/20260101-100000-real0001", "logs", "data"):
        (real / folder).mkdir(parents=True)
    (real / "state/20260101-100000-real0001/meta.json").write_text('{"status": "done"}')
    (real / "logs/steps.jsonl").write_text("real log line\n")
    (real / "data/decisions.jsonl").write_text("real decision line\n")
    (real / "back-office.toml").write_text("not read in demo mode")
    monkeypatch.chdir(real)
    before = tree(real)

    with admin_server(demo_args()) as (server, lines):
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        client = Client(server)
        overview = client.get("/api/overview").json()
        assert overview["demo"] is True
        waiting = next(c for c in overview["columns"] if c["key"] == "needs_you")["cards"]
        undecided = next(card for card in waiting if card["decision"] is None)
        reply = client.post(
            f"/api/tasks/{undecided['id']}/decision",
            {"choice": "reject", "request_id": undecided["request_id"]},
        )
        assert reply.status == 201
        assert any("demo" in line for line in lines)
        demo_root = server.service._state_dir.parent
        assert real not in demo_root.parents
        assert (demo_root / "data" / "decisions.jsonl").exists()
        server.shutdown()
        thread.join(timeout=5)

    assert tree(real) == before
    assert not demo_root.exists()  # the temporary folder is removed on exit


def test_demo_mode_refuses_to_mix_with_a_real_config(tmp_path: Path) -> None:
    args = demo_args(config=tmp_path / "c.toml")
    with pytest.raises(AdminUsageError, match="--demo"), admin_server(args):
        pass


def test_the_command_reports_a_demo_misuse_with_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["admin", "--demo", "--config", str(tmp_path / "c.toml")])
    assert code == 2
    assert "--demo" in capsys.readouterr().err


def test_the_command_reports_a_missing_config_with_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["admin", "--config", str(tmp_path / "nope.toml")]) == 2
    assert "cannot read config" in capsys.readouterr().err


def test_a_real_session_reads_the_configured_folders_and_records_next_to_the_config(
    tmp_path: Path,
) -> None:
    (tmp_path / "back-office.toml").write_text(
        (Path(__file__).parent.parent / "back-office.toml").read_text(), encoding="utf-8"
    )
    with admin_server(demo_args(demo=False, config=tmp_path / "back-office.toml")) as (
        server,
        lines,
    ):
        assert server.service.overview()["lead_name"] == "Hugo"
        assert server.service.overview()["demo"] is False
        assert str(tmp_path / "data" / "decisions.jsonl") in "\n".join(lines)
    assert not (tmp_path / "data").exists()  # nothing is written until a decision is made


def test_the_demo_log_is_in_time_order_like_a_real_one(tmp_path: Path) -> None:
    paths = build_demo(tmp_path)
    stamps = []
    for line in paths.log_path.read_text().splitlines():
        try:
            stamps.append(LogRecord.from_json(line).timestamp)
        except ValueError, KeyError:
            continue
    assert stamps == sorted(stamps)


@pytest.mark.parametrize("stop_signal", STOP_SIGNALS, ids=lambda s: s.name)
def test_stopping_the_demo_with_a_signal_removes_its_temporary_folder(
    tmp_path: Path, stop_signal: signal.Signals
) -> None:
    """Direct stop signals must clean up like Ctrl-C."""
    process = subprocess.Popen(
        [sys.executable, "-m", "back_office", "admin", "--demo", "--port", "0"],
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().startswith("admin page: http://127.0.0.1:")
        (demo_root,) = tmp_path.glob("back-office-demo-*")
        assert (demo_root / "state").is_dir()

        process.send_signal(stop_signal)
        _, errors = process.communicate(timeout=10)
    finally:
        process.kill()
        process.wait()

    assert process.returncode == 0, errors
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="requires a controlling pseudo-terminal")
def test_closing_the_demo_terminal_cleans_up_and_exits_successfully(tmp_path: Path) -> None:
    master, slave = os.openpty()
    with os.fdopen(master, "rb", buffering=0) as terminal, os.fdopen(slave, "wb") as output:
        # Acquire the slave as the child's controlling terminal before starting the CLI.
        start = (
            "import fcntl, os, sys, termios\n"
            "os.setsid()\n"
            "fcntl.ioctl(1, termios.TIOCSCTTY, 0)\n"
            "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", start, "-m", "back_office", "admin", "--demo", "--port", "0"],
            cwd=tmp_path,
            env={**os.environ, "TMPDIR": str(tmp_path)},
            stdin=output,
            stdout=output,
            stderr=subprocess.PIPE,
        ) as process:
            output.close()
            try:
                startup = b""
                while startup.count(b"\n") < 2:
                    assert select.select([terminal], [], [], 10)[0], "demo startup timed out"
                    chunk = terminal.read(4096)
                    assert chunk, "demo exited before startup"
                    startup += chunk
                assert startup.startswith(b"admin page: http://127.0.0.1:")
                (demo_root,) = tmp_path.glob("back-office-demo-*")
                assert (demo_root / "state").is_dir()

                terminal.close()
                _, errors = process.communicate(timeout=10)
            finally:
                process.kill()

    assert list(tmp_path.iterdir()) == []
    assert process.returncode == 0, errors.decode()


def test_the_demo_fills_every_screen(tmp_path: Path) -> None:
    paths = build_demo(tmp_path / "demo")
    service = AdminService(
        state_dir=paths.state_dir,
        log_path=paths.log_path,
        limits=DEMO_LIMITS,
        decisions=DecisionStore(paths.decisions_path),
        lead_name="Hugo",
        subagent_model="demo-model",
        chat_path=paths.chat_path,
        demo=True,
    )
    overview = service.overview()
    states = {row["display_name"]: row["state"] for row in overview["subagents"]}
    assert states == {"Mail": "waiting", "Projects": "working", "Files": "done"}
    assert overview["next_decision"] is not None
    chat = service.chat()
    assert chat["available"] is True
    assert chat["unreadable_lines"] == 0
    approvals = [m["approval"] for m in chat["messages"] if m["approval"]]
    assert approvals
    assert all(a["readable"] and a["decision_block"] is None for a in approvals)
    dispatches = [d for m in chat["messages"] for d in m["dispatches"]]
    assert {d["status"] for d in dispatches} >= {"done", "running"}
    assert all(d["task_exists"] for d in dispatches)
    activity = service.activity()
    assert {s["state"] for s in activity["steps"]} >= {"done", "waiting"}
    for row in overview["subagents"]:
        page = service.subagent(row["name"])
        assert page["latest"]["brief"] is not None
        assert page["allowed_tools"] == [{"name": "read_text_file", "read_only": True}]
    assert paths.chat_path.parent == paths.decisions_path.parent  # inside the temporary folder
