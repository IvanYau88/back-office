"""Score a colibri System One model on Hugo's triage eval, the way `hugo eval run` scores a model.

An experiment, not part of Hugo: it never touches the mailbox and writes only under `--out`.

Each labelled email in `data/eval` goes through the same code as `triage.pipeline.decide_email`,
with colibri's `POST /v1/systemone` in the model's place:

1. `settle` decides the email when code can (no model is asked, as in the eval).
2. Otherwise colibri answers one `choice` question. The state is the email's exact model input
   from `emails.jsonl`; the instructions are the skill's Steps; the criteria are the labels, each
   with the first sentence of its Step. A System One answer cannot be retried with an error, so
   when Hugo's `label_checks` reject the most probable label, the most probable label that
   passes is taken, and each rejection counts as a failed check.
3. `overrule` and `destination` run on that label, and `compute_metrics` scores the run, so the
   numbers mean what they mean in `hugo eval run`.

The model server must listen on a loopback address. Results hold ids, labels, probabilities and
timings only, never email text.

Usage:
    uv run python scripts/experiments/colibri_triage.py --name NAME --out DIR [--base-url URL]
"""

import argparse
import json
import re
import sys
import time
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from hugo.brain.store import Brain
from hugo.config import check_loopback_url, load_config
from hugo.evals.dataset import EvalEmail, load_eval_set
from hugo.evals.metrics import MUST_REACH_OWNER, compute_metrics
from hugo.skills.loader import Skill, load_skill
from hugo.triage.pipeline import destination, overrule
from hugo.triage.signals import UNSURE, label_checks, settle

SKILL_NAME = "yahoo-triage"
CALIBRATION = (0.5, 0.6, 0.7)
FIRST_PASS = (0.7, 0.8, 0.9)
CONFIDENT = 0.7
_STEP_LABEL = re.compile(r"^(?P<label>[a-z_]+): (?P<definition>.+)$")
_FIRST_SENTENCE = re.compile(r"^(.+?\.)(?:\s|$)")


def question(skill: Skill, *, short: bool = False) -> dict[str, Any]:
    """One `choice` question: the Steps as instructions, each label with its one-line definition."""
    criteria: dict[str, str] = {}
    for step in skill.steps:
        match = _STEP_LABEL.match(step)
        if match is None or match["label"] == UNSURE:
            continue
        sentence = _FIRST_SENTENCE.match(match["definition"])
        criteria[match["label"]] = sentence.group(1) if sentence else match["definition"]
    instructions = (
        skill.description
        if short
        else "\n".join(f"{n}. {step}" for n, step in enumerate(skill.steps, 1))
    )
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def ask(base_url: str, state: Mapping[str, Any], triage: Mapping[str, Any]) -> dict[str, Any]:
    body = json.dumps({"state": state, "questions": {"label": triage}}).encode()
    request = urllib.request.Request(
        f"{base_url}/v1/systemone",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=600) as reply:
        answer: dict[str, Any] = json.load(reply)["answers"]["label"]
    return answer


def decide(email: EvalEmail, base_url: str, triage: Mapping[str, Any]) -> dict[str, Any]:
    signals = email.signals
    settled = settle(signals, None)
    probabilities: dict[str, float] = {}
    answer_label: str | None = None
    confidence: float | None = None
    failed_checks = 0
    seconds = 0.0
    if settled is not None:
        label, decided_by = settled.label, "code"
    else:
        start = time.perf_counter()
        answer = ask(base_url, email.payload, triage)
        seconds = time.perf_counter() - start
        probabilities = {k: float(v) for k, v in answer["probabilities"].items()}
        confidence = float(answer["confidence"])
        checks = label_checks(signals)
        label = answer_label = answer["choice"]
        for candidate in sorted(probabilities, key=probabilities.__getitem__, reverse=True):
            if not any(check({"label": candidate}) for check in checks):
                label = candidate
                break
            failed_checks += 1
        decided_by = "model"
        overruled = overrule(label, signals, email.sender)
        if overruled is not None:
            label, decided_by = overruled.label, "code"
    return {
        "id": email.id,
        "expected": email.expected,
        "in_spam": email.in_spam,
        "input_sha256": email.input_sha256,
        "label": label,
        "status": "labelled",
        "decided_by": decided_by,
        "model_asked": settled is None,
        "planned_folder": destination(label, in_spam=signals.in_spam_folder),
        "attempts": 1 if settled is None else 0,
        "failed_checks": failed_checks,
        "seconds": round(seconds, 3),
        "model_attempts": [],
        "model_choice": answer_label,
        "confidence": confidence,
        "probabilities": probabilities,
    }


