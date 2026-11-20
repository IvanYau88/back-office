import pytest

from back_office.evals.stats import (
    paired_bootstrap,
    pass_hat_k,
    percentile,
    wilson_interval,
)


@pytest.mark.parametrize(
    ("successes", "trials", "low", "high"),
    [
        # Reference values computed from the Wilson score formula with z = 1.96.
        (5, 10, 0.2366, 0.7634),
        (0, 10, 0.0, 0.2775),
        (10, 10, 0.7225, 1.0),
        (81, 100, 0.7222, 0.8749),
        (1, 1, 0.2065, 1.0),
    ],
)
def test_wilson_interval_matches_reference_values(
    successes: int, trials: int, low: float, high: float
) -> None:
    got_low, got_high = wilson_interval(successes, trials)
    assert got_low == pytest.approx(low, abs=1e-4)
    assert got_high == pytest.approx(high, abs=1e-4)


def test_wilson_interval_contains_the_point_estimate_and_narrows_with_more_trials() -> None:
    small = wilson_interval(7, 10)
    large = wilson_interval(70, 100)
    assert small[0] < 0.7 < small[1]
    assert large[0] < 0.7 < large[1]
    assert large[1] - large[0] < small[1] - small[0]


@pytest.mark.parametrize(("successes", "trials"), [(0, 0), (-1, 5), (6, 5)])
def test_wilson_interval_rejects_bad_counts(successes: int, trials: int) -> None:
    with pytest.raises(ValueError, match=r"trials|successes"):
        wilson_interval(successes, trials)


def test_pass_hat_k_counts_cases_that_pass_every_run() -> None:
    runs = {
        "a": [True, True, True],
        "b": [True, False, True],
        "c": [False, False, False],
        "d": [True, True, True],
    }
    assert pass_hat_k(runs, 3) == 0.5
    assert pass_hat_k(runs, 1) == 0.75


def test_pass_hat_k_uses_the_first_k_runs_and_skips_short_cases() -> None:
    runs = {"a": [True, True, False], "b": [True]}
    assert pass_hat_k(runs, 2) == 1.0  # b has too few runs; a passes its first two
    assert pass_hat_k({"b": [True]}, 2) is None


def test_pass_hat_k_rejects_k_below_one() -> None:
    with pytest.raises(ValueError, match="k must be positive"):
        pass_hat_k({"a": [True]}, 0)


def test_percentile_interpolates_between_ranks() -> None:
    values = [4.0, 1.0, 3.0, 2.0]
    assert percentile(values, 50) == pytest.approx(2.5)
    assert percentile(values, 90) == pytest.approx(3.7)
    assert percentile(values, 0) == 1.0
    assert percentile(values, 100) == 4.0
    assert percentile([7.0], 90) == 7.0


@pytest.mark.parametrize(("values", "q"), [([], 50), ([1.0], -1), ([1.0], 101)])
def test_percentile_rejects_bad_input(values: list[float], q: float) -> None:
    with pytest.raises(ValueError, match=r"no values|q must be"):
        percentile(values, q)


def test_paired_bootstrap_identical_models_show_no_gap() -> None:
    runs = {f"c{i}": [i % 2 == 0, True, i % 3 == 0] for i in range(12)}
    result = paired_bootstrap(runs, runs)
    assert result.difference == 0
    assert (result.low, result.high) == (0, 0)
    assert not result.beyond_noise
    assert (result.a_better, result.b_better) == (0, 0)


def test_paired_bootstrap_detects_a_clear_gap() -> None:
    a = {f"c{i}": [True] * 5 for i in range(20)}
    b = {f"c{i}": [False] * 5 for i in range(20)}
    result = paired_bootstrap(a, b)
    assert result.difference == 1.0
    assert result.beyond_noise
    assert result.a_better == 20
    reverse = paired_bootstrap(b, a)
    assert reverse.difference == -1.0
    assert reverse.beyond_noise


def test_paired_bootstrap_calls_a_small_mixed_gap_noise() -> None:
    # A wins two cases, B wins one, out of ten: not a gap worth trusting.
    a = {f"c{i}": [True] * 5 for i in range(10)}
    b = {**a, "c0": [False] * 5, "c1": [False] * 5}
    a = {**a, "c2": [False] * 5}
    result = paired_bootstrap(a, b)
    assert result.difference == pytest.approx(0.1)
    assert result.low < 0 < result.high
    assert not result.beyond_noise
    assert (result.a_better, result.b_better) == (2, 1)


def test_paired_bootstrap_compares_shared_cases_only_and_is_reproducible() -> None:
    a = {"x": [True, False], "y": [True, True], "only_a": [False]}
    b = {"x": [False, False], "y": [True, False], "only_b": [True]}
    first = paired_bootstrap(a, b, seed=7)
    assert first.cases == 2
    assert first.rate_a == pytest.approx(0.75)
    assert first.rate_b == pytest.approx(0.25)
    assert paired_bootstrap(a, b, seed=7) == first


def test_paired_bootstrap_needs_shared_cases() -> None:
    with pytest.raises(ValueError, match="share no cases"):
        paired_bootstrap({"a": [True]}, {"b": [True]})
