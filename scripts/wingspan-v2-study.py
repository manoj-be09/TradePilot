"""Wingspan v2 (event and expiry terms): logged design trials, freeze, indicative look.

Usage (from the repo root, after the daily raw store exists; see scripts/wingspan-forecast.py):
  .venv/bin/python -I scripts/wingspan-v2-study.py design --name all-terms
  .venv/bin/python -I scripts/wingspan-v2-study.py design --name events-only --terms rbi,fomc,cpi
  .venv/bin/python -I scripts/wingspan-v2-study.py freeze --trial N
  .venv/bin/python -I scripts/wingspan-v2-study.py indicative

`design` builds inputs only up to 2022-12-31 (nothing later is read) and scores Dec 2016 -
Dec 2022 for v2 and for frozen v1 on the same sessions; every run is logged, up to the
declared budget. `freeze` writes the chosen spec, with digests of the code, the event calendar,
the expiry list and the design log, to packages/forecasting/data/wingspan_v2_frozen.json (a
spec, no market data). `indicative` runs only after the freeze and labels its 2023-2026
numbers "indicative: period already seen". Simulated research only; not investment advice.
"""

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.scoring import block_bootstrap_ratio, diebold_mariano  # noqa: E402
from packages.forecasting.wingspan import (  # noqa: E402
    PROBABILITIES,
    QUANTITIES,
    DayForecast,
    walk_forward,
)
from packages.forecasting.wingspan_daily import V1_SPEC, DailyInputs, build_inputs  # noqa: E402
from packages.forecasting.wingspan_eval import (  # noqa: E402
    common_sample,
    daily_losses,
    evaluate,
)
from packages.forecasting.wingspan_models import (  # noqa: E402
    V2_FROZEN,
    v2_calculation_digest,
)
from packages.forecasting.wingspan_v2 import (  # noqa: E402
    TERMS,
    EventTerms,
    V2Spec,
    load_events,
    load_expiries,
    walk_forward_v2,
)

RAW = Path("work/wingspan/daily_raw")
WORK = Path("work/wingspan/v2")
DESIGN_START, DESIGN_END = date(2016, 12, 1), date(2022, 12, 31)
SEEN_START, SEEN_END = date(2023, 1, 1), date(2026, 11, 30)
BUDGET = 10
INDICES = ("NIFTY", "SENSEX")
SELECTION_RULE = (
    "Declared before the first v2 trial. Lowest mean range QLIKE averaged over NIFTY and "
    "SENSEX on Dec 2016 - Dec 2022, among variants whose 15 band coverages (5 quantities x "
    "50/80/95%) are each within 3 points of nominal on both indices and whose mean price "
    "pinball loss is no more than 0.5% above frozen v1's on either index (same sessions). "
    "Ties within 0.5% of QLIKE go to the variant with fewer event columns. If no variant "
    "qualifies or none has lower range QLIKE than v1 on both indices, v2 is not frozen.")
DECLARED_VARIANTS = (
    "all-terms (rbi, fomc, cpi, monthly and weekly expiry; every part)",
    "events-only (rbi, fomc, cpi)", "expiry-only (monthly and weekly)",
    "all-terms-pooled-expiry", "matched (FOMC/CPI in the gap; RBI/expiry intraday)",
    "at most three combinations of single changes that helped, each counted")
FORWARD_RULE = (
    "Declared at the freeze, before any 2023+ v2 number existed. v2 replaces v1 only after "
    "at least 120 forward sessions per index (sessions after 2026-11-30) and only if, on "
    "both indices: (1) every 80% and 95% band of v2 passes Kupiec at 5%; (2) v2's mean "
    "range QLIKE is lower than v1's with a two-sided Diebold-Mariano p < 0.05 on the two "
    "indices' daily loss differences pooled; (3) v2's mean price pinball is not more than "
    "0.5% above v1's; and (4) on scheduled-event and expiry sessions v2's range QLIKE is "
    "lower than v1's. Otherwise v1 stays; v2 keeps running as a challenger.")


def _inputs(through: date) -> DailyInputs:
    return build_inputs(RAW, through)


def _outcomes(inputs: DailyInputs, code: str) -> dict[date, tuple[float, float, float, float]]:
    return {day.day: day.candle for day in inputs.calendars[code]
            if day.candle is not None and day.special is None}


def _spec(arguments: argparse.Namespace) -> V2Spec:
    terms = tuple(arguments.terms.split(",")) if arguments.terms else TERMS
    if any(term not in TERMS for term in terms):
        raise SystemExit(f"Unknown term; choose from {TERMS}")
    parts = tuple(int(part) for part in arguments.parts.split(","))
    return V2Spec(V1_SPEC, terms=terms, parts=parts, pooled_expiry=arguments.pooled,
                  matched=arguments.matched, scaled=arguments.scaled)