def calibration(asked: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """For each threshold, the share of errors and of correct answers with confidence below it."""
    wrong = [r for r in asked if r["label"] != r["expected"]]
    right = [r for r in asked if r["label"] == r["expected"]]
    return [
        {
            "threshold": t,
            "errors_below": _share(sum(r["confidence"] < t for r in wrong), len(wrong)),
            "correct_below": _share(sum(r["confidence"] < t for r in right), len(right)),
        }
        for t in CALIBRATION
    ]


def first_pass(asked: Sequence[Mapping[str, Any]], total: int) -> list[dict[str, Any]]:
    """For each threshold, how many emails it would settle, and how often those are wrong."""
    rows = []
    for t in FIRST_PASS:
        kept = [r for r in asked if r["confidence"] >= t]
        wrong = sum(r["label"] != r["expected"] for r in kept)
        rows.append(
            {
                "threshold": t,
                "settled": len(kept),
                "coverage_of_asked": _share(len(kept), len(asked)),
                "coverage_of_all": _share(len(kept), total),
                "error_rate": _share(wrong, len(kept)),
            }
        )
    return rows


def confident_misses(asked: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Important or personal emails answered wrongly with confidence at or above `CONFIDENT`."""
    return [
        {k: r[k] for k in ("id", "expected", "label", "confidence")}
        for r in asked
        if r["expected"] in MUST_REACH_OWNER
        and r["label"] != r["expected"]
        and r["confidence"] >= CONFIDENT
    ]


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--name", required=True, help="a name for this run")
    parser.add_argument("--out", required=True, type=Path, help="folder for the results")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--config", type=Path, default=Path("hugo.toml"))
    parser.add_argument(
        "--short-instructions",
        action="store_true",
        help="the skill's one-line description as instructions, for short-context models",
    )
    parser.add_argument("--limit", type=int, default=0, help="score only the first N emails")
    args = parser.parse_args(argv)
    base_url = args.base_url.rstrip("/")
    check_loopback_url(base_url)

    config = load_config(args.config)
    eval_set = load_eval_set(config.paths.eval_dir)
    brain = Brain.open(config.paths.state_db)
    try:
        skill = load_skill(config.paths.skills_dir, SKILL_NAME, owner=brain.owner().display_name)
    finally:
        brain.close()
    triage = question(skill, short=args.short_instructions)
    emails = eval_set.emails[: args.limit] if args.limit else eval_set.emails

    results = []
    start = time.perf_counter()
    for n, email in enumerate(emails, 1):
        result = decide(email, base_url, triage)
        results.append(result)
        mark = "ok" if result["label"] == result["expected"] else "XX"
        conf = "-" if result["confidence"] is None else f"{result['confidence']:.2f}"
        print(
            f"{n:3}/{len(emails)} {mark}  {result['expected']:<15} {result['label']:<15} "
            f"{result['decided_by']:<6} conf {conf:<5} {result['seconds']:.1f}s",
            flush=True,
        )
    total_seconds = time.perf_counter() - start

    asked = [r for r in results if r["model_asked"]]
    record = {
        "name": args.name,
        "base_url": base_url,
        "skill": {"name": skill.name, "version": skill.version},
        "short_instructions": args.short_instructions,
        "question_criteria": triage["criteria"],
        "metrics": compute_metrics(results, total_seconds),
        "model_seconds_per_email": (
            sum(r["seconds"] for r in asked) / len(asked) if asked else None
        ),
        "calibration": calibration(asked),
        "first_pass": first_pass(asked, len(results)),
        "confident_misses": confident_misses(asked),
        "emails": results,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{args.name}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    m = record["metrics"]
    print(
        f"\n{args.name}: {m['correct']}/{m['emails']} = {m['accuracy']:.1%} "
        f"({m['accuracy_low']:.1%}-{m['accuracy_high']:.1%}), missed important "
        f"{m['missed_important']} of {m['important']}, hidden {m['hidden_from_owner']}, "
        f"{m['seconds_per_email']:.2f} s/email, {m['total_seconds']:.0f} s\nsaved {path}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
