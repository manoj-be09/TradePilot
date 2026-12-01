"""Wingspan's forecast loop: no look-ahead, coherent scenarios, honest abstention."""

import random
from dataclasses import replace
from datetime import date, timedelta
from math import exp, isclose, log, sqrt

import pytest

from packages.forecasting.wingspan import (
    BANDS,
    LEVELS,
    QUANTITIES,
    CalendarDay,
    LibraryDay,
    Prediction,
    WingspanSpec,
    band_score,
    conformal_quantile,
    lags_available,
    recalibrate,
    scenario_candles,
    scenario_prediction,
    walk_forward,
    weekday_holidays,
)

SPEC = WingspanSpec(min_train_rows=60, library_size=150, min_library=80, conformal_window=60,
                    min_calibration=30, baseline_window=150)


def synthetic(count: int = 520, seed: int = 7) -> tuple[list[CalendarDay], dict[date, float]]:
    """A deterministic volatility-clustered index with weekday holidays and its 'VIX'."""
    rng = random.Random(seed)
    days: list[CalendarDay] = []
    vix: dict[date, float] = {}
    close, variance, day = 10_000.0, 1e-4, date(2015, 1, 5)
    while len(days) < count:
        if day.weekday() < 5 and rng.random() > 0.03:
            sigma = sqrt(variance)
            open_ = close * exp(rng.gauss(0, 0.4 * sigma))
            new_close = open_ * exp(rng.gauss(0, 0.8 * sigma))
            high = max(open_, new_close) * exp(abs(rng.gauss(0, 0.4 * sigma)))
            low = min(open_, new_close) * exp(-abs(rng.gauss(0, 0.4 * sigma)))
            days.append(CalendarDay(day, (open_, high, low, new_close)))
            vix[day] = 100 * sigma * sqrt(252) * (1 + rng.gauss(0, 0.05))
            move = log(new_close / close)
            variance = 0.94 * variance + 0.06 * move * move + 2e-7
            close = new_close
        day += timedelta(days=1)
    return days, vix


def scaled(candle, factor):
    return tuple(price * factor for price in candle)


def run(days: list[CalendarDay], vix: dict[date, float], spec: WingspanSpec = SPEC,
        start: int = 380):
    return walk_forward(days, vix, spec, report_from=days[start].day)


def test_changing_future_data_never_changes_an_earlier_forecast():
    days, vix = synthetic()
    full = run(days, vix)
    cut = days[450].day
    rng = random.Random(99)
    altered_days = [item if item.day <= cut else replace(item, candle=scaled(
        item.candle, 1.37 + rng.random())) for item in days]
    altered_days[470] = replace(altered_days[470], candle=None)
    altered_days[480] = replace(altered_days[480], special="weekend_session")
    altered_vix = {day: value * (3.0 if day > cut else 1.0) for day, value in vix.items()}
    altered = run(altered_days, altered_vix)
    truncated = run(days[:451], vix)
    earlier = [forecast for forecast in full if forecast.day <= cut]
    assert earlier and any(forecast.wingspan is not None for forecast in earlier)
    assert [f for f in altered if f.day <= cut] == earlier
    assert truncated == earlier
    assert [f for f in altered if f.day > cut] != [f for f in full if f.day > cut]


def test_every_scenario_is_a_coherent_candle_whatever_the_scale_ratios():
    rng = random.Random(3)
    library = [LibraryDay(
        (rng.gauss(0, 0.01), abs(rng.gauss(0, 0.01)), abs(rng.gauss(0, 0.01)),
         rng.gauss(0, 0.01)),
        tuple(rng.uniform(0.001, 0.02) for _ in range(4))) for _ in range(400)]
    library = [LibraryDay((gap, max(up, ret, 0), max(down, -ret, 0), ret), scales)
               for (gap, up, down, ret), scales in ((d.parts, d.scales) for d in library)]
    previous = (100.0, 101.0, 99.0, 100.5)
    for coherence in ("repair", "shared"):
        for _ in range(20):
            scales = [rng.uniform(0.0005, 0.05) for _ in range(4)]
            for open_, high, low, close in scenario_candles(previous, scales, library,
                                                            coherence):
                assert low <= min(open_, close) and max(open_, close) <= high
            prediction, repaired = scenario_prediction(previous, scales, library, coherence)
            assert 0 <= repaired <= 1
            assert_coherent(prediction)


