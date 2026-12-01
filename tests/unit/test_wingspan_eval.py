"""Evaluation joins forecasts to outcomes on one common sample and scores them by hand rules."""

from dataclasses import replace
from datetime import date
from math import isclose, log

from packages.forecasting.scoring import pinball
from packages.forecasting.volatility import qlike
from packages.forecasting.wingspan import BASELINES, LEVELS, Prediction
from packages.forecasting.wingspan_eval import (
    METHODS,
    Scored,
    common_sample,
    daily_losses,
    evaluate,
    vix_bucket,
    worst_misses,
)
from tests.unit.test_wingspan_model import run, synthetic

QUANTS = (97.0, 98.0, 99.0, 100.0, 101.0, 102.0, 103.0)


def flat_prediction(shift: float = 0.0) -> Prediction:
    values = tuple(value + shift for value in QUANTS)
    return Prediction(
        quantiles={"open": values, "high": tuple(v + 1 for v in values),
                   "low": tuple(v - 1 for v in values), "close": values,
                   "range": (1.0, 1.5, 1.8, 2.0, 2.2, 2.5, 3.0)},
        point={"open": 100.0 + shift, "high": 101.0 + shift, "low": 99.0 + shift,
               "close": 100.0 + shift, "range": 2.0},
        probabilities={"close_up": 0.6, "break_high": 0.5, "break_low": 0.2},
        range_variance=4e-4, expected_range=2.0)


def scored(outcome=(100.0, 102.0, 98.0, 102.5), vix: float | None = 15.0) -> Scored:
    return Scored(day=date(2024, 1, 2), previous=(99.0, 101.0, 98.5, 100.0), outcome=outcome,
                  vix=vix, after_special=False,
                  predictions={method: flat_prediction() for method in METHODS},
                  climatology={"close_up": 0.5, "break_high": 0.5, "break_low": 0.5},
                  repaired_share=0.1)


def test_daily_losses_follow_the_scoring_rules_exactly():
    item = scored()
    losses = daily_losses(item, "wingspan")
    # Close 102.5 against quantiles 97..103 of a prior close of 100 (so percent = points).
    expected = sum(pinball(102.5, q, level) for q, level in zip(QUANTS, LEVELS, strict=True))
    assert isclose(losses["pinball_close"], expected / len(LEVELS))
    assert isclose(losses["ape_close"], 2.5) and isclose(losses["ae_close"], 2.5)
    assert isclose(losses["ape_range"], 2.0)  # actual range 4 vs a point forecast of 2
    assert isclose(losses["qlike_range"], qlike(log(102 / 98) ** 2, 4e-4))
    assert isclose(losses["brier_close_up"], (0.6 - 1) ** 2)  # closed above 100
    assert isclose(losses["brier_break_high"], (0.5 - 1) ** 2)  # 102 > 101
    assert isclose(losses["brier_break_low"], (0.2 - 1) ** 2)  # 98 < 98.5


def test_vix_buckets_and_worst_misses():
    assert vix_bucket(scored(vix=12.9)) == "<13" and vix_bucket(scored(vix=13.0)) == "13-16"
    assert vix_bucket(scored(vix=40.0)) == ">=25" and vix_bucket(scored(vix=None)) is None
    calm = scored(outcome=(100.0, 101.0, 99.0, 100.2))
    wild = replace(scored(outcome=(100.0, 101.0, 92.0, 93.0)), day=date(2024, 1, 3))
    rows = worst_misses([calm, wild], count=1)
    assert rows[0]["day"] == "2024-01-03" and rows[0]["worst_part"] == "low"
    assert isclose(rows[0]["error_pct"], -7.0) and rows[0]["outside_95"] == ["low", "close"]


def test_common_sample_drops_abstentions_and_unknown_outcomes_but_counts_them():
    days, vix = synthetic()
    forecasts = run(days, vix)
    outcomes = {day.day: day.candle for day in days if day.candle is not None}
    missing = next(f.day for f in forecasts if f.wingspan is not None)
    del outcomes[missing]
    sample, left_out = common_sample(forecasts, outcomes)
    assert left_out["outcome_unavailable"] == 1
    assert all(item.day != missing for item in sample)
    assert all(set(item.predictions) == set(METHODS) for item in sample)
    report = evaluate(forecasts, outcomes)
    overall = report["overall"]
    assert overall["count"] == len(sample) > 50
    assert set(overall["means"]) == set(METHODS)
    assert overall["vs_best_baseline"]["pinball_prices"]["best_baseline"] in BASELINES
    coverage = overall["coverage"]["wingspan"]["close"]["0.95"]
    assert 0 <= coverage["coverage"] <= 1 and coverage["count"] == len(sample)
    assert len(report["worst_misses"]) == 20
    assert len(sample) + sum(left_out.values()) == len(forecasts)  # every session accounted
    assert report["abstained"] == {reason: count for reason, count in left_out.items()
                                   if reason not in ("outcome_unavailable",
                                                     "baseline_unavailable",
                                                     "climatology_unavailable")}
