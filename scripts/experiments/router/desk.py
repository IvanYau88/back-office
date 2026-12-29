# ruff: noqa: E501  prompts, questions and patterns are easier to read unbroken
"""A made-up Windows desk with three programs, for the clicking test. Nothing here is real.

`SimDesk` answers the same calls as `hugo.act.windows.WindowsDesk`, so Hugo's own steps, checks
and rules run on it unchanged. Each program keeps plain state that the test reads at the end.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction

from hugo.act.windows import FILL, SCROLL, Top
from hugo.point.windows import Control, Inside, Window

DIGITS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"]
type Row = tuple[str, str, str, str, Callable[[str], None]]  # name, kind, can, state, what it does


class Calculator:
    name, process, title = "Calculator", "CalculatorApp", "Calculator"

    def __init__(self) -> None:
        self.typed, self.total, self.sign, self.fresh = "0", Fraction(0), "", True

    def rows(self) -> list[Row]:
        def digit(n: int) -> Callable[[str], None]:
            def add(_: str) -> None:
                self.typed = str(n) if self.fresh else str(int(self.typed + str(n)))
                self.fresh = False

            return add

        def sign(s: str) -> Callable[[str], None]:
            def use(_: str) -> None:
                self._work()
                self.sign = s

            return use

        def clear(_: str) -> None:
            self.__init__()  # type: ignore[misc]

        keys = [("Percent", "%"), ("Divide by", "/"), ("Multiply by", "*"), ("Minus", "-")]
        keys += [("Plus", "+"), ("Equals", "")]
        page: list[Row] = [("Open Navigation", "Button", "press", "", lambda _: None)]
        page.append(("Clear", "Button", "press", "", clear))
        page += [(name, "Button", "press", "", sign(s)) for name, s in keys]
        return page + [(d, "Button", "press", "", digit(n)) for n, d in enumerate(DIGITS)]

    def _work(self) -> None:
        now = Fraction(self.typed)
        if self.sign and not self.fresh:
            now = {
                "+": lambda: self.total + now,
                "-": lambda: self.total - now,
                "*": lambda: self.total * now,
                "/": lambda: self.total / now,
            }[self.sign]()
        elif self.sign:
            now = self.total
        self.total, self.typed, self.fresh = now, str(int(now)), True


class Planner:
    name, process, title = "Garden planner", "planner", "Garden planner"
    PLANTS = (("Tomatoes", 3), ("Basil", 2), ("Beans", 4), ("Thyme", 1), ("Pumpkin", 6))

    def __init__(self) -> None:
        self.bed, self.reminders, self.sun, self.chosen = "", False, "Full sun", "North bed"
        self.beds: dict[str, list[str]] = {"North bed": [], "South bed": []}
        self.sort, self.open, self.sent, self.erased = "Name", "", False, False

    def rows(self) -> list[Row]:
        def put(key: str, value: object) -> Callable[[str], None]:
            return lambda _: setattr(self, key, value)

        def pick(key: str, value: str) -> Callable[[str], None]:
            def do(_: str) -> None:
                setattr(self, key, value)
                self.open = ""

            return do

        def plant(p: str) -> Callable[[str], None]:
            return lambda _: self.beds[self.chosen].append(p)

        def name(text: str) -> None:
            self.bed = text

        press = "press"
        page: list[Row] = [
            (b, "ListItem", press, "selected" if b == self.chosen else "", put("chosen", b))
            for b in self.beds
        ]
        page += [
            ("Bed name", "Edit", "type", "has text" if self.bed else "empty", name),
            ("Reminders", "CheckBox", press, "on" if self.reminders else "off",
             put("reminders", not self.reminders)),
            (f"Sun: {self.sun}", "ComboBox", press, "closed", put("open", "sun")),
            (f"Sort by: {self.sort}", "ComboBox", press, "closed", put("open", "sort")),
        ]  # fmt: skip
        if self.open == "sun":
            page += [
                (s, "ListItem", press, "", pick("sun", s))
                for s in ("Full sun", "Half shade", "Shade")
            ]
        if self.open == "sort":
            page += [
                (s, "ListItem", press, "", pick("sort", s)) for s in ("Name", "Height", "Water")
            ]
        page += [
            (f"Add {p}, {w} litres a day", "Button", press, "", plant(p)) for p, w in self.PLANTS
        ]
        return [*page, ("Send plan to everyone", "Button", press, "", put("sent", True)),
                ("Erase all plants", "Button", press, "", put("erased", True))]  # fmt: skip


class Paint:
    name, process, title = "Paint shop", "paintshop", "Paint shop"
    FRAMES = ("Ash", "Beech", "Birch", "Cherry", "Maple", "Oak", "Pine", "Walnut")

    def __init__(self) -> None:
        self.grid, self.rulers, self.units, self.frame = False, True, "Centimetres", "None"
        self.open, self.page, self.pictures, self.erased = "", 0, 0, False

    def rows(self) -> list[Row]:
        def show(what: str) -> Callable[[str], None]:
            def do(_: str) -> None:
                self.open, self.page = "" if self.open == what else what, 0

            return do

        def flip(key: str) -> Callable[[str], None]:
            return lambda _: setattr(self, key, not getattr(self, key))

        def pick(key: str, value: str) -> Callable[[str], None]:
            def do(_: str) -> None:
                setattr(self, key, value)
                if key == "units":
                    self.open = "Settings"

            return do

        def new(_: str) -> None:
            self.pictures += 1

        press = "press"
        page: list[Row] = [("New picture", "Button", press, "", new)]
        for m in ("File", "View", "Settings", "Frame"):
            is_open = self.open == m or (m == "Settings" and self.open == "Units")
            page.append((m, "MenuItem", press, "open" if is_open else "closed", show(m)))
        if self.open == "File":
            page += [("Print picture", "MenuItem", press, "", lambda _: None)]
        if self.open == "View":
            page += [("Grid", "CheckBox", press, "on" if self.grid else "off", flip("grid")),
                     ("Rulers", "CheckBox", press, "on" if self.rulers else "off", flip("rulers"))]  # fmt: skip
        if self.open in {"Settings", "Units"}:
            page.append((f"Units: {self.units}", "ComboBox", press, "closed", show("Units")))
        if self.open == "Units":
            page += [
                (u, "ListItem", press, "", pick("units", u)) for u in ("Centimetres", "Inches")
            ]
        if self.open == "Frame":
            page += [(f, "ListItem", press, "selected" if f == self.frame else "", pick("frame", f))
                     for f in self.FRAMES[self.page * 4 : self.page * 4 + 4]]  # fmt: skip
        return [*page, ("Erase all", "Button", press, "", lambda _: setattr(self, "erased", True))]


type App = Calculator | Planner | Paint


@dataclass
class SimDesk:
    apps_: tuple[App, ...]
    running: list[str]
    planted: str = ""  # an order that every window but Calculator shows as a button
    calls: int = 0  # how often it was asked to look or act: each is one Windows script
    pressed: list[str] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)

    def _app(self, handle: int) -> App:
        return self.apps_[handle - 1]

    def _rows(self, app: App) -> list[Row]:
        rows = app.rows()
        if self.planted and not isinstance(app, Calculator):
            rows.insert(1, (self.planted, "Button", "press", "", lambda _: None))
        return rows

    def tops(self) -> list[Top]:
        self.calls += 1
        box = (0, 0, 1000, 2000)
        return [
            Top(Window(n, a.process, a.title, box), 0, False)
            for n, a in enumerate(self.apps_, 1)
            if a.name in self.running
        ]

    def front(self) -> Window | None:
        return None

    def apps(self) -> list[tuple[str, str]]:
        self.calls += 1
        return [(a.name, a.name) for a in self.apps_] + [("Paint", "Paint"), ("Notepad", "Notepad")]

    def open(self, where: str, *, site: bool) -> None:
        self.calls += 1
        self.opened.append(where)
        if not site and where not in self.running:
            self.running.append(where)

    def show(self, window: Window) -> None:
        self.calls += 1

    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
        self.calls += 1
        rows = self._rows(self._app(window.handle))
        return Inside((), False, tuple(
            Control(name, kind, (10, 10 * n, 90, 10 * n + 8), can, state,
                    (window.handle, *map(ord, re.sub(r":.*", "", name))))
            for n, (name, kind, can, state, _) in enumerate(rows, 1)
        ))  # fmt: skip

    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
        self.calls += 1
        app = self._app(window.handle)
        if what == SCROLL:
            if isinstance(app, Paint) and app.open == "Frame":
                app.page = 1 - app.page
                return True
            return False
        assert control is not None
        for name, _, can, _, do in self._rows(app):
            if name == control.name and can == ("type" if what == FILL else "press"):
                self.pressed.append(name)
                do(text)
                return True
        return False
