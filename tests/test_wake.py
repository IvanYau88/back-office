"""The board nudges the worker after storing a question; the poll stays the fallback.

Nothing here sleeps: every wait is either already nudged or has a zero timeout."""

import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hugo.brain.store import Brain
from hugo.config import AppConfig
from hugo.runtime import wake as wake_module
from hugo.runtime.store import EventKind
from hugo.runtime.wake import Waker, wake, wake_path
from hugo.runtime.worker import LeaseHeldError, Worker
from tests.test_board import Board, make_board
from tests.test_runtime import FakeClock, RecordingJob, _add, runtime_config


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return wake_path(tmp_path / "state.db")


@pytest.fixture
def waker(path: Path) -> Iterator[Waker]:
    waker = Waker(path)
    assert waker.open()
    yield waker
    waker.close()


def test_the_wake_file_sits_next_to_the_database(tmp_path: Path) -> None:
    assert wake_path(tmp_path / "state.db") == tmp_path / "worker.wake"


def test_a_nudge_with_no_worker_listening_does_nothing(path: Path) -> None:
    assert not wake(path)  # no file
    path.write_text("")  # not a socket
    assert not wake(path)
    assert path.read_text() == ""


def test_a_nudge_ends_the_wait_and_several_count_as_one(path: Path, waker: Waker) -> None:
    assert not waker.wait(0)
    assert wake(path)
    assert wake(path)
    assert waker.wait(5)  # returns at once: the nudges were already queued
    assert not waker.wait(0)  # both were taken


def test_the_wake_file_is_the_owners_only_and_replaces_a_stale_one(path: Path) -> None:
    path.write_text("left by a dead worker")
    waker = Waker(path)
    assert waker.open()
    assert stat.S_ISSOCK(path.stat().st_mode)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    waker.close()
    assert not path.exists()


def test_closing_leaves_a_newer_workers_file(path: Path) -> None:
    old, new = Waker(path), Waker(path)
    assert old.open()
    assert new.open()  # took over: the old file is replaced
    old.close()
    assert wake(path)
    assert new.wait(0)
    new.close()


def test_a_path_too_long_for_a_socket_leaves_the_plain_poll(tmp_path: Path) -> None:
    waker = Waker(tmp_path / ("x" * 120))
    assert not waker.open()
    assert not waker.wait(0)
    waker.close()


# --- the worker ----------------------------------------------------------------------------


def _worker(brain: Brain, config: AppConfig, job: Any, holder: str, path: Path) -> Worker:
    return Worker(
        brain,
        runtime_config(config),
        {EventKind.TRIAGE_NIGHTLY: job, EventKind.NEW_MAIL: job},
        clock=FakeClock(),
        holder=holder,
        pid=os.getpid(),
        wake_file=path,
    )


def test_only_the_lease_holder_listens(tmp_path: Path, config: AppConfig, path: Path) -> None:
    brain = Brain.open(tmp_path / "state.db")
    job = RecordingJob()
    first = _worker(brain, config, job, "first", path)
    assert not path.exists()  # not before the lease
    first.start()
    listening = path.stat().st_ino
    with pytest.raises(LeaseHeldError):
        _worker(brain, config, job, "second", path).start()
    assert path.stat().st_ino == listening  # the second never touched it
    first.stop()
    assert not path.exists()
    brain.close()


class _Stop(Exception):
    pass


def test_a_nudged_worker_runs_the_new_event_without_waiting(
    tmp_path: Path, config: AppConfig, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain = Brain.open(tmp_path / "state.db")
    job = RecordingJob()
    worker = _worker(brain, config, job, "only", path)
    worker.start()
    waits: list[tuple[float, bool]] = []
    real_wait = Waker.wait

    def recording_wait(self: Waker, seconds: float) -> bool:
        woke = real_wait(self, seconds)
        waits.append((seconds, woke))
        return woke

    monkeypatch.setattr(Waker, "wait", recording_wait)
    looks = [0]

    def idle() -> None:  # after each look: the first stores an event as the board would
        looks[0] += 1
        if looks[0] == 1:
            with brain.run("runtime", dry_run=True) as run:
                event = _add(brain, run, FakeClock(), source_id="INBOX:7:503")
            assert event is not None
            assert wake(path)
        elif job.batches:
            raise _Stop

    with pytest.raises(_Stop):
        worker.run_forever(idle=idle)
    assert waits == [(5.0, True)]  # the idle wait ended on the nudge, not the 5 s timeout
    assert len(job.batches) == 1
    worker.stop()
    brain.close()


# --- the board -----------------------------------------------------------------------------


@pytest.fixture
def board(config: AppConfig, tmp_path: Path) -> Iterator[Board]:
    yield from make_board(config, tmp_path, allow_moves=False)


def test_the_board_nudges_after_the_question_is_committed(
    board: Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Path, int]] = []

    def nudge(path: Path) -> bool:  # reads through its own connection, like the worker
        seen.append((path, len(board.query("SELECT id FROM questions"))))
        return True

    monkeypatch.setattr("hugo.board.server.wake", nudge)
    board.sign_in()
    board.post("/ask", text="What waits on me?")
    assert seen == [(board.db.with_name("worker.wake"), 1)]
    board.post("/ask", text="   ")  # refused: nothing stored, no nudge
    assert len(seen) == 1


def test_the_board_wakes_a_listening_worker(board: Board) -> None:
    waker = Waker(wake_path(board.db))
    assert waker.open()
    board.sign_in()
    board.post("/ask", text="What waits on me?")
    assert waker.wait(0)
    waker.close()


def test_the_wake_module_opens_no_network_socket() -> None:
    source = Path(wake_module.__file__).read_text()
    assert "AF_INET" not in source
    assert source.count("socket.socket(") == 2
    assert source.count("socket.AF_UNIX") == 2
