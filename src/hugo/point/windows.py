"""The owner's Windows screen, seen from WSL through Windows' own PowerShell.

Four fixed scripts beside this file: which window is in front, its controls, a picture of it,
and the ring. They take whole numbers only, so no text from a screen or the owner ever becomes
part of a command. None of them can click or type, and none writes a file. The scripts that press
controls are in `hugo.act`, which keeps one PowerShell open for a whole task (`Session`).
"""

import base64
import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from threading import Timer
from typing import Any, Protocol

POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
CWD = "/mnt/c"
TIMEOUT_S = 20
HERE = "hugo.point"  # the package these scripts are in
# Runs each script that comes in on a line, and answers it on one line: its JSON, or "!".
LOOP = """
while ($null -ne ($line = [Console]::In.ReadLine())) {
  try { $said = & ([scriptblock]::Create([Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($line)))) }
  catch { $said = '!' }
  [Console]::Out.WriteLine([string]$said)
}
"""  # noqa: E501


class ScreenError(Exception):
    """The screen could not be read. Never holds anything that was on it."""


type Box = tuple[int, int, int, int]  # left, top, right, bottom, in real pixels


@dataclass(frozen=True)
class Window:
    handle: int
    process: str
    title: str
    box: Box


@dataclass(frozen=True)
class Control:
    name: str
    kind: str
    box: Box
    can: str = ""  # "press", "type", or "" for neither
    state: str = ""  # such as on, off, or empty; never what a field holds
    id: tuple[int, ...] = ()  # Windows' own id for it, good while it is on the screen


@dataclass(frozen=True)
class Inside:
    addresses: tuple[str, ...]  # of the pages it shows
    password: bool  # it shows a password field
    controls: tuple[Control, ...]
    said: tuple[str, ...] = ()  # its plain text: all of a dialog's, or what is in view


class Screen(Protocol):
    def front(self) -> Window | None: ...
    def inside(self, window: Window, *, browser: bool) -> Inside: ...
    def picture(self, window: Window) -> str: ...
    def ring(self, window: Window, box: Box, *, seconds: int) -> bool: ...


class WindowsScreen:
    said = 0  # the text to read of a window that is no dialog: 0 for none, 2 for what is in view

    def _run(self, name: str, *, package: str = HERE, **numbers: Number) -> dict[str, Any] | None:
        return run_script(name, package=package, **numbers)

    def front(self) -> Window | None:
        raw = self._run("front")
        if raw is None:
            return None
        return Window(int(raw["handle"]), str(raw["process"]), str(raw["title"]), _box(raw["box"]))

    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
        flags: dict[str, Number] = {"WAIT": int(browser), "SAID": 1 if dialog else self.said}
        raw = self._run("controls", package=HERE, HANDLE=window.handle, **flags) or {}
        return Inside(
            addresses=tuple(str(a or "") for a in raw["addresses"]),
            password=bool(raw["password"]),
            controls=tuple(
                Control(str(c[0]), str(c[1]), _box(c[2:6]), str(c[6]), str(c[7]), tuple(c[8]))
                for c in raw["controls"]
            ),
            said=tuple(str(t) for t in raw["said"]),
        )

    def picture(self, window: Window) -> str:
        return str((self._run("picture", HANDLE=window.handle) or {})["png"])

    def ring(self, window: Window, box: Box, *, seconds: int) -> bool:
        left, top, right, bottom = box
        place: dict[str, Number] = {"X": left, "Y": top, "WIDE": right - left, "HIGH": bottom - top}
        raw = self._run("ring", package=HERE, HANDLE=window.handle, SECONDS=seconds, **place) or {}
        return bool(raw["drawn"])


def _box(raw: Any) -> Box:
    left, top, right, bottom = (int(n) for n in raw)
    return left, top, right, bottom


type Number = int | Sequence[int]


def script(name: str, *, package: str = HERE, **numbers: Number) -> str:
    """The script with its numbers filled in. A list becomes a PowerShell array of numbers."""
    body = files(package).joinpath(f"{name}.ps1").read_text(encoding="utf-8")
    for key, value in numbers.items():
        if isinstance(value, Sequence) and not isinstance(value, str):
            filled = "@(" + ",".join(str(int(n)) for n in value) + ")"
        else:
            filled = f"({int(value)})"
        body = re.sub(rf"\b{key}\b", filled, body)
    common = files(HERE).joinpath("common.ps1").read_text(encoding="utf-8")
    return common + body


def run_script(name: str, *, package: str = HERE, **numbers: Number) -> dict[str, Any] | None:
    command = _command(script(name, package=package, **numbers))
    try:
        done = subprocess.run(command, capture_output=True, timeout=TIMEOUT_S, cwd=CWD, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScreenError(f"the {name} script gave no answer: {type(exc).__name__}") from None
    if done.returncode != 0:
        raise ScreenError(f"the {name} script failed")
    return _answer(name, done.stdout)


class Session:
    """One PowerShell that stays open and runs one script after another, because starting it and
    compiling the shared code takes longer than any script. It ends when its input closes, so it
    never outlives the worker."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None

    def run(self, name: str, *, package: str = HERE, **numbers: Number) -> dict[str, Any] | None:
        line = _encoded(script(name, package=package, **numbers)).encode() + b"\n"
        try:
            if self._process is None:
                self._process = subprocess.Popen(
                    _command(LOOP),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=CWD,
                )
            process = self._process
            assert process.stdin is not None
            assert process.stdout is not None
            late = Timer(TIMEOUT_S, process.kill)  # which ends the wait for the answer
            late.start()
            try:
                process.stdin.write(line)
                process.stdin.flush()
                said = process.stdout.readline()
            finally:
                late.cancel()
        except OSError as exc:
            self.close()
            raise ScreenError(f"the {name} script gave no answer: {type(exc).__name__}") from None
        if not said:
            self.close()
            raise ScreenError(f"the {name} script gave no answer")
        if said.strip() == b"!":
            raise ScreenError(f"the {name} script failed")
        return _answer(name, said)

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.communicate(timeout=2)  # closes its input, which ends the loop
        except OSError, ValueError, subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _encoded(code: str) -> str:
    return base64.b64encode(code.encode("utf-16-le")).decode()


def _command(code: str) -> list[str]:
    # Without -InputFormat None, PowerShell itself may read the lines meant for the loop.
    fixed = [POWERSHELL, "-NoProfile", "-NonInteractive", "-InputFormat", "None"]
    return [*fixed, "-EncodedCommand", _encoded(code)]


def _answer(name: str, raw: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(raw)
    except ValueError as exc:
        raise ScreenError(f"the {name} script gave no answer: {type(exc).__name__}") from None
    if found is not None and not isinstance(found, dict):
        raise ScreenError(f"the {name} script gave no answer")
    return found
