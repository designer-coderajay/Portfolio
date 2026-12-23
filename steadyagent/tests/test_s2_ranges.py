"""Step 2, criteria 10 to 16: the ranges are right as often as they claim.

Coverage is calculated exactly, by adding up the chance of every possible outcome. Nothing here is
simulated and nothing needs SciPy: its reference values are in `scipy_ranges.json`.
"""

import json
import math
from collections.abc import Callable, Sequence
from functools import cache, partial
from itertools import combinations, combinations_with_replacement
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steadyagent.intervals import Rate, average_rate, high_end, low_end, task_rate

TABLE = json.loads(Path(__file__).with_name("scipy_ranges.json").read_text())
TOLERANCE = 1e-9
CLAIMED = 0.95 - TOLERANCE

RateOf = Callable[[Sequence[int], Sequence[int]], Rate]
Chances = list[float]  # the chance of 0, 1, 2, ... passes


# --- Criteria 10 and 11 ---


def exact_range(x: float, trials: int) -> tuple[float, float]:
    return low_end(x, trials), high_end(x, trials)


def test_s2_c10_the_range_matches_scipy() -> None:
    rows = TABLE["rows"]
    assert len(rows) >= 200
    assert {1, 10_000} <= {trials for trials, *_ in rows}
    assert any(x % 1 for _, x, *_ in rows)
    for trials, x, low, high in rows:
        assert exact_range(x, trials) == pytest.approx((low, high), abs=1e-8), (trials, x)
        if x in (0, trials):
            assert (low, high)[x == trials] == exact_range(x, trials)[x == trials] == x / trials


def test_s2_c10_the_examples_in_the_spec() -> None:
    assert exact_range(10, 10) == pytest.approx((0.692, 1), abs=6e-4)
    assert exact_range(0, 10) == pytest.approx((0, 0.309), abs=6e-4)
    assert exact_range(16, 20) == pytest.approx((0.563, 0.943), abs=6e-4)
    assert exact_range(3, 3) == pytest.approx((0.29, 1), abs=6e-3)


@given(st.integers(1, 10_000), st.floats(0, 1), st.floats(0, 1))
def test_s2_c10_any_range_holds_its_own_rate_and_moves_with_it(
    trials: int, first: float, second: float
) -> None:
    less, more = sorted((first * trials, second * trials))
    (low, high), (later_low, later_high) = exact_range(less, trials), exact_range(more, trials)
    assert 0 <= low <= less / trials <= high <= 1
    assert low <= later_low + 1e-10
    assert high <= later_high + 1e-10


@pytest.mark.parametrize("x", [5e-324, 1e-310, 1e-300, 1e-20, 1e-10, 1e-9, 1e-6])
@pytest.mark.parametrize("trials", [1, 10, 10_000])
def test_s2_c10_a_tiny_x_does_not_fail(x: float, trials: int) -> None:
    assert low_end(x, trials) == pytest.approx(0, abs=1e-12)
    assert high_end(x, trials) == pytest.approx(high_end(0, trials), abs=1e-6)


def test_s2_c11_all_k_estimates_equal_counting_every_choice() -> None:
    for runs in range(1, 9):
        for passed in range(runs + 1):
            passes = [True] * passed + [False] * (runs - passed)
            for k in range(1, runs + 1):
                choices = [all(choice) for choice in combinations(passes, k)]
                expected = sum(choices) / len(choices)
                assert task_rate(passed, 0, runs, k).estimate == pytest.approx(expected, abs=1e-15)


