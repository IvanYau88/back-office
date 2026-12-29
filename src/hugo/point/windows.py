"""The owner's Windows screen, seen from WSL through Windows' own PowerShell.

Four fixed scripts beside this file: which window is in front, its controls, a picture of it,
and the ring. They take whole numbers only, so no text from a screen or the owner ever becomes
part of a command. None of them can click or type, and none writes a file. The scripts that press
controls are in `hugo.act`, which runs them through `run_script` too.
"""

import base64
import json
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Protocol

POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
TIMEOUT_S = 20
HERE = "hugo.point"  # the package these scripts are in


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
    said: tuple[str, ...] = ()  # its plain text, read only from a dialog, for code alone


class Screen(Protocol):
    def front(self) -> Window | None: ...
    def inside(self, window: Window, *, browser: bool) -> Inside: ...
    def picture(self, window: Window) -> str: ...
    def ring(self, window: Window, box: Box, *, seconds: int) -> bool: ...


class WindowsScreen:
    def front(self) -> Window | None:
        raw = run_script("front")
        if raw is None:
            return None
        return Window(int(raw["handle"]), str(raw["process"]), str(raw["title"]), _box(raw["box"]))

    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
        flags: dict[str, Number] = {"WAIT": int(browser), "SAID": int(dialog)}
        raw = run_script("controls", package=HERE, HANDLE=window.handle, **flags) or {}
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
        return str((run_script("picture", HANDLE=window.handle) or {})["png"])

    def ring(self, window: Window, box: Box, *, seconds: int) -> bool:
        left, top, right, bottom = box
        place: dict[str, Number] = {"X": left, "Y": top, "WIDE": right - left, "HIGH": bottom - top}
        raw = run_script("ring", package=HERE, HANDLE=window.handle, SECONDS=seconds, **place) or {}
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
    code = base64.b64encode(script(name, package=package, **numbers).encode("utf-16-le")).decode()
    command = [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", code]
    try:
        done = subprocess.run(
            command, capture_output=True, timeout=TIMEOUT_S, cwd="/mnt/c", check=False
        )
        if done.returncode != 0:
            raise ScreenError(f"the {name} script failed")
        found = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise ScreenError(f"the {name} script gave no answer: {type(exc).__name__}") from None
    if found is not None and not isinstance(found, dict):
        raise ScreenError(f"the {name} script gave no answer")
    return found