def assert_coherent(prediction: Prediction) -> None:
    for name in QUANTITIES:
        values = prediction.quantiles[name]
        assert list(values) == sorted(values) and len(values) == len(LEVELS)
    q = prediction.quantiles
    for at in range(len(LEVELS)):
        assert q["low"][at] <= min(q["open"][at], q["close"][at])
        assert max(q["open"][at], q["close"][at]) <= q["high"][at]
        assert q["range"][at] >= 0
    assert all(0 <= value <= 1 for value in prediction.probabilities.values())


def test_scenario_probabilities_count_scenarios_against_the_prior_session():
    previous = (100.0, 102.0, 98.0, 100.0)
    scales = (0.01, 0.01, 0.01, 0.01)
    library = [LibraryDay((0.03, 0.0, 0.0, 0.0), scales),     # opens 3% up: breaks the high
               LibraryDay((-0.03, 0.0, 0.0, 0.0), scales),    # opens 3% down: breaks the low
               LibraryDay((0.0, 0.01, 0.01, -0.005), scales),  # inside, closes down
               LibraryDay((0.0, 0.01, 0.01, 0.005), scales)]   # inside, closes up
    prediction, _ = scenario_prediction(previous, scales, library, "repair")
    assert prediction.probabilities == {"close_up": 0.5, "break_high": 0.25,
                                        "break_low": 0.25}
    assert isclose(prediction.range_variance, (0 + 0 + 0.02 ** 2 + 0.02 ** 2) / 4)


def test_conformal_and_band_score_match_hand_values():
    scores = [1.5, -0.5, 0.0, 0.3, -0.2, 0.9, 0.1, 1.2, 0.6]  # n = 9
    assert conformal_quantile(scores, 0.8) == 1.2  # rank ceil(10 * 0.8) = 8
    assert conformal_quantile(scores, 0.95) == 1.5  # rank 10 > n: the largest score
    values = (90.0, 95.0, 98.0, 100.0, 102.0, 105.0, 110.0)
    assert band_score(values, 115.0, BANDS[0.95]) == 0.5
    assert band_score(values, 100.0, BANDS[0.95]) == -1.0
    assert band_score(values, 97.0, BANDS[0.5]) == 0.5  # (98 - 97) / (100 - 98)


def test_recalibration_widens_bands_by_the_score_quantile_and_keeps_medians():
    flat = (90.0, 95.0, 98.0, 100.0, 102.0, 105.0, 110.0)
    ranges = (5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 12.0)
    raw = Prediction(quantiles={"open": flat, "high": tuple(v + 1 for v in flat),
                                "low": tuple(v - 1 for v in flat), "close": flat,
                                "range": ranges},
                     point={}, probabilities={"close_up": 0.5, "break_high": 0.5,
                                              "break_low": 0.5},
                     range_variance=1e-4, expected_range=8.0)
    scores = {(name, level): [0.5] * 40 for name in QUANTITIES for level in BANDS}
    adjusted = recalibrate(raw, scores, min_calibration=30)
    assert adjusted is not None
    # 95%: 90 - 0.5 * 10, 110 + 0.5 * 10; 80%: 95 - 0.5 * 5, 105 + 2.5; 50%: 98 - 1, 102 + 1
    assert adjusted.quantiles["close"] == (85.0, 92.5, 97.0, 100.0, 103.0, 107.5, 115.0)
    assert adjusted.point["close"] == 100.0
    assert_coherent(adjusted)
    assert recalibrate(raw, scores, min_calibration=41) is None  # not enough history yet
    shrink = {(name, level): [-5.0] * 40 for name in QUANTITIES for level in BANDS}
    narrowest = recalibrate(raw, shrink, min_calibration=30)
    assert narrowest is not None and narrowest.quantiles["close"] == (100.0,) * 7


