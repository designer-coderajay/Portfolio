"""How often something succeeds, with a 95% range that says how unsure the number is."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache

_TAIL = 0.025  # left out at each end of a 95% range


@dataclass(frozen=True, slots=True)
class Rate:
    """An estimated rate from 0 to 1 and the two ends of its 95% range.

    Undecided runs count as failed in `estimate` and `low`, and as passed in `high`.
    """

    estimate: float
    low: float
    high: float


def task_rate(passed: int, undecided: int, runs: int, k: int) -> Rate:
    """How often would `k` runs of one task all pass? With `k` of 1: how often does it pass?

    Undecided runs count as failed for the estimate and the low end, and as passed for the high end.
    """
    estimate = math.comb(passed, k) / math.comb(runs, k)
    low = low_end(passed, runs) ** k
    return Rate(estimate, min(low, estimate), high_end(passed + undecided, runs) ** k)


def average_rate(
    passed: Sequence[int], undecided: Sequence[int], runs: int, k: int, *, in_general: bool = False
) -> Rate:
    """The same, averaged over tasks with `runs` runs each. The sequences hold one count per task.

    The range is about exactly these tasks. With `in_general` it is about all tasks of the kind
    these were drawn from at random, so each task counts as a single trial.
    """

    def mean(counts: Sequence[int]) -> Fraction:
        return Fraction(sum(math.comb(count, k) for count in counts), len(counts) * all_choices)

    all_choices = math.comb(runs, k)
    trials = len(passed) if in_general else len(passed) * (runs // k)
    least = mean(passed)
    most = mean([p + u for p, u in zip(passed, undecided, strict=True)])
    return Rate(float(least), low_end(least * trials, trials), high_end(most * trials, trials))


def high_end(x: float | Fraction, trials: int) -> float:
    """The high end of the 95% Clopper-Pearson range for `x` successes in `trials`."""
    return 1 - low_end(trials - x, trials)


@lru_cache(maxsize=4096)  # many tasks often have the same few counts
def low_end(x: float | Fraction, trials: int) -> float:
    """The low end of the same range. `x` need not be whole.

    This is the rate below which Beta(x, trials - x + 1) has 2.5% of its weight. Newton's method
    finds it fast. Any step that would leave the bracket, and every step after the first 20, halves
    the bracket instead, so the loop always ends close enough.
    """
    if x < 1e-9:  # the low end is then below 1e-1000, too small for a float
        return 0.0
    a, b = float(x), float(trials - x + 1)
    scale = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    low, high = 0.0, a / (a + b)  # more than 2.5% of the weight is always below the mean
    point = high
    for step in range(70):
        # The density times point * (1 - point). Dividing by `a` gives the weight below the point.
        density = math.exp(scale + a * math.log(point) + b * math.log1p(-point))
        excess = density * _fraction(point, a, b) / a - _TAIL
        if excess > 0:
            high = point
        else:
            low = point
        before = point
        if density > 0:
            point -= excess * before * (1 - before) / density
        if step >= 20 or not low < point < high:
            point = (low + high) / 2
        if abs(point - before) <= 1e-12 * before or high - low < 1e-14:
            break
    return point


def _fraction(p: float, a: float, b: float) -> float:
    """The continued fraction in the incomplete beta function (Lentz's method).

    See https://dlmf.nist.gov/8.17#v. It needs some hundred terms at 10,000 trials.
    """
    c, d = 1.0, 1 / (1 - (a + b) * p / (a + 1))
    total = d
    for m in range(1, 10_000):
        for term in (
            m * (b - m) * p / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * p / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            c, d = 1 + term / c, 1 / (1 + term * d)
            total *= c * d
        if abs(c * d - 1) < 1e-15:
            break
    return total
