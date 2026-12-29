# Paused: make Do it for me faster

The owner paused this work on 2026-12-29, before any Hugo code was changed.
`bench.py` times Hugo's own `ActJob` on the real Calculator, with a throwaway `state.db`: `uv run python scripts/experiments/calculator_time/bench.py 5`.
`before.jsonl` is the baseline: 5 of 5 runs showed 84, in 28.3 to 28.5 s (model 14.9 s, Windows scripts 11.3 s, fixed waits 3.1 s).

What is left, none of it started:

1. Keep one PowerShell open for the length of a task, only for `WindowsDesk`. `Say` in `act.ps1` uses `exit`, which would end a shared PowerShell.
2. Answer sums and dates with plain code, and open a program or enter a Calculator sum without the model. `scripts/experiments/router/quick.py` on branch `claude/project-thread-6vhjym` is a start.
3. Keep every block in `act/policy.py`, run the tests, and time it again.

The live worker reads the `.ps1` files and `skills/` from this folder at each use, so an edit to them is live at once.
