"""Score Wingspan forecasts and their baselines against realized sessions.

Every method is scored on the same sessions: those where Wingspan issued a forecast, every
baseline had one, and the realized session is an accepted regular session. Point errors are
MAE in points and percent of the prior close; bands get pinball loss, coverage and the Kupiec
and Christoffersen tests; the range forecast gets QLIKE; probabilities get Brier skill against
trailing climatology. Diebold-Mariano compares Wingspan with the baseline that has the lowest
mean loss on the same sample. All results are simulated; none is a promise about the future.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import log
from typing import Any

from packages.forecasting.scoring import (
    block_bootstrap_ratio,
    brier,
    brier_skill,
    coverage_test,
    diebold_mariano,
    pinball,
)
from packages.forecasting.volatility import qlike
from packages.forecasting.wingspan import (
    BANDS,
    BASELINES,
    LEVELS,
    MEDIAN,
    PRICES,
    PROBABILITIES,
    QUANTITIES,
    Candle,
    DayForecast,
    Prediction,
    outcome_values,
)

METHODS = ("wingspan", *BASELINES)
VIX_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<13", 0.0, 13.0), ("13-16", 13.0, 16.0), ("16-20", 16.0, 20.0), ("20-25", 20.0, 25.0),
    (">=25", 25.0, float("inf")))


@dataclass(frozen=True)
class Scored:
    day: date
    previous: Candle
    outcome: Candle
    vix: float | None
    after_special: bool
    predictions: Mapping[str, Prediction]  # method -> prediction
    climatology: Mapping[str, float]
    repaired_share: float | None


def common_sample(forecasts: Sequence[DayForecast],
                  outcomes: Mapping[date, Candle]) -> tuple[list[Scored], dict[str, int]]:
    """Sessions every method forecast and that realized; plus counts of what was left out."""
    kept: list[Scored] = []
    left_out: dict[str, int] = {}
    for forecast in forecasts:
        reason = forecast.abstained
        outcome = outcomes.get(forecast.day)
        if reason is None and outcome is None:
            reason = "outcome_unavailable"
        if reason is None and any(name not in forecast.baselines for name in BASELINES):
            reason = "baseline_unavailable"
        if reason is None and len(forecast.climatology) != len(PROBABILITIES):
            reason = "climatology_unavailable"
        if (reason is not None or forecast.wingspan is None or outcome is None
                or forecast.previous is None):
            key = reason or "unavailable"
            left_out[key] = left_out.get(key, 0) + 1
            continue
        kept.append(Scored(
            day=forecast.day, previous=forecast.previous, outcome=outcome, vix=forecast.vix,
            after_special=forecast.after_special,
            predictions={"wingspan": forecast.wingspan, **forecast.baselines},
            climatology=forecast.climatology, repaired_share=forecast.repaired_share))
    return kept, left_out


def _events(item: Scored) -> dict[str, bool]:
    return {"close_up": item.outcome[3] > item.previous[3],
            "break_high": item.outcome[1] > item.previous[1],
            "break_low": item.outcome[2] < item.previous[2]}


def daily_losses(item: Scored, method: str) -> dict[str, float]:
    """Per-session losses of one method, the inputs to every mean and DM test."""
    prediction = item.predictions[method]
    close = item.previous[3]
    actual = outcome_values(item.outcome)
    losses: dict[str, float] = {}
    for name in QUANTITIES:
        values = prediction.quantiles[name]
        y = 100 * actual[name] / close
        losses[f"pinball_{name}"] = sum(
            pinball(y, 100 * q / close, level) for q, level in zip(values, LEVELS, strict=True)
        ) / len(LEVELS)
        losses[f"ape_{name}"] = 100 * abs(actual[name] - prediction.point[name]) / close
        losses[f"ae_{name}"] = abs(actual[name] - prediction.point[name])
    losses["pinball_prices"] = sum(losses[f"pinball_{name}"] for name in PRICES) / len(PRICES)
    losses["qlike_range"] = qlike(log(item.outcome[1] / item.outcome[2]) ** 2,
                                  prediction.range_variance)
    events = _events(item)
    for name in PROBABILITIES:
        losses[f"brier_{name}"] = (prediction.probabilities[name] - float(events[name])) ** 2
    return losses


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(sample: Sequence[Scored], bootstrap: bool = True) -> dict[str, Any]:
    """Every headline metric for every method on one sample (all methods, same sessions).

    With `bootstrap`, comparisons and skills also get 95% moving-block bootstrap intervals.
    """
    if not sample:
        return {"count": 0}
    losses = {method: [daily_losses(item, method) for item in sample] for method in METHODS}
    keys = list(losses["wingspan"][0])
    means = {method: {key: _mean([row[key] for row in rows]) for key in keys}
             for method, rows in losses.items()}
    coverage: dict[str, dict[str, dict[str, Any]]] = {}
    for method in METHODS:
        coverage[method] = {}
        for name in QUANTITIES:
            coverage[method][name] = {}
            for level, (low_at, high_at) in BANDS.items():
                misses = []
                for item in sample:
                    values = item.predictions[method].quantiles[name]
                    y = outcome_values(item.outcome)[name]
                    misses.append(not values[low_at] <= y <= values[high_at])
                band = coverage_test(misses, level)
                coverage[method][name][f"{level:.2f}"] = {
                    "coverage": band.coverage, "misses": band.misses, "count": band.count,
                    "kupiec_p": band.kupiec_p, "christoffersen_p": band.christoffersen_p,
                    "conditional_p": band.conditional_p,
                    "mean_width_pct": _mean([
                        100 * (item.predictions[method].quantiles[name][high_at]
                               - item.predictions[method].quantiles[name][low_at])
                        / item.previous[3] for item in sample]),
                }
    climate_brier = {}
    for name in PROBABILITIES:
        climate_brier[name] = brier([item.climatology[name] for item in sample],
                                    [_events(item)[name] for item in sample])
    skill: dict[str, dict[str, Any]] = {}
    for method in METHODS:
        skill[method] = {}
        for name in PROBABILITIES:
            model_losses = [row[f"brier_{name}"] for row in losses[method]]
            model = sum(model_losses) / len(model_losses)
            climate_losses = [(item.climatology[name] - float(_events(item)[name])) ** 2
                              for item in sample]
            versus = diebold_mariano(model_losses, climate_losses)
            interval = (block_bootstrap_ratio(model_losses, climate_losses)
                        if bootstrap and method == "wingspan" else None)
            skill[method][name] = {"brier": model, "climatology_brier": climate_brier[name],
                                   "skill_interval": None if interval is None else
                                   [-interval[1], -interval[0]],
                                   "skill": brier_skill(model, climate_brier[name]),
                                   "dm_t": versus.t, "dm_p": versus.p_two_sided,
                                   "mean_probability": _mean([
                                       item.predictions[method].probabilities[name]
                                       for item in sample]),
                                   "event_rate": _mean([float(_events(item)[name])
                                                        for item in sample])}
    comparisons: dict[str, dict[str, Any]] = {}
    for key in ("pinball_prices", *(f"pinball_{name}" for name in QUANTITIES), "qlike_range",
                "ape_close", "ape_high", "ape_low", "ape_open", "ape_range",
                *(f"brier_{name}" for name in PROBABILITIES)):
        best = min(BASELINES, key=lambda method: means[method][key] or 0.0)
        ours = [row[key] for row in losses["wingspan"]]
        theirs = [row[key] for row in losses[best]]
        compared = diebold_mariano(ours, theirs)
        comparisons[key] = {"best_baseline": best, "wingspan": means["wingspan"][key],
                            "baseline": means[best][key], "dm_t": compared.t,
                            "dm_p": compared.p_two_sided, "lags": compared.lags,
                            "change_interval": block_bootstrap_ratio(ours, theirs)
                            if bootstrap else None,
                            "relative_change": None if not means[best][key] else
                            (means["wingspan"][key] or 0.0) / (means[best][key] or 1.0) - 1}
    return {
        "count": len(sample), "first": sample[0].day.isoformat(),
        "last": sample[-1].day.isoformat(), "means": means, "coverage": coverage,
        "probability_skill": skill, "vs_best_baseline": comparisons,
        "repair_share": _mean([item.repaired_share or 0.0 for item in sample]),
        "after_special_sessions": sum(item.after_special for item in sample),
    }


def compact(sample: Sequence[Scored]) -> dict[str, Any]:
    """The few numbers a breakdown row needs."""
    if len(sample) < 20:
        return {"count": len(sample)}
    full = summarize(sample, bootstrap=False)
    comparison = full["vs_best_baseline"]
    return {
        "count": full["count"],
        "pinball_prices": {method: full["means"][method]["pinball_prices"]
                           for method in METHODS},
        "best_pinball_baseline": comparison["pinball_prices"]["best_baseline"],
        "pinball_dm_p": comparison["pinball_prices"]["dm_p"],
        "qlike_range": {method: full["means"][method]["qlike_range"] for method in METHODS},
        "coverage95_close": full["coverage"]["wingspan"]["close"]["0.95"]["coverage"],
        "coverage95_high": full["coverage"]["wingspan"]["high"]["0.95"]["coverage"],
        "coverage95_low": full["coverage"]["wingspan"]["low"]["0.95"]["coverage"],
        "coverage80_close": full["coverage"]["wingspan"]["close"]["0.80"]["coverage"],
        "skill_close_up": full["probability_skill"]["wingspan"]["close_up"]["skill"],
        "skill_break_high": full["probability_skill"]["wingspan"]["break_high"]["skill"],
        "skill_break_low": full["probability_skill"]["wingspan"]["break_low"]["skill"],
    }


def breakdown(sample: Sequence[Scored],
              key: Callable[[Scored], str | None]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[Scored]] = {}
    for item in sample:
        label = key(item)
        if label is not None:
            groups.setdefault(label, []).append(item)
    return {label: compact(items) for label, items in sorted(groups.items())}


def vix_bucket(item: Scored) -> str | None:
    if item.vix is None:
        return None
    for label, low, high in VIX_BUCKETS:
        if low <= item.vix < high:
            return label
    return None


def worst_misses(sample: Sequence[Scored], count: int = 20) -> list[dict[str, Any]]:
    """Sessions where a Wingspan median missed most, as percent of the prior close."""
    rows: list[dict[str, Any]] = []
    for item in sample:
        prediction = item.predictions["wingspan"]
        close = item.previous[3]
        actual = outcome_values(item.outcome)
        errors = {name: 100 * (actual[name] - prediction.point[name]) / close for name in PRICES}
        worst = max(errors, key=lambda name: abs(errors[name]))
        low95, high95 = BANDS[0.95]
        rows.append({
            "day": item.day.isoformat(), "worst_part": worst,
            "error_pct": errors[worst], "vix": item.vix, "prior_close": close,
            "median": {name: prediction.point[name] for name in PRICES},
            "actual": {name: actual[name] for name in PRICES},
            "outside_95": [name for name in PRICES if not
                           prediction.quantiles[name][low95] <= actual[name]
                           <= prediction.quantiles[name][high95]],
            "range_forecast": prediction.quantiles["range"][MEDIAN],
            "range_actual": actual["range"],
        })
    rows.sort(key=lambda row: abs(row["error_pct"]), reverse=True)
    return rows[:count]


def evaluate(forecasts: Sequence[DayForecast],
             outcomes: Mapping[date, Candle]) -> dict[str, Any]:
    sample, left_out = common_sample(forecasts, outcomes)
    abstained: dict[str, int] = {}
    for forecast in forecasts:
        if forecast.abstained is not None:
            abstained[forecast.abstained] = abstained.get(forecast.abstained, 0) + 1
    return {
        "sessions_in_window": len(forecasts),
        "abstained": abstained,
        "left_out": left_out,
        "overall": summarize(sample),
        "by_year": breakdown(sample, lambda item: str(item.day.year)),
        "by_vix": breakdown(sample, vix_bucket),
        "worst_misses": worst_misses(sample),
    }
