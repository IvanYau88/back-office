# ruff: noqa
"""Time Hugo's own ActJob on the real Calculator. Only a Calculator that it opened is on the desk."""

import json, subprocess, sys, tempfile, time
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from hugo.act.job import ActJob
from hugo.act.store import ACT_SKILL, add_task, get_task
from hugo.act.windows import WindowsDesk
from hugo.brain.store import Brain
from hugo.config import load_config
from hugo.point.windows import POWERSHELL
from hugo.runtime.store import EventKind, events
from hugo.wiring import model_client

REPO = Path(__file__).resolve().parents[3]
CLOSE = (
    'Add-Type -Namespace W -Name U -MemberDefinition \'[DllImport("user32.dll")] public static '
    "extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);'; "
    "[void][W.U]::PostMessage([IntPtr]{handle}, 0x10, 0, 0)"
)
took = defaultdict(list)


def timed(name):
    real = getattr(WindowsDesk, name)

    def f(self, *a, **k):
        t = time.monotonic()
        r = real(self, *a, **k)
        took[name].append(round(time.monotonic() - t, 3))
        return r

    return f


class OneDesk(WindowsDesk):
    inside, open, act, show = (timed(n) for n in ("inside", "open", "act", "show"))

    def tops(self):
        return [t for t in timed("tops")(self) if t.window.title == "Calculator"]

    def apps(self):
        return [a for a in timed("apps")(self) if a[0] == "Calculator"]


def once(goal):
    look = OneDesk()
    if look.tops():
        raise SystemExit("a Calculator is open already: nothing done")
    took.clear()
    model_s = []
    slept = []
    config = load_config(REPO / "hugo.toml")

    def sleep(s):
        slept.append(s)
        time.sleep(s)

    with tempfile.TemporaryDirectory() as d:
        config = replace(config, paths=replace(config.paths, data_dir=Path(d)))
        brain = Brain.open(Path(d) / "state.db")

        def open_model(b):
            m = model_client(config, b)
            real = m.decide

            def decide(*a, **k):
                t = time.monotonic()
                r = real(*a, **k)
                model_s.append(round(time.monotonic() - t, 2))
                return r

            m.decide = decide
            return m

        with brain.run(ACT_SKILL, dry_run=False) as run:
            n = add_task(brain, run, goal, now=datetime.now(UTC))
            ev = [e for e in events(brain) if e.kind == EventKind.DO_TASK][-1]
            t = time.monotonic()
            ActJob(config, open_model=open_model, desk=OneDesk(), sleep=sleep)(
                brain, run, [ev], earlier=[]
            )
            wall = time.monotonic() - t
            status, steps = get_task(brain, n).status, get_task(brain, n).steps
        brain.close()
    calls = {k: list(v) for k, v in took.items()}
    shown = ""
    for top in look.tops():
        said = look.inside(top.window, browser=False, dialog=True)
        shown = next(
            (x for x in [*said.said, *(c.name for c in said.controls)] if "display" in x.lower()),
            str(said.said)[:80],
        )
        subprocess.run(
            [POWERSHELL, "-NoProfile", "-Command", CLOSE.format(handle=top.window.handle)],
            cwd="/mnt/c",
            check=False,
        )
    time.sleep(1.5)
    print(
        json.dumps(
            {
                "goal": goal,
                "status": str(status),
                "steps": steps,
                "shown": shown,
                "wall_s": round(wall, 2),
                "model_s": round(sum(model_s), 2),
                "model_calls": len(model_s),
                "waits_s": round(sum(slept), 2),
                "windows_s": round(sum(map(sum, calls.values())), 2),
                "calls": calls,
            }
        ),
        flush=True,
    )


for _ in range(int(sys.argv[1])):
    once(sys.argv[2] if len(sys.argv) > 2 else "Open Calculator and work out 12 times 7")
