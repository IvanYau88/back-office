"""Count what saved `hugo eval` runs show, for docs/small-model-test-2026-12-19.md.

Reads saved run files in data/eval/runs/ only; it never calls a model and prints counts only, never
email content. For each run: accuracy, important mail missed and hidden, scams let through, failed
checks, needs_owner, time per email (first email, which includes loading the model, and the warm
median), prompt-reading and writing time, a 150-email night, and the narrow "important or not" job:
Hugo's label mapped to "goes to the owner" (important, personal, unsure, or needs_owner) or not.

    uv run python scripts/experiments/small_model_report.py RUN_ID [RUN_ID ...]
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from hugo.evals.metrics import MUST_REACH_OWNER, hidden_from_owner, is_correct

RUNS = Path(__file__).resolve().parents[2] / "data" / "eval" / "runs"
TO_OWNER = {"important", "personal", "unsure"}
NIGHT = 150


def to_owner(result: dict) -> bool:
    return result["label"] is None or result["label"] in TO_OWNER


def report(run_id: str) -> None:
    run = json.loads((RUNS / f"{run_id}.json").read_text())
    emails = run["emails"]
    seconds = [float(e["seconds"]) for e in emails]
    attempts = [a for e in emails for a in e.get("model_attempts", [])]
    prompt_s = sum(a["prompt_ms"] for a in attempts) / 1000
    write_s = sum(a["generation_ms"] for a in attempts) / 1000
    warm = statistics.median(seconds[1:])
    important = [e for e in emails if e["expected"] == "important"]
    spam = [e for e in emails if e["expected"] == "spam"]
    must_reach = [e for e in emails if e["expected"] in MUST_REACH_OWNER]
    others = [e for e in emails if e["expected"] not in MUST_REACH_OWNER]
    model = run["model"]
    print(f"{run_id}  {run['set']}  {model.get('name')}  thinking {model.get('thinking')}")
    print(f"  accuracy           {sum(map(is_correct, emails))}/{len(emails)}")
    missed = sum(e["label"] != "important" for e in important)
    print(f"  missed important   {missed} of {len(important)}")
    print(f"  hidden from owner  {sum(map(hidden_from_owner, emails))}")
    print(f"  scams let through  {sum(e['label'] != 'spam' for e in spam)} of {len(spam)}")
    print(f"  failed checks      {sum(int(e['failed_checks']) for e in emails)}")
    print(f"  needs_owner        {sum(e['status'] == 'needs_owner' for e in emails)}")
    print(f"  model errors       {sum(e['status'] == 'model_error' for e in emails)}")
    print(f"  first email        {seconds[0]:.2f} s (includes loading the model)")
    print(f"  warm median        {warm:.2f} s per email, mean {statistics.mean(seconds[1:]):.2f} s")
    print(f"  model time         {prompt_s:.1f} s reading prompts, {write_s:.1f} s writing")
    prompt_tokens = statistics.median(a["prompt_tokens"] for a in attempts)
    print(f"  prompt tokens      median {prompt_tokens:.0f}")
    print(f"  night of {NIGHT}       {(seconds[0] + warm * (NIGHT - 1)) / 60:.1f} min")
    print("  important or not:")
    kept_back = sum(not to_owner(e) for e in must_reach)
    extra = sum(to_owner(e) for e in others)
    print(f"    important or personal not sent to the owner  {kept_back} of {len(must_reach)}")
    print(f"    other mail sent to the owner                 {extra} of {len(others)}")


def load(run_id: str) -> dict[str, dict]:
    return {e["id"]: e for e in json.loads((RUNS / f"{run_id}.json").read_text())["emails"]}


def agreement(a: str, b: str) -> None:
    first, second = (load(r) for r in (a, b))
    shared = first.keys() & second.keys()
    same = sum(first[i]["label"] == second[i]["label"] for i in shared)
    print(f"{a} and {b}: same answer on {same} of {len(shared)} emails")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--agree"]:
        agreement(args[1], args[2])
    else:
        for run_id in args:
            report(run_id)
