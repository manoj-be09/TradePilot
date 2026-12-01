"""Run Wingspan's study: design trials, freeze, the one holdout run, and the next forecast.

Usage (from the repo root, after scripts/wingspan-build-dataset.py):
  .venv/bin/python -I scripts/wingspan-study.py design --name base [--set key=value ...]
  .venv/bin/python -I scripts/wingspan-study.py freeze --trial N
  .venv/bin/python -I scripts/wingspan-study.py holdout
  .venv/bin/python -I scripts/wingspan-study.py next

`design` reads only the design artifacts (to 2022-12-31) and scores Dec 2016 - Dec 2022.
Every design run is logged as a numbered trial, up to the declared search budget. `freeze`
pins the chosen trial's spec with every digest and writes the frozen manifest. `holdout`
opens the 2023+ artifacts once, if every pin still matches, and writes a receipt. `next`
prints the forecast for the session after the latest data (after the holdout run only).
Outputs stay under work/ (private). Simulated research only; not investment advice.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import fields, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.wingspan import (  # noqa: E402
    QUANTITIES,
    CalendarDay,
    DayForecast,
    WingspanSpec,
    walk_forward,
)
from packages.forecasting.wingspan_data import PublicCandleTransport, special_reason  # noqa: E402
from packages.forecasting.wingspan_eval import evaluate  # noqa: E402
from packages.forecasting.wingspan_study import (  # noqa: E402
    DESIGN_END,
    DESIGN_START,
    HOLDOUT_END,
    HOLDOUT_START,
    INDEX_FILES,
    PERIODS,
    StudyInputs,
    WingspanStudy,
    calculation_digest,
    load_inputs,
    open_holdout,
    sha256,
    write_receipt,
)
from packages.market_data.upstox import UpstoxMarketDataProvider  # noqa: E402
from packages.regime.candidate_registry import TrialManifest  # noqa: E402

WORK = Path("work/wingspan")
DATASET, DESIGN, FROZEN, HOLDOUT = (WORK / name for name in (
    "dataset", "design", "frozen", "holdout"))
SELECTION_RULE = (
    "Lowest mean pinball loss (7 levels, open/high/low/close, percent of prior close) averaged "
    "over NIFTY and SENSEX on Dec 2016 - Dec 2022, among variants that keep the requested "
    "conformal recalibration (the run without it is an ablation) and whose 15 band coverages "
    "(5 quantities x 50/80/95%) are each within 3 points of nominal on both indices; if none "
    "qualifies, the lowest loss overall. Ties within 0.5% go to the lower mean range QLIKE.")


def _dataset_manifest() -> dict[str, Any]:
    return json.loads((DATASET / "dataset_manifest.json").read_text(encoding="utf-8"))


def _trials(manifest: dict[str, Any]) -> dict[str, TrialManifest]:
    return {code: TrialManifest.model_validate(value)
            for code, value in manifest["trials"].items()}


def _outcomes(calendar: tuple[CalendarDay, ...]) -> dict[date, tuple[float, float, float,
                                                                     float]]:
    return {day.day: day.candle for day in calendar
            if day.candle is not None and day.special is None}


def _run(inputs: StudyInputs, spec: WingspanSpec, first: date,
         last: date) -> dict[str, list[DayForecast]]:
    return {code: walk_forward(inputs.indices[code].calendar, inputs.vix, spec,
                               report_from=first, report_to=last) for code in INDEX_FILES}


def _score(inputs: StudyInputs, forecasts: dict[str, list[DayForecast]], first: date,
           last: date) -> dict[str, Any]:
    return {code: evaluate([f for f in forecasts[code] if first <= f.day <= last],
                           _outcomes(inputs.indices[code].calendar))
            for code in INDEX_FILES}


def _headline(scores: dict[str, Any]) -> dict[str, Any]:
    """The selection inputs of one trial, per index and averaged."""
    found: dict[str, Any] = {}
    losses, qlikes, eligible = [], [], True
    for code, report in scores.items():
        overall = report["overall"]
        coverage = {f"{name}@{level}": overall["coverage"]["wingspan"][name][level]["coverage"]
                    for name in QUANTITIES for level in ("0.50", "0.80", "0.95")}
        within = all(abs(value - float(key.split("@")[1])) <= 0.03
                     for key, value in coverage.items())
        eligible = eligible and within
        loss = overall["means"]["wingspan"]["pinball_prices"]
        losses.append(loss)
        qlikes.append(overall["means"]["wingspan"]["qlike_range"])
        found[code] = {
            "count": overall["count"], "pinball_prices": loss,
            "best_baseline_pinball": overall["vs_best_baseline"]["pinball_prices"],
            "qlike_range": overall["means"]["wingspan"]["qlike_range"],
            "coverage": coverage, "coverage_within_3pts": within,
            "abstained": report["abstained"], "left_out": report["left_out"],
            "skill": {name: overall["probability_skill"]["wingspan"][name]["skill"]
                      for name in ("close_up", "break_high", "break_low")},
        }
    found["selection_loss"] = sum(losses) / len(losses)
    found["selection_qlike"] = sum(qlikes) / len(qlikes)
    found["eligible"] = eligible
    return found


def _spec(base: WingspanSpec, settings: list[str]) -> WingspanSpec:
    kinds = {item.name: item.type for item in fields(WingspanSpec)}
    changes: dict[str, Any] = {}
    for setting in settings:
        key, _, text = setting.partition("=")
        if key not in kinds:
            raise SystemExit(f"Unknown spec field {key}")
        value: Any = text
        if text in ("true", "false"):
            value = text == "true"
        elif text == "none":
            value = None
        else:
            try:
                value = int(text)
            except ValueError:
                try:
                    value = float(text)
                except ValueError:
                    value = text
        changes[key] = value
    return replace(base, **changes)


def design(name: str, settings: list[str]) -> int:
    manifest = _dataset_manifest()
    DESIGN.mkdir(parents=True, exist_ok=True)
    log = DESIGN / "trials.jsonl"
    previous = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
                ] if log.exists() else []
    if (FROZEN / "study.json").exists():
        raise SystemExit("The study is frozen; no further design trials")
    if len(previous) >= manifest["declared_search_budget"]:
        raise SystemExit("Declared search budget is spent")
    spec = _spec(WingspanSpec(), settings)
    inputs = load_inputs(DATASET, ["design"], _trials(manifest))  # never the holdout files
    forecasts = _run(inputs, spec, DESIGN_START, DESIGN_END)
    scores = _score(inputs, forecasts, DESIGN_START, DESIGN_END)
    number = len(previous) + 1
    headline = _headline(scores)
    entry = {"trial": number, "name": name, "spec": spec.describe(),
             "ran_at": datetime.now(timezone.utc).isoformat(),
             "calculation_digest": calculation_digest(), "headline": headline}
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
    (DESIGN / f"trial_{number:02d}.json").write_text(
        json.dumps({"entry": entry, "scores": scores}, indent=1, sort_keys=True),
        encoding="utf-8")
    print(json.dumps({"trial": number, "name": name, "selection_loss":
                      round(headline["selection_loss"], 5), "selection_qlike":
                      round(headline["selection_qlike"], 4), "eligible": headline["eligible"]}))
    for code in INDEX_FILES:
        row = headline[code]
        best = row["best_baseline_pinball"]
        print(f"  {code}: n={row['count']} pinball={row['pinball_prices']:.4f} "
              f"(best baseline {best['best_baseline']} {best['baseline']:.4f}, "
              f"DM p={best['dm_p']}) qlike={row['qlike_range']:.4f} "
              f"cov95 close={row['coverage']['close@0.95']:.3f} "
              f"high={row['coverage']['high@0.95']:.3f} low={row['coverage']['low@0.95']:.3f} "
              f"within3={row['coverage_within_3pts']} abst={row['abstained']}")
    return 0


def freeze(trial: int) -> int:
    manifest = _dataset_manifest()
    log = DESIGN / "trials.jsonl"
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    chosen = next(entry for entry in entries if entry["trial"] == trial)
    if chosen["calculation_digest"] != calculation_digest():
        raise SystemExit("Calculation source changed since that trial; rerun it first")
    trials = {code: TrialManifest.model_validate(value | {"trial_number": len(entries)})
              for code, value in manifest["trials"].items()}
    study = WingspanStudy(
        study_key="wingspan-session-ohlc-v1",
        objective=("Next-session open/high/low/close bands, expected range and probabilities "
                   "for NIFTY 50 and SENSEX, scored against five baselines on Jan 2023 - Nov "
                   "2026 sessions after a design phase on Dec 2016 - Dec 2022."),
        spec=chosen["spec"], trials=trials, artifact_digests=manifest["artifact_digests"],
        calculation_digest=calculation_digest(), design_log_digest=sha256(log.read_bytes()),
        variants_tried=len(entries), selection_rule=SELECTION_RULE,
        uncertainty_note=("Simulated forecasts on reconciled public data; overlapping "
                          "volatility regimes make sessions dependent, so one holdout of about "
                          "950 sessions per index gives wide uncertainty."),
        frozen_at=datetime.now(timezone.utc))
    FROZEN.mkdir(parents=True, exist_ok=True)
    target = FROZEN / "study.json"
    with target.open("x", encoding="utf-8") as handle:  # freezing happens once
        json.dump(study.manifest, handle, indent=2, sort_keys=True)
    print(f"Frozen trial {trial} ({chosen['name']}); manifest digest {study.manifest_digest}")
    return 0


def _forecast_rows(forecasts: list[DayForecast]) -> list[dict[str, Any]]:
    rows = []
    for item in forecasts:
        rows.append({"day": item.day.isoformat(), "abstained": item.abstained,
                     "quantiles": None if item.wingspan is None else {
                         name: list(item.wingspan.quantiles[name]) for name in QUANTITIES},
                     "probabilities": None if item.wingspan is None else dict(
                         item.wingspan.probabilities)})
    return rows


def holdout() -> int:
    study = WingspanStudy.model_validate_json((FROZEN / "study.json").read_text(
        encoding="utf-8"))
    receipt = FROZEN / "holdout_receipt.json"
    inputs = open_holdout(DATASET, study, receipt)
    spec = WingspanSpec(**study.spec)
    forecasts = _run(inputs, spec, DESIGN_START, HOLDOUT_END)
    results = {
        "study_digest": study.manifest_digest,
        "holdout": _score(inputs, forecasts, HOLDOUT_START, HOLDOUT_END),
        "full": _score(inputs, forecasts, DESIGN_START, HOLDOUT_END),
        "design_rerun": _score(inputs, forecasts, DESIGN_START, DESIGN_END),
        "events_available": len(inputs.events),
    }
    raw = json.dumps(results, indent=1, sort_keys=True).encode("utf-8")
    HOLDOUT.mkdir(parents=True, exist_ok=True)
    (HOLDOUT / "results.json").write_bytes(raw)
    (HOLDOUT / "forecasts.json").write_text(json.dumps(
        {code: _forecast_rows(rows) for code, rows in forecasts.items()}), encoding="utf-8")
    write_receipt(receipt, study, raw)
    for code in INDEX_FILES:
        overall = results["holdout"][code]["overall"]
        print(code, overall["count"], overall["means"]["wingspan"]["pinball_prices"])
    return 0


def next_forecast() -> int:
    study = WingspanStudy.model_validate_json((FROZEN / "study.json").read_text(
        encoding="utf-8"))
    if not (FROZEN / "holdout_receipt.json").exists():
        raise SystemExit("Run the holdout first; the next forecast uses 2023+ data")
    inputs = load_inputs(DATASET, PERIODS, study.trials, study.artifact_digests)
    spec = WingspanSpec(**study.spec)
    for code in INDEX_FILES:
        calendar = list(inputs.indices[code].calendar)
        last = calendar[-1].day
        upcoming = _next_session(last)
        calendar.append(CalendarDay(upcoming, None, special_reason(upcoming)))
        forecast = walk_forward(calendar, inputs.vix, spec, report_from=upcoming)[0]
        print(f"\n{code}: session {upcoming} (issued after the {last} close; simulated)")
        if forecast.wingspan is None:
            print(f"  abstained: {forecast.abstained}")
            continue
        prediction = forecast.wingspan
        for name in QUANTITIES:
            values = prediction.quantiles[name]
            print(f"  {name:>5}: median {values[3]:.1f}  50% {values[2]:.1f}-{values[4]:.1f}  "
                  f"80% {values[1]:.1f}-{values[5]:.1f}  95% {values[0]:.1f}-{values[6]:.1f}")
        print(f"  expected range {prediction.expected_range:.1f} points "
              f"({100 * prediction.expected_range / forecast.previous[3]:.2f}%)")
        print("  " + ", ".join(f"P({name}) {value:.2f}"
                               for name, value in prediction.probabilities.items()))
    return 0


def _next_session(last: date) -> date:
    """The next day the exchange lists as a session (Upstox timings; no credential sent)."""

    async def lookup() -> date:
        transport = PublicCandleTransport()
        provider = UpstoxMarketDataProvider("public-endpoint-no-credential",
                                            transport=transport)
        day = last
        for _ in range(10):
            day += timedelta(days=1)
            if await provider.get_equity_session(day) is not None:
                await transport.aclose()
                return day
        await transport.aclose()
        raise SystemExit("No session found in the next ten days")

    return asyncio.run(lookup())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run_design = commands.add_parser("design")
    run_design.add_argument("--name", required=True)
    run_design.add_argument("--set", action="append", default=[], dest="settings")
    run_freeze = commands.add_parser("freeze")
    run_freeze.add_argument("--trial", type=int, required=True)
    commands.add_parser("holdout")
    commands.add_parser("next")
    parser.add_argument("--work", type=Path, default=WORK, help="private working folder")
    arguments = parser.parse_args()
    global DATASET, DESIGN, FROZEN, HOLDOUT
    DATASET, DESIGN, FROZEN, HOLDOUT = (arguments.work / name for name in (
        "dataset", "design", "frozen", "holdout"))
    if arguments.command == "design":
        return design(arguments.name, arguments.settings)
    if arguments.command == "freeze":
        return freeze(arguments.trial)
    if arguments.command == "holdout":
        return holdout()
    return next_forecast()


if __name__ == "__main__":
    raise SystemExit(main())
