"""Scoring rules and tests for interval and probability forecasts, in plain Python.

Pinball (quantile) loss, band coverage with Kupiec's unconditional and Christoffersen's
independence and conditional-coverage tests, Brier and Brier skill scores, and the
Diebold-Mariano test of equal loss using the Newey-West t already in `volatility.py`, and a
paired moving-block bootstrap for intervals on relative loss changes.
Research only: a score here describes past simulated forecasts, not future accuracy.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from math import erfc, exp, floor, log, sqrt

from packages.forecasting.volatility import newey_west_t


def quantile(sorted_values: Sequence[float], level: float) -> float:
    """Linear-interpolation empirical quantile (Hyndman-Fan type 7) of sorted values."""
    if not sorted_values:
        raise ValueError("No values")
    if not 0 <= level <= 1:
        raise ValueError("Quantile level must be in [0, 1]")
    position = (len(sorted_values) - 1) * level
    lower = floor(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * weight


def pinball(outcome: float, forecast: float, level: float) -> float:
    """Quantile loss: level * miss above, (1 - level) * miss below; zero when exact."""
    miss = outcome - forecast
    return level * miss if miss >= 0 else (level - 1) * miss


def chi2_sf(statistic: float, dof: int) -> float:
    """Upper-tail probability of a chi-square with 1 or 2 degrees of freedom."""
    if statistic <= 0:
        return 1.0
    if dof == 1:
        return erfc(sqrt(statistic / 2))
    if dof == 2:
        return exp(-statistic / 2)
    raise ValueError("Only 1 or 2 degrees of freedom are supported")


def _xlogy(x: float, y: float) -> float:
    return 0.0 if x == 0 else x * log(y)


@dataclass(frozen=True)
class CoverageTest:
    count: int
    misses: int
    nominal: float  # intended coverage, e.g. 0.95
    coverage: float
    kupiec_lr: float
    kupiec_p: float
    christoffersen_lr: float | None  # independence; None when a state never occurs
    christoffersen_p: float | None
    conditional_lr: float | None
    conditional_p: float | None


def coverage_test(misses: Sequence[bool], nominal: float) -> CoverageTest:
    """Kupiec POF and Christoffersen tests on a miss sequence (True = outside the band)."""
    n = len(misses)
    if n == 0 or not 0 < nominal < 1:
        raise ValueError("Need misses and a nominal coverage in (0, 1)")
    x = sum(misses)
    p = 1 - nominal
    observed = x / n
    kupiec = -2 * (_xlogy(n - x, 1 - p) + _xlogy(x, p)
                   - _xlogy(n - x, 1 - observed) - _xlogy(x, observed))
    kupiec = max(kupiec, 0.0)
    counts = {(a, b): 0 for a in (False, True) for b in (False, True)}
    for previous, current in zip(misses, misses[1:], strict=False):
        counts[(previous, current)] += 1
    n00, n01 = counts[(False, False)], counts[(False, True)]
    n10, n11 = counts[(True, False)], counts[(True, True)]
    independence: float | None = None
    if n00 + n01 > 0 and n10 + n11 > 0:
        pi01 = n01 / (n00 + n01)
        pi11 = n11 / (n10 + n11)
        pi = (n01 + n11) / (n00 + n01 + n10 + n11)
        independence = max(-2 * (_xlogy(n00 + n10, 1 - pi) + _xlogy(n01 + n11, pi)
                                 - _xlogy(n00, 1 - pi01) - _xlogy(n01, pi01)
                                 - _xlogy(n10, 1 - pi11) - _xlogy(n11, pi11)), 0.0)
    conditional = None if independence is None else kupiec + independence
    return CoverageTest(
        count=n, misses=x, nominal=nominal, coverage=1 - observed,
        kupiec_lr=kupiec, kupiec_p=chi2_sf(kupiec, 1),
        christoffersen_lr=independence,
        christoffersen_p=None if independence is None else chi2_sf(independence, 1),
        conditional_lr=conditional,
        conditional_p=None if conditional is None else chi2_sf(conditional, 2),
    )


def brier(probabilities: Sequence[float], outcomes: Sequence[bool]) -> float:
    if not probabilities or len(probabilities) != len(outcomes):
        raise ValueError("Need matching, non-empty probabilities and outcomes")
    return sum((p - float(o)) ** 2 for p, o in zip(probabilities, outcomes, strict=True)) / len(
        probabilities)


def brier_skill(model: float, reference: float) -> float | None:
    """1 - model/reference: positive is better than the reference, None if undefined."""
    return None if reference <= 0 else 1 - model / reference


def newey_west_lags(count: int) -> int:
    """The usual automatic bandwidth floor(4 (T/100)^(2/9))."""
    return max(1, int(floor(4 * (count / 100) ** (2 / 9))))


@dataclass(frozen=True)
class DieboldMariano:
    count: int
    mean_difference: float  # model loss minus reference loss: negative favours the model
    t: float | None
    p_two_sided: float | None
    lags: int


def diebold_mariano(model_losses: Sequence[float],
                    reference_losses: Sequence[float]) -> DieboldMariano:
    """Equal-loss test with a Newey-West variance (losses of volatile days are autocorrelated)."""
    if len(model_losses) != len(reference_losses) or not model_losses:
        raise ValueError("Need matching, non-empty loss series")
    differences = [a - b for a, b in zip(model_losses, reference_losses, strict=True)]
    lags = newey_west_lags(len(differences))
    t = newey_west_t(differences, lags)
    return DieboldMariano(
        count=len(differences), mean_difference=sum(differences) / len(differences),
        t=t, p_two_sided=None if t is None else erfc(abs(t) / sqrt(2)), lags=lags,
    )


def block_bootstrap_ratio(model: Sequence[float], reference: Sequence[float], *,
                          block: int = 20, draws: int = 2000, seed: int = 0,
                          level: float = 0.95) -> tuple[float, float] | None:
    """Interval for mean(model) / mean(reference) - 1 from a circular moving-block bootstrap.

    Days are resampled in paired blocks so volatility clustering stays inside each block. A
    negative change means the model's loss is lower. None when the reference mean is not
    positive in every draw or there are too few days.
    """
    n = len(model)
    if n != len(reference) or n < 2 * block:
        return None
    # Seeded resampling for statistics, not security.
    rng = random.Random(seed)  # nosec B311
    blocks = -(-n // block)
    changes: list[float] = []
    for _ in range(draws):
        total_model = total_reference = 0.0
        for _ in range(blocks):
            start = rng.randrange(n)
            for offset in range(block):
                at = (start + offset) % n
                total_model += model[at]
                total_reference += reference[at]
        if total_reference <= 0:
            return None
        changes.append(total_model / total_reference - 1)
    changes.sort()
    tail = (1 - level) / 2
    return quantile(changes, tail), quantile(changes, 1 - tail)
