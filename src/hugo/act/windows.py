"""The owner's programs, through Windows' own PowerShell: which windows are open, and one step in
one of them. Like Show me where, each fixed script takes numbers only, so no text from a screen,
the owner, or the model ever becomes part of a command. Looking inside is `point/windows.py`."""

import base64
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from hugo.point.windows import (
    HERE,
    Box,
    Control,
    Inside,
    Number,
    ScreenError,
    Session,
    Window,
    WindowsScreen,
)

PRESS, FILL, SCROLL = 1, 2, 3


@dataclass(frozen=True)
class Top:
    """An open window, the window that owns it (0 for none), and whether it is minimized."""

    window: Window
    owner: int
    minimized: bool


@dataclass(frozen=True)
class Shot:
    """A picture of some windows, the place on the screen it shows, and their titles then."""

    jpeg: bytes
    box: Box
    titles: tuple[str, ...]


class Desk(Protocol):
    def front(self) -> Window | None: ...
    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside: ...
    def tops(self) -> list[Top]: ...
    def apps(self) -> list[tuple[str, str]]: ...
    def open(self, where: str, *, site: bool) -> None: ...
    def show(self, window: Window) -> None: ...
    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool: ...
    def shot(self, windows: Sequence[Window]) -> Shot: ...
    def close(self) -> None: ...


class WindowsDesk(WindowsScreen):
    """One PowerShell runs every script, from the first until `close`."""

    said = 2

    def __init__(self) -> None:
        self._session = Session()

    def close(self) -> None:
        self._session.close()

    def _run(self, name: str, *, package: str = HERE, **numbers: Number) -> dict[str, Any] | None:
        return self._session.run(name, package=package, **numbers)

    def _act(self, name: str, **numbers: Number) -> dict[str, Any]:
        raw = self._run(name, package="hugo.act", **numbers)
        if raw is None:
            raise ScreenError(f"the {name} script gave no answer")
        return raw

    def tops(self) -> list[Top]:
        return [
            Top(
                Window(int(w[0]), str(w[2]), str(w[3] or ""), (w[4], w[5], w[6], w[7])),
                int(w[1]),
                bool(w[8]),
            )
            for w in self._act("windows")["windows"]
        ]

    def apps(self) -> list[tuple[str, str]]:
        return [(str(name), str(where)) for name, where in self._act("apps")["apps"]]

    def open(self, where: str, *, site: bool) -> None:
        self._act("open", WHERE=_codes(where), SITE=int(site))

    def show(self, window: Window) -> None:
        self._act("show", HANDLE=window.handle)

    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
        """Do one step, and say whether it was done. False: the control is gone or refused it."""
        ids = control.id if control is not None else ()
        name = _codes(control.name if control is not None else "")
        numbers: dict[str, Number] = {"HANDLE": window.handle, "WHAT": what, "ID": ids}
        return bool(self._act("act", **numbers, NAME=name, TEXT=_codes(text))["how"] == "done")

    def shot(self, windows: Sequence[Window]) -> Shot:
        """A picture of these windows alone, the first at the bottom."""
        raw = self._act("picture", HANDLES=[w.handle for w in windows])
        left, top, right, bottom = (int(n) for n in raw["box"])
        titles = tuple(str(t or "") for t in raw["titles"])
        return Shot(base64.b64decode(raw["jpeg"]), (left, top, right, bottom), titles)


def _codes(text: str) -> list[int]:
    raw = text.encode("utf-16-le")
    return [int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)]
