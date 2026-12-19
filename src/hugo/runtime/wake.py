"""A nudge from the board to the worker: a Unix datagram socket next to `state.db`.

The board stores a row, commits, and then calls `wake`, so the worker starts on an Ask Hugo
question at once instead of at its next idle look. The nudge carries nothing: the work is
always in `state.db`, so a lost nudge only means the worker's regular look finds it.
It is a file on this machine (`AF_UNIX`), never a network listener.
"""

import contextlib
import os
import select
import socket
import time
from pathlib import Path

WAKE_FILE = "worker.wake"
_NUDGE = b"!"


def wake_path(state_db: Path) -> Path:
    return state_db.with_name(WAKE_FILE)


def wake(path: Path) -> bool:
    """Nudge the worker listening at `path`. False, and nothing else, when none listens."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(_NUDGE, os.fspath(path))
    except OSError:  # no worker, a stale file, a full queue (a nudge is already waiting)
        return False
    return True


class Waker:
    """The worker's end. Bind it only while holding the lease, so one worker listens."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._sock: socket.socket | None = None
        self._inode = 0

    def open(self) -> bool:
        """Listen at `path`, replacing a file a dead worker left. False if that fails, and
        then `wait` only waits, like the plain poll."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()
            sock.bind(os.fspath(self.path))
            self.path.chmod(0o600)  # only the owner's processes may nudge
            sock.setblocking(False)
            self._inode = self.path.stat().st_ino
        except OSError:
            sock.close()
            return False
        self._sock = sock
        return True

    def wait(self, seconds: float) -> bool:
        """Wait up to `seconds`, returning early, True, when nudged. Every queued nudge is
        taken, since one look at the events serves them all."""
        if self._sock is None:
            time.sleep(seconds)
            return False
        ready, _, _ = select.select([self._sock], [], [], seconds)
        if not ready:
            return False
        with contextlib.suppress(BlockingIOError):
            while True:
                self._sock.recv(16)
        return True

    def close(self) -> None:
        if self._sock is None:
            return
        self._sock.close()
        self._sock = None
        with contextlib.suppress(FileNotFoundError):
            if self.path.stat().st_ino == self._inode:  # not a newer worker's file
                self.path.unlink()