@pytest.mark.parametrize("k", [2, 4, 5, 7, 10])
def test_s2_c11_any_k_is_used_as_given(k: int) -> None:
    passed, runs = [9, 10, 4], 10
    estimates = [
        sum(all(choice) for choice in combinations([True] * c + [False] * (runs - c), k))
        / math.comb(runs, k)
        for c in passed
    ]
    mean = math.fsum(estimates) / 3
    for in_general, trials in ((False, 3 * (runs // k)), (True, 3)):
        rate = average_rate(passed, [0, 0, 0], runs, k, in_general=in_general)
        expected = (mean, *exact_range(mean * trials, trials))
        assert (rate.estimate, rate.low, rate.high) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("k", [5, 10])
def test_s2_c13_these_tasks_are_covered_for_a_larger_k(k: int) -> None:
    for rates in these_tasks(10).values():
        truth = math.fsum(rate**k for rate in rates) / 10
        tasks = [binomial(rate, 10) for rate in rates]
        assert coverage_and_width(ours(10, k, False), tasks, truth, k)[0] >= CLAIMED


@st.composite
def results(draw: st.DrawFn) -> tuple[list[int], list[int], int, int]:
    runs = draw(st.integers(1, 40))
    passed = draw(st.lists(st.integers(0, runs), min_size=1, max_size=12))
    undecided = [draw(st.integers(0, runs - count)) for count in passed]
    return passed, undecided, runs, draw(st.integers(1, runs))


@given(results())
def test_s2_c11_no_estimate_is_outside_its_own_range(
    given_results: tuple[list[int], list[int], int, int],
) -> None:
    passed, undecided, runs, k = given_results
    rates = [
        task_rate(passed[0], undecided[0], runs, k),
        average_rate(passed, undecided, runs, k),
        average_rate(passed, undecided, runs, k, in_general=True),
    ]
    for rate in rates:
        assert 0 <= rate.low <= rate.estimate <= rate.high <= 1


# --- Exact coverage ---


def binomial(rate: float, runs: int) -> Chances:
    return [math.comb(runs, c) * rate**c * (1 - rate) ** (runs - c) for c in range(runs + 1)]


def beta_binomial(a: float, b: float, runs: int) -> Chances:
    def log_beta(a: float, b: float) -> float:
        return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)

    return [
        math.comb(runs, c) * math.exp(log_beta(a + c, b + runs - c) - log_beta(a, b))
        for c in range(runs + 1)
    ]


def mixed(share: float, first: Chances, second: Chances) -> Chances:
    return [share * a + (1 - share) * b for a, b in zip(first, second, strict=True)]


def undecided_among(passed: int, runs: int, half: bool) -> int:
    return math.ceil((runs - passed) / 2) if half else 0


def scores(runs: int, k: int, half: bool) -> list[int]:
    """What a task adds to the total for 0, 1, 2, ... passes: C(c, k).

    With `half`, half of the task's failures, rounded up, are undecided and count as passes here.
    """
    return [math.comb(c + undecided_among(c, runs, half), k) for c in range(runs + 1)]


def spread_of_totals(tasks: Sequence[Chances], k: int, half: bool) -> dict[int, float]:
    """The chance of every possible total."""
    totals = {0: 1.0}
    for chances in tasks:
        after: dict[int, float] = {}
        for total, chance in totals.items():
            for score, extra in zip(scores(len(chances) - 1, k, half), chances, strict=True):
                if extra:
                    after[total + score] = after.get(total + score, 0.0) + chance * extra
        totals = after
    assert math.fsum(totals.values()) == pytest.approx(1, abs=1e-12)
    return totals


@cache
def an_outcome_for(count: int, runs: int, k: int, half: bool) -> dict[int, tuple[int, ...]]:
    """For every possible total, passes per task that lead to it."""
    outcomes: dict[int, tuple[int, ...]] = {0: ()}
    for _ in range(count):
        after: dict[int, tuple[int, ...]] = {}
        for total, passed in outcomes.items():
            for c, score in enumerate(scores(runs, k, half)):
                after.setdefault(total + score, (*passed, c))
        outcomes = after
    return outcomes


def coverage_and_width(
    rate_of: RateOf, tasks: Sequence[Chances], truth: float, k: int, half: bool = False
) -> tuple[float, float]:
    """The chance that the range holds the true rate, and the mean width of the range.

    With `half`, half of each task's failures, rounded up, are undecided. The first criterion 16
    test shows that the low end depends on the passes only, and the high end on passes plus
    undecided. So the chance of missing at each end can be added up by itself.
    """
    runs = len(tasks[0]) - 1

    def rates(half_in_total: bool) -> list[tuple[float, Rate]]:
        outcomes = an_outcome_for(len(tasks), runs, k, half_in_total)
        found = []
        for total, chance in spread_of_totals(tasks, k, half_in_total).items():
            passed = outcomes[total]
            undecided = tuple(undecided_among(c, runs, half) for c in passed)
            found.append((chance, rate_of(passed, undecided)))
        return found

    by_passes = rates(False)
    by_passes_and_undecided = rates(True) if half else by_passes
    too_high = math.fsum(chance for chance, rate in by_passes if rate.low > truth + 1e-12)
    too_low = math.fsum(
        chance for chance, rate in by_passes_and_undecided if rate.high < truth - 1e-12
    )
    width = math.fsum(chance * rate.high for chance, rate in by_passes_and_undecided)
    width -= math.fsum(chance * rate.low for chance, rate in by_passes)
    return 1 - too_high - too_low, width


@cache
def library(
    passed: tuple[int, ...], undecided: tuple[int, ...], runs: int, k: int, in_general: bool
) -> Rate:
    return average_rate(passed, undecided, runs, k, in_general=in_general)


def ours(runs: int, k: int, in_general: bool) -> RateOf:
    return lambda passed, undecided: library(tuple(passed), tuple(undecided), runs, k, in_general)


def these_tasks(count: int) -> dict[str, list[float]]:
    return {
        "all 90%": [0.9] * count,
        "10% to 90%": [0.1 + 0.8 * i / (count - 1) for i in range(count)],
        "one never": [1.0] * (count - 1) + [0.0],
        "one 20%": [0.99] * (count - 1) + [0.2],
    }


def tasks_in_general(runs: int, k: int) -> dict[str, tuple[Chances, float]]:
    """For each way to draw a task: the chance of each number of passes, and the true rate."""
    at = partial(binomial, runs=runs)
    return {
        "90%": (at(0.9), 0.9**k),
        "Beta(2, 1)": (beta_binomial(2, 1, runs), 2 / (2 + k)),
        "Beta(0.5, 0.5)": (beta_binomial(0.5, 0.5, runs), {1: 0.5, 3: 0.3125}[k]),
        "10% never": (mixed(0.9, at(1.0), at(0.0)), 0.9),
        "5% at 20%": (mixed(0.95, at(0.99), at(0.2)), 0.95 * 0.99**k + 0.05 * 0.2**k),
    }


def coverage_of_every_case(
    method: Callable[[int, int, bool], RateOf], count: int, runs: int, k: int, half: bool = False
) -> dict[str, float]:
    found = {}
    for name, rates in these_tasks(count).items():
        truth = math.fsum(rate**k for rate in rates) / count
        tasks = [binomial(rate, runs) for rate in rates]
        found[name], _ = coverage_and_width(method(runs, k, False), tasks, truth, k, half)
    for name, (chances, truth) in tasks_in_general(runs, k).items():
        found[f"general, {name}"], _ = coverage_and_width(
            method(runs, k, True), [chances] * count, truth, k, half
        )
    return found


def one_task_coverage(rate_of: Callable[[int], Rate], truth: float, runs: int, k: int) -> float:
    kept = 0.0
    for passed, chance in enumerate(binomial(truth, runs)):
        rate = rate_of(passed)
        kept += chance * (rate.low - 1e-12 <= truth**k <= rate.high + 1e-12)
    return kept


PERCENT = [percent / 100 for percent in range(1, 100)]
DESIGNS = [(count, runs, k) for count in (3, 10, 20) for runs in (5, 10) for k in (1, 3)]


@pytest.mark.parametrize("runs", [3, 5, 10, 20])
def test_s2_c12_one_task_is_covered(runs: int) -> None:
    for k in (1, 3):
        rates = [task_rate(passed, 0, runs, k) for passed in range(runs + 1)]
        lowest = min(one_task_coverage(rates.__getitem__, truth, runs, k) for truth in PERCENT)
        assert lowest >= CLAIMED


@pytest.mark.parametrize(("count", "runs", "k"), DESIGNS)
def test_s2_c13_many_tasks_are_covered(count: int, runs: int, k: int) -> None:
    found = coverage_of_every_case(ours, count, runs, k)
    assert len(found) == 9
    assert min(found.values()) >= CLAIMED, found


def test_s2_c16_undecided_runs_count_as_failed_below_and_passed_above() -> None:
    checked = 0
    for runs in range(1, 5):
        one_task = [(c, u) for c in range(runs + 1) for u in range(runs + 1 - c)]
        for count in range(1, 4):
            for tasks in combinations_with_replacement(one_task, count):
                passed, undecided = tuple(c for c, _ in tasks), tuple(u for _, u in tasks)
                most, none = tuple(c + u for c, u in tasks), (0,) * count
                for k in range(1, runs + 1):
                    for in_general in (False, True):
                        rate = library(passed, undecided, runs, k, in_general)
                        assert rate.low == library(passed, none, runs, k, in_general).low
                        assert rate.high == library(most, none, runs, k, in_general).high
                        checked += 1
                    if count == 1:
                        single = task_rate(passed[0], undecided[0], runs, k)
                        assert single.low == task_rate(passed[0], 0, runs, k).low
                        assert single.high == task_rate(most[0], 0, runs, k).high
    assert checked > 5000


@pytest.mark.parametrize(("count", "runs", "k"), DESIGNS)
def test_s2_c16_half_the_failures_undecided_are_covered(count: int, runs: int, k: int) -> None:
    found = coverage_of_every_case(ours, count, runs, k, half=True)
    assert min(found.values()) >= CLAIMED, found


def test_s2_c13_lowest_coverage_is_the_one_scipy_gave() -> None:
    """The coordinator's own SciPy calculation gave 0.9557, for all tasks at 90%."""
    found = coverage_of_every_case(ours, 10, 10, 1)
    assert min(found, key=found.__getitem__) == "all 90%"
    assert found["all 90%"] == pytest.approx(0.9557, abs=5e-5)


def test_s2_c14_pooling_runs_for_tasks_in_general_is_caught() -> None:
    chances, truth = tasks_in_general(10, 1)["10% never"]
    coverage, _ = coverage_and_width(ours(10, 1, False), [chances] * 20, truth, 1)
    assert coverage < 0.85
    assert coverage == pytest.approx(0.285, abs=5e-4)


WIDTHS = [  # true rate, k, in general, widest allowed, what SciPy gave
    (0.8, 1, False, 0.120, 0.1149),
    (0.9, 3, False, 0.24, 0.2351),
    (0.9, 1, True, 0.31, 0.3033),
    (0.9, 3, True, 0.42, 0.4103),
]


@pytest.mark.parametrize(("truth", "k", "in_general", "widest", "scipy"), WIDTHS)
def test_s2_c15_ranges_are_not_needlessly_wide(
    truth: float, k: int, in_general: bool, widest: float, scipy: float
) -> None:
    tasks = [binomial(truth, 10)] * 20
    _, width = coverage_and_width(ours(10, k, in_general), tasks, truth**k, k)
    assert width <= widest
    assert width == pytest.approx(scipy, abs=5e-5)


# --- The checks above catch methods that are wrong ---


def test_s2_c12_the_check_catches_a_wilson_range() -> None:
    def wilson(passed: int, runs: int = 10, z: float = 1.959964) -> Rate:
        middle = (passed + z * z / 2) / (runs + z * z)
        half = z / (runs + z * z) * math.sqrt(passed * (runs - passed) / runs + z * z / 4)
        return Rate(passed / runs, middle - half, middle + half)

    assert min(one_task_coverage(wilson, truth, 10, 1) for truth in PERCENT) < 0.91


def test_s2_c13_the_check_catches_a_t_range() -> None:
    def t_range(runs: int, k: int, in_general: bool) -> RateOf:
        def rate_of(passed: Sequence[int], _: Sequence[int]) -> Rate:
            scores = [math.comb(c, k) / math.comb(runs, k) for c in passed]
            mean = math.fsum(scores) / len(scores)
            variance = math.fsum((score - mean) ** 2 for score in scores) / (len(scores) - 1)
            half = 2.262 * math.sqrt(variance / len(scores))
            return Rate(mean, mean - half, mean + half)

        return rate_of

    assert min(coverage_of_every_case(t_range, 10, 5, 1).values()) < 0.9


def test_s2_c15_the_check_catches_a_range_that_says_nothing() -> None:
    def everything(passed: Sequence[int], undecided: Sequence[int]) -> Rate:
        return Rate(0.5, 0, 1)

    coverage, width = coverage_and_width(everything, [binomial(0.8, 10)] * 20, 0.8, 1)
    assert coverage == pytest.approx(1)  # so coverage alone would accept it
    assert width > max(widest for *_, widest, _ in WIDTHS)


def test_s2_c16_the_check_catches_dropping_undecided_runs() -> None:
    """Leave undecided runs out, for one task, where half the failures are undecided."""

    def dropped(passed: int, runs: int = 20) -> Rate:
        undecided = math.ceil((runs - passed) / 2)
        return task_rate(passed, 0, runs - undecided, 1)

    assert min(one_task_coverage(dropped, truth, 20, 1) for truth in PERCENT) < 0.9