def _event_day(forecast: DayForecast, terms: EventTerms) -> bool:
    values = terms.values(forecast.previous_day, forecast.day)
    return any(value > 0 for value in values.values())


def _paired(v1: list[DayForecast], v2: list[DayForecast],
            outcomes: dict[date, tuple[float, float, float, float]], terms: EventTerms,
            ) -> dict[str, Any]:
    """v2 against v1 on the sessions both issued, overall and on event/expiry sessions."""
    first, _ = common_sample(v1, outcomes)
    second, _ = common_sample(v2, outcomes)
    by_day = {item.day: item for item in second}
    pairs = [(item, by_day[item.day]) for item in first if item.day in by_day]
    events = {forecast.day for forecast in v2 if _event_day(forecast, terms)}
    found: dict[str, Any] = {"count": len(pairs)}
    for subset, chosen in (("all", pairs), ("event_sessions", [
            pair for pair in pairs if pair[0].day in events]), ("other_sessions", [
            pair for pair in pairs if pair[0].day not in events])):
        block: dict[str, Any] = {"count": len(chosen)}
        for key in ("pinball_prices", "qlike_range", "pinball_range",
                    *(f"brier_{name}" for name in PROBABILITIES)):
            a = [daily_losses(one, "wingspan")[key] for one, _ in chosen]
            b = [daily_losses(two, "wingspan")[key] for _, two in chosen]
            if len(a) < 40:
                continue
            test = diebold_mariano(b, a)
            block[key] = {"v1": sum(a) / len(a), "v2": sum(b) / len(b),
                          "change": sum(b) / sum(a) - 1, "dm_p": test.p_two_sided,
                          "interval": block_bootstrap_ratio(b, a)}
        found[subset] = block
    return found


def _coverages(report: dict[str, Any]) -> dict[str, float]:
    coverage = report["overall"]["coverage"]["wingspan"]
    return {f"{name}@{level}": coverage[name][level]["coverage"]
            for name in QUANTITIES for level in ("0.50", "0.80", "0.95")}


def run_pair(spec: V2Spec, first: date, last: date, inputs: DailyInputs,
             ) -> dict[str, Any]:
    events, expiries = load_events(), load_expiries()
    terms = EventTerms(events, expiries)
    found: dict[str, Any] = {}
    for code in INDICES:
        calendar = inputs.calendars[code]
        v1 = walk_forward(calendar, inputs.vix, V1_SPEC, report_from=first, report_to=last)
        v2 = walk_forward_v2(calendar, inputs.vix, spec, terms, report_from=first,
                             report_to=last)
        outcomes = _outcomes(inputs, code)
        report_v2, report_v1 = evaluate(v2, outcomes), evaluate(v1, outcomes)
        found[code] = {
            "v2": {"means": report_v2["overall"]["means"]["wingspan"],
                   "vix_baseline": report_v2["overall"]["means"]["vix"],
                   "coverage": _coverages(report_v2),
                   "kupiec": {f"{name}@{level}": report_v2["overall"]["coverage"]["wingspan"]
                              [name][level]["kupiec_p"] for name in QUANTITIES
                              for level in ("0.80", "0.95")},
                   "vs_best_baseline": {key: report_v2["overall"]["vs_best_baseline"][key]
                                        for key in ("pinball_prices", "qlike_range")},
                   "abstained": report_v2["abstained"], "count": report_v2["overall"]["count"]},
            "v1": {"means": report_v1["overall"]["means"]["wingspan"],
                   "coverage": _coverages(report_v1),
                   "vs_best_baseline": {key: report_v1["overall"]["vs_best_baseline"][key]
                                        for key in ("pinball_prices", "qlike_range")},
                   "count": report_v1["overall"]["count"]},
            "v2_vs_v1": _paired(v1, v2, outcomes, terms),
            "event_sessions": sum(_event_day(item, terms) for item in v2),
        }
    return found


def _headline(scores: dict[str, Any]) -> dict[str, Any]:
    qlikes, eligible, beats = [], True, True
    for code in INDICES:
        row = scores[code]
        within = all(abs(value - float(key.split("@")[1])) <= 0.03
                     for key, value in row["v2"]["coverage"].items())
        pinball = row["v2_vs_v1"]["all"]["pinball_prices"]["change"]
        eligible = eligible and within and pinball <= 0.005
        beats = beats and row["v2_vs_v1"]["all"]["qlike_range"]["change"] < 0
        qlikes.append(row["v2"]["means"]["qlike_range"])
    return {"selection_qlike": sum(qlikes) / len(qlikes), "eligible": eligible,
            "beats_v1_qlike_both": beats}


