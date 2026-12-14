"""Triage eval metrics, computed by code from per-email results. No model judges anything.

Each result is a dict from a saved run (see `run.py`): the owner's `expected` label, Hugo's
`label` (None when the email needs the owner or the model failed), `status`,
`planned_folder`, `in_spam`, and the cost of deciding it.

- accuracy: Hugo's label equals the owner's. unsure, needs_owner, and model errors count as
  wrong.
- missed_important: the owner said important, Hugo said anything else.
- hidden_from_owner: the owner said important or personal, and Hugo would take it out of the
  inbox, into any Hugo/ folder other than Hugo/Rescued, or leave it in the spam folder, which
  also happens to an unsure, needs_owner, or failed answer on mail found there. These are the
  mistakes that keep real mail from the owner. It is computed from each result's planned
  folder, so an old run scored again picks it up without being edited.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hugo.evals.stats import wilson_interval
from hugo.triage.pipeline import RESCUED
from hugo.triage.signals import LABELS

MUST_REACH_OWNER = ("important", "personal")


def outcome(result: Mapping[str, Any]) -> str:
    """Hugo's answer for one email: its label, or needs_owner / model_error when it has none."""
    return str(result["label"]) if result["label"] is not None else str(result["status"])


def is_correct(result: Mapping[str, Any]) -> bool:
    return bool(result["label"] == result["expected"])


def hidden_from_owner(result: Mapping[str, Any]) -> bool:
    if result["expected"] not in MUST_REACH_OWNER:
        return False
    planned = result["planned_folder"]
    if planned is None:
        return bool(result["in_spam"])  # left in the spam folder
    return bool(planned != RESCUED)  # moved out of the inbox into a Hugo/ folder


@dataclass(frozen=True)
class LabelScore:
    label: str
    examples: int  # the owner gave this label
    predicted: int  # Hugo gave this label
    agreed: int

    @property
    def precision(self) -> float | None:
        return self.agreed / self.predicted if self.predicted else None

    @property
    def recall(self) -> float | None:
        return self.agreed / self.examples if self.examples else None


def compute_metrics(results: Sequence[Mapping[str, Any]], total_seconds: float) -> dict[str, Any]:
    """Every metric for one run, as plain JSON values."""
    if not results:
        raise ValueError("no results to score")
    correct = sum(is_correct(r) for r in results)
    low, high = wilson_interval(correct, len(results))
    important = [r for r in results if r["expected"] == "important"]
    must_reach = [r for r in results if r["expected"] in MUST_REACH_OWNER]
    attempts = [a for r in results for a in r["model_attempts"]]
    generation_ms = sum(a["generation_ms"] for a in attempts)
    completion = sum(a["completion_tokens"] for a in attempts)
    prompt_ms = sum(a["prompt_ms"] for a in attempts)
    prompt = sum(a["prompt_tokens"] for a in attempts)
    confusion: dict[str, dict[str, int]] = {}
    for result in results:
        row = confusion.setdefault(result["expected"], {})
        row[outcome(result)] = row.get(outcome(result), 0) + 1
    return {
        "emails": len(results),
        "correct": correct,
        "accuracy": correct / len(results),
        "accuracy_low": low,
        "accuracy_high": high,
        "important": len(important),
        "missed_important": sum(r["label"] != "important" for r in important),
        "must_reach_owner": len(must_reach),
        "hidden_from_owner": sum(hidden_from_owner(r) for r in results),
        "per_label": [score.__dict__ for score in label_scores(results)],
        "confusion": confusion,
        "decided_by_code": sum(r["decided_by"] == "code" for r in results),
        "decided_by_model": sum(r["decided_by"] == "model" for r in results),
        "failed_checks": sum(r["failed_checks"] for r in results),
        "needs_owner": sum(r["status"] == "needs_owner" for r in results),
        "model_errors": sum(r["status"] == "model_error" for r in results),
        "model_calls": len(attempts),
        "total_seconds": total_seconds,
        "seconds_per_email": total_seconds / len(results),
        "output_tokens_per_s": completion / generation_ms * 1000 if generation_ms else None,
        "prompt_tokens_per_s": prompt / prompt_ms * 1000 if prompt_ms else None,
    }


def label_scores(results: Sequence[Mapping[str, Any]]) -> list[LabelScore]:
    expected = Counter(r["expected"] for r in results)
    predicted = Counter(r["label"] for r in results if r["label"] is not None)
    agreed = Counter(r["label"] for r in results if is_correct(r))
    return [LabelScore(label, expected[label], predicted[label], agreed[label]) for label in LABELS]
