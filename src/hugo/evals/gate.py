"""Two runs side by side, and the release gate against the approved baseline.

Both refuse runs that did not score the same labelled emails with the same inputs
(`run.check_comparable`), because their numbers would not mean the same thing.

The gate passes only if, against the baseline, on the same emails:
1. accuracy did not drop (compared as correct counts, so rounding cannot hide a drop);
2. missed_important did not rise;
3. hidden_from_owner did not rise.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hugo.evals.metrics import is_correct, outcome
from hugo.evals.run import check_comparable, ordered_ids, results_by_id
from hugo.evals.stats import PairedComparison, paired_bootstrap


@dataclass(frozen=True)
class Rule:
    name: str
    baseline: int
    candidate: int
    passed: bool
    why: str


@dataclass(frozen=True)
class GateResult:
    baseline_id: str
    candidate_id: str
    rules: tuple[Rule, ...]

    @property
    def passed(self) -> bool:
        return all(rule.passed for rule in self.rules)


@dataclass(frozen=True)
class Changed:
    id: str
    expected: str
    a: str
    b: str


@dataclass(frozen=True)
class Comparison:
    a: Mapping[str, Any]
    b: Mapping[str, Any]
    paired: PairedComparison
    changed: tuple[Changed, ...]


def gate(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> GateResult:
    check_comparable(baseline, candidate)
    old, new = baseline["metrics"], candidate["metrics"]
    total = old["emails"]
    rules = (
        Rule(
            "accuracy did not drop",
            old["correct"],
            new["correct"],
            new["correct"] >= old["correct"],
            f"{new['correct']} of {total} right, against {old['correct']} for the baseline",
        ),
        Rule(
            "missed_important did not rise",
            old["missed_important"],
            new["missed_important"],
            new["missed_important"] <= old["missed_important"],
            f"{new['missed_important']} of {new['important']} important emails missed, "
            f"against {old['missed_important']}",
        ),
        Rule(
            "hidden_from_owner did not rise",
            old["hidden_from_owner"],
            new["hidden_from_owner"],
            new["hidden_from_owner"] <= old["hidden_from_owner"],
            f"{new['hidden_from_owner']} of {new['must_reach_owner']} important or personal "
            f"emails hidden, against {old['hidden_from_owner']}",
        ),
    )
    return GateResult(baseline["id"], candidate["id"], rules)


def compare(a: Mapping[str, Any], b: Mapping[str, Any]) -> Comparison:
    check_comparable(a, b)
    left, right = results_by_id(a), results_by_id(b)
    ids = ordered_ids(a)
    paired = paired_bootstrap(
        {i: [is_correct(left[i])] for i in ids}, {i: [is_correct(right[i])] for i in ids}
    )
    changed = tuple(
        Changed(i, str(left[i]["expected"]), outcome(left[i]), outcome(right[i]))
        for i in ids
        if outcome(left[i]) != outcome(right[i])
    )
    return Comparison(a, b, paired, changed)