def test_missing_stale_and_special_inputs_abstain_with_reasons():
    days, vix = synthetic()
    days[420] = replace(days[420], candle=None)  # disputed session
    days[440] = replace(days[440], special="muhurat")
    del vix[days[459].day]
    forecasts = {f.day: f for f in run(days, vix)}
    assert forecasts[days[420].day].abstained is None  # issued; its outcome is unknown
    assert forecasts[days[421].day].abstained == "previous_session_unavailable"
    assert forecasts[days[422].day].abstained == "lags_incomplete"  # yesterday unmeasured
    assert forecasts[days[423].day].abstained is None
    assert forecasts[days[440].day].abstained == "special_session"
    assert forecasts[days[441].day].after_special and forecasts[days[441].day].wingspan
    assert forecasts[days[460].day].abstained == "vix_unavailable"
    assert all(f.wingspan is None for f in forecasts.values() if f.abstained)


def test_too_many_gaps_in_the_lag_window_abstain_until_they_age_out():
    days, vix = synthetic()
    for at in (400, 404, 408):
        days[at] = replace(days[at], candle=None)  # six unmeasurable sessions in ~10
    forecasts = {f.day: f for f in run(days, vix)}
    assert forecasts[days[410].day].abstained == "lags_incomplete"
    assert forecasts[days[440].day].abstained is None


def test_lag_rule_needs_a_fresh_yesterday_and_few_gaps():
    assert lags_available([True] * 22)
    assert not lags_available([True] * 21)
    assert not lags_available([True] * 30 + [False])
    assert lags_available([True] * 10 + [False] * 5 + [True] * 12)
    assert not lags_available([True] * 10 + [False] * 6 + [True] * 12)


def test_weekday_holidays_counts_only_skipped_weekdays():
    assert weekday_holidays(date(2024, 1, 5), date(2024, 1, 8)) == 0  # Fri -> Mon
    assert weekday_holidays(date(2024, 1, 4), date(2024, 1, 8)) == 1  # Thu -> Mon
    assert weekday_holidays(date(2024, 1, 2), date(2024, 1, 4)) == 1  # Tue -> Thu


def test_forecasts_are_deterministic_coherent_and_baselines_follow_their_rules():
    days, vix = synthetic()
    first, second = run(days, vix), run(days, vix)
    assert first == second
    issued = [f for f in first if f.wingspan is not None]
    assert len(issued) > 100
    for forecast in issued:
        assert_coherent(forecast.wingspan)
        assert set(forecast.baselines) == {"random_walk", "atr", "pivots", "vix", "ewma"}
        _, high, low, close = forecast.previous
        pivot = (high + low + close) / 3
        pivots = forecast.baselines["pivots"].point
        assert isclose(pivots["high"], 2 * pivot - low) and isclose(pivots["low"], 2 * pivot - high)
        assert isclose(pivots["close"], pivot)
        walk = forecast.baselines["random_walk"].point
        assert walk["open"] == walk["high"] == walk["low"] == walk["close"] == close
        for prediction in forecast.baselines.values():
            assert_coherent(prediction)


@pytest.mark.parametrize("changes", [
    {"har_transform": "log"}, {"har_window": 120}, {"use_vix": False},
    {"calendar_terms": False}, {"coherence": "shared"}, {"conformal": "none"},
])
def test_every_design_variant_runs_without_look_ahead(changes):
    days, vix = synthetic()
    spec = replace(SPEC, **changes)
    full = run(days, vix, spec)
    truncated = run(days[:451], vix, spec)
    assert any(f.wingspan is not None for f in full)
    assert truncated == [f for f in full if f.day <= days[450].day]
    assert WingspanSpec(**spec.describe()) == spec