def design(arguments: argparse.Namespace) -> int:
    if V2_FROZEN.exists():
        raise SystemExit("v2 is frozen; no further design trials")
    WORK.mkdir(parents=True, exist_ok=True)
    log = WORK / "trials.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() \
        else []
    if len(entries) >= BUDGET:
        raise SystemExit("Declared search budget is spent")
    if not entries:
        (WORK / "declaration.json").write_text(json.dumps({
            "selection_rule": SELECTION_RULE, "declared_variants": DECLARED_VARIANTS,
            "budget": BUDGET, "declared_at": datetime.now(timezone.utc).isoformat()},
            indent=1))
    spec = _spec(arguments)
    inputs = _inputs(DESIGN_END)  # nothing after the design period is even loaded
    scores = run_pair(spec, DESIGN_START, DESIGN_END, inputs)
    headline = _headline(scores)
    entry = {"trial": len(entries) + 1, "name": arguments.name, "spec": spec.describe(),
             "ran_at": datetime.now(timezone.utc).isoformat(),
             "calculation_digest": v2_calculation_digest(), "dataset_digest": inputs.digest,
             "headline": headline}
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
    (WORK / f"trial_{entry['trial']:02d}.json").write_text(json.dumps(
        {"entry": entry, "scores": scores}, indent=1, sort_keys=True, default=str))
    print(json.dumps({"trial": entry["trial"], "name": arguments.name, **headline}))
    for code in INDICES:
        pair = scores[code]["v2_vs_v1"]
        p_value = pair["all"]["qlike_range"]["dm_p"]
        print(f"  {code}: qlike v2 {scores[code]['v2']['means']['qlike_range']:.4f} "
              f"v1 {scores[code]['v1']['means']['qlike_range']:.4f} "
              f"change {100 * pair['all']['qlike_range']['change']:+.2f}% "
              f"(p={'n/a' if p_value is None else f'{p_value:.3f}'}); pinball change "
              f"{100 * pair['all']['pinball_prices']['change']:+.2f}%; event sessions "
              f"{pair['event_sessions']['count']} qlike change "
              f"{100 * pair['event_sessions']['qlike_range']['change']:+.2f}%")
    return 0


def freeze(trial: int) -> int:
    log = WORK / "trials.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    chosen = next(entry for entry in entries if entry["trial"] == trial)
    if chosen["calculation_digest"] != v2_calculation_digest():
        raise SystemExit("Code, events or expiries changed since that trial; rerun it")
    frozen = {
        "study_key": "wingspan-session-ohlc-v2", "model_key": "wingspan-v2",
        "spec": chosen["spec"], "trial": trial, "trial_name": chosen["name"],
        "variants_tried": len(entries), "budget": BUDGET,
        "calculation_digest": v2_calculation_digest(),
        "design_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
        "design_dataset_digest": chosen["dataset_digest"],
        "selection_rule": SELECTION_RULE, "forward_rule": FORWARD_RULE,
        "design_period": [DESIGN_START.isoformat(), DESIGN_END.isoformat()],
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "label": "Simulated statistical estimate for research. Not investment advice.",
    }
    with V2_FROZEN.open("x", encoding="utf-8") as handle:  # freezing happens once
        json.dump(frozen, handle, indent=1, sort_keys=True)
        handle.write("\n")
    print(f"Frozen v2 trial {trial} ({chosen['name']}) -> {V2_FROZEN}")
    return 0


def indicative() -> int:
    if not V2_FROZEN.exists():
        raise SystemExit("Freeze v2 first; 2023+ numbers come only after the freeze")
    frozen = json.loads(V2_FROZEN.read_text())
    spec = V2Spec(V1_SPEC, terms=tuple(frozen["spec"]["terms"]),
                  parts=tuple(frozen["spec"]["parts"]),
                  pooled_expiry=frozen["spec"]["pooled_expiry"],
                  matched=frozen["spec"]["matched"], scaled=frozen["spec"]["scaled"])
    scores = run_pair(spec, SEEN_START, SEEN_END, _inputs(SEEN_END))
    path = WORK / "indicative_2023_2026.json"
    path.write_text(json.dumps({"label": "indicative: period already seen", "scores": scores},
                               indent=1, sort_keys=True, default=str))
    print(f"wrote {path} (indicative: period already seen)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("design")
    run.add_argument("--name", required=True)
    run.add_argument("--terms", default="")
    run.add_argument("--parts", default="0,1,2,3")
    run.add_argument("--pooled", action="store_true")
    run.add_argument("--matched", action="store_true")
    run.add_argument("--scaled", action="store_true")
    chosen = commands.add_parser("freeze")
    chosen.add_argument("--trial", type=int, required=True)
    commands.add_parser("indicative")
    arguments = parser.parse_args()
    if arguments.command == "design":
        return design(arguments)
    if arguments.command == "freeze":
        return freeze(arguments.trial)
    return indicative()


if __name__ == "__main__":
    raise SystemExit(main())
