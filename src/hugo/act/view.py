"""What The Hub shows while Hugo works: the newest picture of the window it works in, and where
its pointer is. The worker writes them and the board reads them.

They are two small files for each task under `$XDG_RUNTIME_DIR`, which Linux keeps in memory and
empties at a restart, so a picture is never on a disk, in `state.db`, in a log, or in a trace.
Only this user can read them. The newest `KEEP` tasks keep their last picture for `KEEP_S`, so
the chat can show how each one ended. Without that folder there are no pictures, and the task
works as well without them.
"""

import contextlib
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from hugo.point.windows import Box

KEEP = 10
KEEP_S = 12 * 3600  # as long as a sign-in to The Hub lasts


class View:
    def __init__(self, state_db: Path) -> None:
        base = os.environ.get("XDG_RUNTIME_DIR")
        # One folder for each database, so a test's tasks never mix with the owner's.
        name = hashlib.sha256(str(state_db.resolve()).encode()).hexdigest()[:16]
        self._dir = Path(base) / "hugo-view" / name if base else None

    def live(self, task: int) -> dict[str, Any]:
        """Which picture is the newest, and the pointer's place on it in thousandths."""
        self.prune()
        try:
            found = json.loads(self._file(task, "json").read_text())
        except OSError, ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    def picture(self, task: int) -> bytes | None:
        self.prune()
        try:
            return self._file(task, "jpg").read_bytes()
        except OSError:
            return None

    def has(self, task: int) -> bool:
        return "frame" in self.live(task)

    def drop(self, task: int) -> None:
        for kind in ("json", "jpg"):
            with contextlib.suppress(OSError):
                self._file(task, kind).unlink()

    def prune(self) -> None:
        """Forget what is older than `KEEP_S`, and all but the newest `KEEP` tasks."""
        if self._dir is None:
            return
        kept: set[str] = set()
        for path in sorted(self._dir.glob("*.jpg"), key=lambda p: int(p.stem), reverse=True):
            with contextlib.suppress(OSError):
                if len(kept) < KEEP and time.time() - path.stat().st_mtime < KEEP_S:
                    kept.add(path.stem)
        for path in self._dir.glob("*.*"):
            if path.stem not in kept:
                with contextlib.suppress(OSError):
                    path.unlink()

    def save(self, task: int, kind: str, body: bytes) -> None:
        """Whole or not at all, and readable by this user only."""
        if self._dir is None:
            return
        with contextlib.suppress(OSError):  # a full memory only costs the picture
            self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Its name has no dot, so `prune` leaves it alone.
            part = self._dir / f"part-{task}-{kind}"
            with open(os.open(part, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "wb") as f:
                f.write(body)
            part.replace(self._file(task, kind))

    def _file(self, task: int, kind: str) -> Path:
        return (self._dir or Path("/nonexistent")) / f"{task}.{kind}"


class Showing:
    """The worker's end, for one task. The pointer shows only once there is a picture."""

    def __init__(self, view: View, task: int) -> None:
        self._view, self._task = view, task
        self._box: Box | None = None
        self._now: dict[str, int] = {"frame": 0, "clicks": 0}

    def picture(self, jpeg: bytes, box: Box) -> None:
        self._box = box
        self._now["frame"] += 1
        self._view.save(self._task, "jpg", jpeg)
        self._tell()

    def point(self, box: Box) -> None:
        """The pointer goes to the middle of a control."""
        if self._box is None:
            return
        left, top, right, bottom = self._box
        for key, middle, low, high in (
            ("x", (box[0] + box[2]) // 2, left, right),
            ("y", (box[1] + box[3]) // 2, top, bottom),
        ):
            self._now[key] = min(1000, max(0, 1000 * (middle - low) // max(1, high - low)))
        self._tell()

    def click(self) -> None:
        self._now["clicks"] += 1
        self._tell()

    def drop(self) -> None:
        self._view.drop(self._task)

    def _tell(self) -> None:
        if self._box is not None:
            self._view.save(self._task, "json", json.dumps(self._now).encode())
