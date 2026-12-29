# ruff: noqa: E501  prompts, questions and patterns are easier to read unbroken
"""The same clicking on the real Calculator of this PC, for the true time from start to end.

It starts only when no Calculator is open, sees no window but the one it opened (so no title of
another window reaches a model), and closes that one window at the end.

    uv run python scripts/experiments/router/real.py code|chain-sonnet|step-sonnet [--times N]
"""

import argparse
import json
import subprocess
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from act import REPO, CodePlan
from claude import Claude
from work import CHAIN, CODE, ChainWork, Stepper

from hugo.act.job import _EndError, _Work
from hugo.act.store import ACT_SKILL, add_task, get_task
from hugo.act.windows import Top, WindowsDesk
from hugo.brain.store import Brain
from hugo.config import load_config
from hugo.model.prompt import system_message
from hugo.point.windows import POWERSHELL, Control, Inside, Window
from hugo.skills.loader import load_skill

GOAL, RESULT = "Open Calculator and work out 12 times 7", "84"
CLOSE = (
    'Add-Type -Namespace W -Name U -MemberDefinition \'[DllImport("user32.dll")] public static '
    "extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);'; "
    "[void][W.U]::PostMessage([IntPtr]{handle}, 0x10, 0, 0)"
)


class OneDesk(WindowsDesk):
    """The real desk, but only Calculator is on it. It times each Windows script."""

    def __init__(self) -> None:
        self.took: dict[str, list[float]] = defaultdict(list)

    def _time(self, name: str, began: float) -> None:
        self.took[name].append(round(time.monotonic() - began, 2))

    def tops(self) -> list[Top]:
        began = time.monotonic()
        found = [t for t in super().tops() if t.window.title == "Calculator"]
        self._time("tops", began)
        return found

    def apps(self) -> list[tuple[str, str]]:
        began = time.monotonic()
        found = [a for a in super().apps() if a[0] == "Calculator"]
        self._time("apps", began)
        return found

    def inside(self, window: Window, *, browser: bool, dialog: bool = False) -> Inside:
        began = time.monotonic()
        found = super().inside(window, browser=browser, dialog=dialog)
        self._time("inside", began)
        return found

    def open(self, where: str, *, site: bool) -> None:
        began = time.monotonic()
        super().open(where, site=site)
        self._time("open", began)

    def act(self, window: Window, what: int, control: Control | None, text: str = "") -> bool:
        began = time.monotonic()
        done = super().act(window, what, control, text)
        self._time("act", began)
        return done


def once(mode: str, chooser: Any) -> dict[str, Any]:
    desk, slept = OneDesk(), 0.0
    if desk.tops():
        raise SystemExit("a Calculator is open already: it may be the owner's, so nothing is done")
    desk.took.clear()

    def sleep(seconds: float) -> None:
        nonlocal slept
        slept += seconds
        time.sleep(seconds)

    with tempfile.TemporaryDirectory() as folder:
        brain = Brain.open(Path(folder) / "state.db")
        with brain.run(ACT_SKILL, dry_run=False) as run:
            task = get_task(brain, add_task(brain, run, GOAL, now=datetime.now(UTC)))
            assert task is not None
            config = load_config(REPO / "hugo.toml")
            common = (config, desk, brain, run, task, chooser, lambda: datetime.now(UTC), sleep)
            work = (
                _Work(*common) if mode.startswith("step") else ChainWork(*common, planner=chooser)
            )
            spent, began = getattr(chooser, "seconds", 0.0), time.monotonic()
            try:
                status = str(work.go(datetime.now(UTC)))
            except _EndError as end:
                status = str(end.status)
            wall = time.monotonic() - began
        brain.close()
    model = work.seconds if isinstance(work, ChainWork) else chooser.seconds - spent
    took = {k: list(v) for k, v in desk.took.items()}
    shown = ""
    for top in desk.tops():
        said = desk.inside(top.window, browser=False, dialog=True)
        texts = [*said.said, *(c.name for c in said.controls)]
        shown = next((t for t in texts if "display" in t.lower() or t == RESULT), "")
        subprocess.run([POWERSHELL, "-NoProfile", "-Command", CLOSE.format(handle=top.window.handle)],
                       cwd="/mnt/c", check=False)  # fmt: skip
    time.sleep(1)
    return {
        "mode": mode, "status": status, "shown": shown, "wall_s": round(wall, 1),
        "model_s": round(model, 1), "waits_s": round(slept, 1),
        "windows_s": round(sum(map(sum, took.values())), 1), "scripts": took, "done": work.done,
    }  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["code", "chain-sonnet", "step-sonnet"])
    parser.add_argument("--times", type=int, default=1)
    args = parser.parse_args()
    skill = load_skill(REPO / "skills", ACT_SKILL, owner="Sam")
    chooser: Any = CodePlan()
    if args.mode == "chain-sonnet":
        chooser = Claude("sonnet", CHAIN)
    elif args.mode == "step-sonnet":
        chooser = Stepper(Claude("sonnet", system_message(skill, None, CODE)))
    for _ in range(args.times):
        print(json.dumps(once(args.mode, chooser)), flush=True)
    if args.mode != "code":
        getattr(chooser, "claude", chooser).close()


if __name__ == "__main__":
    main()
