"""Scoring math checked against values worked out by hand."""

from math import erfc, exp, isclose, log, sqrt

import pytest

from packages.forecasting.scoring import (
    block_bootstrap_ratio,
    brier,
    brier_skill,
    chi2_sf,
    coverage_test,
    diebold_mariano,
    newey_west_lags,
    pinball,
    quantile,
)
from packages.forecasting.volatility import qlike


def test_type7_quantile_interpolates_between_order_statistics():
    values = [1.0, 2.0, 3.0, 4.0]
    assert quantile(values, 0.0) == 1.0 and quantile(values, 1.0) == 4.0
    assert quantile(values, 0.25) == 1.75  # position 3 * 0.25 = 0.75
    assert quantile(values, 0.5) == 2.5
    with pytest.raises(ValueError):
        quantile([], 0.5)


def test_pinball_weights_misses_by_side():
    assert isclose(pinball(10.0, 8.0, 0.9), 1.8)  # under-forecast: 0.9 * 2
    assert isclose(pinball(6.0, 8.0, 0.9), 0.2)  # over-forecast: 0.1 * 2
    assert pinball(8.0, 8.0, 0.25) == 0.0
    assert isclose(pinball(6.0, 8.0, 0.5), 1.0)  # half the absolute error at the median


def test_kupiec_matches_the_hand_computed_likelihood_ratio():
    # n = 100, x = 10 misses of a 95% band:
    # LR = -2[90(-0.0512933) + 10(-2.9957323) - 90(-0.1053605) - 10(-2.3025851)] = 4.130844
    misses = [True] * 10 + [False] * 90
    test = coverage_test(misses, 0.95)
    expected = -2 * (90 * log(0.95) + 10 * log(0.05) - 90 * log(0.9) - 10 * log(0.1))
    assert isclose(expected, 4.130844, rel_tol=1e-6)
    assert isclose(test.kupiec_lr, expected) and test.coverage == 0.9 and test.misses == 10
    assert isclose(test.kupiec_p, erfc(sqrt(expected / 2)))
    assert isclose(test.kupiec_p, 0.04211, abs_tol=2e-5)
    exact = coverage_test([True] * 5 + [False] * 95, 0.95)
    assert exact.kupiec_lr == 0.0 and exact.kupiec_p == 1.0


def test_christoffersen_is_zero_without_clustering_and_positive_with_it():
    # Transitions F F T T F F F T F F: n00=4, n01=2, n10=2, n11=1 -> pi01 = pi11 = pi = 1/3.
    independent = coverage_test([False, False, True, True, False, False, False, True, False,
                                 False], 0.9)
    assert independent.christoffersen_lr is not None
    assert isclose(independent.christoffersen_lr, 0.0, abs_tol=1e-12)
    # F F F F T T T F F F: n00=5, n01=1, n10=1, n11=2 -> LR = 2.231436 (worked by hand).
    clustered = coverage_test([False] * 4 + [True] * 3 + [False] * 3, 0.9)
    expected = -2 * (6 * log(2 / 3) + 3 * log(1 / 3) - 5 * log(5 / 6) - log(1 / 6)
                     - log(1 / 3) - 2 * log(2 / 3))
    assert isclose(expected, 2.231436, rel_tol=1e-6)
    assert isclose(clustered.christoffersen_lr, expected)
    assert isclose(clustered.conditional_lr, clustered.kupiec_lr + expected)
    assert isclose(clustered.conditional_p, exp(-clustered.conditional_lr / 2))
    assert coverage_test([False] * 10, 0.9).christoffersen_lr is None  # never missed


def test_chi_square_tails_match_known_values():
    assert isclose(chi2_sf(3.841459, 1), 0.05, rel_tol=1e-5)
    assert isclose(chi2_sf(5.991465, 2), 0.05, rel_tol=1e-5)
    assert chi2_sf(0.0, 1) == 1.0


def test_brier_and_skill_by_hand():
    assert isclose(brier([0.8, 0.3], [True, False]), (0.2 ** 2 + 0.3 ** 2) / 2)  # 0.065
    assert isclose(brier_skill(0.065, 0.25), 0.74)
    assert brier_skill(0.1, 0.0) is None
    assert brier_skill(0.25, 0.25) == 0.0


def test_qlike_penalises_under_forecasts_more_than_over_forecasts():
    assert qlike(1e-4, 1e-4) == 0.0
    assert isclose(qlike(2e-4, 1e-4), 2 - log(2) - 1)  # 0.3069
    assert isclose(qlike(1e-4, 2e-4), 0.5 - log(0.5) - 1)  # 0.1931
    assert qlike(2e-4, 1e-4) > qlike(1e-4, 2e-4)


def test_diebold_mariano_sign_and_lags():
    assert newey_west_lags(100) == 4 and newey_west_lags(1500) == 7
    better = [0.5 + 0.1 * (i % 3) for i in range(300)]
    worse = [value + 0.2 + 0.05 * (i % 2) for i, value in enumerate(better)]
    result = diebold_mariano(better, worse)
    assert result.mean_difference < 0 and result.t is not None and result.t < -10
    assert result.p_two_sided is not None and result.p_two_sided < 1e-6
    same = diebold_mariano(better, better)
    assert same.t is None and same.mean_difference == 0.0  # zero variance: no test
    with pytest.raises(ValueError):
        diebold_mariano([1.0], [1.0, 2.0])


def test_block_bootstrap_interval_brackets_the_observed_change_and_is_seeded():
    reference = [1.0 + 0.5 * ((i * 7) % 11) / 11 for i in range(400)]
    model = [0.9 * value for value in reference]  # exactly 10% lower every day
    interval = block_bootstrap_ratio(model, reference)
    assert interval is not None and isclose(interval[0], -0.1) and isclose(interval[1], -0.1)
    noisy = [value * (0.8 if i % 2 else 1.1) for i, value in enumerate(reference)]
    low, high = block_bootstrap_ratio(noisy, reference, seed=1)
    observed = sum(noisy) / sum(reference) - 1
    assert low < observed < high
    assert block_bootstrap_ratio(noisy, reference, seed=1) == (low, high)
    assert block_bootstrap_ratio([1.0] * 10, [1.0] * 10) is None  # too few days
