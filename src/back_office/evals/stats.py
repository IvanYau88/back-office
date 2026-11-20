"""Statistics for eval results. Pure functions over plain numbers, unit-tested in isolation."""

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

Z_95 = 1.959963984540054  # two-sided 95 percent normal quantile


def wilson_interval(successes: int, trials: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion.

    Unlike the plain normal interval it stays inside [0, 1] and behaves at 0 and at n successes,
    which matters for small evals.
    """
    if trials <= 0:
        raise ValueError("trials must be positive")
    if not 0 <= successes <= trials:
        raise ValueError("successes must be between 0 and trials")
    p = successes / trials
    z2 = z * z
    denominator = 1 + z2 / trials
    centre = (p + z2 / (2 * trials)) / denominator
    margin = z * math.sqrt(p * (1 - p) / trials + z2 / (4 * trials * trials)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def pass_hat_k(runs_by_case: Mapping[str, Sequence[bool]], k: int) -> float | None:
    """The share of cases whose first `k` runs all passed.

    Cases with fewer than `k` runs are left out. Returns None when no case has `k` runs.
    """
    if k <= 0:
        raise ValueError("k must be positive")
    eligible = [runs[:k] for runs in runs_by_case.values() if len(runs) >= k]
    if not eligible:
        return None
    return sum(all(runs) for runs in eligible) / len(eligible)


def percentile(values: Sequence[float], q: float) -> float:
    """The q-th percentile (0 to 100) with linear interpolation between closest ranks.

    This is the common "inclusive" definition (numpy's default, Excel's PERCENTILE.INC).
    """
    if not values:
        raise ValueError("no values")
    if not 0 <= q <= 100:
        raise ValueError("q must be between 0 and 100")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    lower = math.floor(position)
    upper = math.ceil(position)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


@dataclass(frozen=True)
class PairedComparison:
    """Model A minus model B on the same cases.

    Each case contributes the difference of its two pass rates over its runs.
    """

    cases: int
    rate_a: float
    rate_b: float
    a_better: int  # cases where A passed more of its runs than B
    b_better: int
    low: float  # 95 percent bootstrap interval for rate_a - rate_b
    high: float

    @property
    def difference(self) -> float:
        return self.rate_a - self.rate_b

    @property
    def beyond_noise(self) -> bool:
        """True when the interval excludes zero: the gap is bigger than run-to-run noise."""
        return self.low > 0 or self.high < 0


def paired_bootstrap(
    a: Mapping[str, Sequence[bool]],
    b: Mapping[str, Sequence[bool]],
    *,
    resamples: int = 10_000,
    seed: int = 0,
) -> PairedComparison:
    """Paired bootstrap over cases for two models' pass/fail runs.

    Only cases both models ran are compared. Cases, not runs, are resampled, because runs of the
    same case are correlated. The seed makes the report reproducible.
    """
    shared = sorted(case for case in a.keys() & b.keys() if a[case] and b[case])
    if not shared:
        raise ValueError("the two models share no cases")
    rates_a = [sum(a[case]) / len(a[case]) for case in shared]
    rates_b = [sum(b[case]) / len(b[case]) for case in shared]
    diffs = [x - y for x, y in zip(rates_a, rates_b, strict=True)]
    n = len(diffs)
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(resamples))
    return PairedComparison(
        cases=n,
        rate_a=sum(rates_a) / n,
        rate_b=sum(rates_b) / n,
        a_better=sum(d > 0 for d in diffs),
        b_better=sum(d < 0 for d in diffs),
        low=percentile(means, 2.5),
        high=percentile(means, 97.5),
    )
