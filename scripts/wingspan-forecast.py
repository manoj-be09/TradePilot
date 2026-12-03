"""Print the next-session Wingspan forecast for NIFTY 50 and SENSEX (frozen models).

Usage (from the repo root, after the close; on Windows use .venv\\Scripts\\python.exe):
  .venv/bin/python -I scripts/wingspan-forecast.py            # refresh data, print
  .venv/bin/python -I scripts/wingspan-forecast.py --no-fetch # use the private raw store as is
  .venv/bin/python -I scripts/wingspan-forecast.py --store    # also record it (same as nightly)

The first run downloads about 19 years of public daily data into work/wingspan/daily_raw
(private; never committed), which takes a while because NSE's archive is one file a day.
The command checks that the latest NSE/BSE session is complete and confirmed by a second
source and abstains with a reason otherwise. Simulated statistical estimate for research.
Not investment advice.
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.wingspan_daily import (  # noqa: E402
    LABEL,
    RAW,
    build_inputs,
    cached_timing,
    issue,
    plan_sessions,
    quality_problem,
    refresh_raw,
)
from packages.forecasting.wingspan_data import FORECAST_INDICES, IST  # noqa: E402
from packages.forecasting.wingspan_models import active_models  # noqa: E402

NAMES = {"NIFTY": "NIFTY 50", "SENSEX": "SENSEX"}
EXPLAIN = {
    "session_not_complete": "the latest session has not finished (run after about 16:00 IST)",
    "target_session_started": "the next session has already opened; forecasts are issued only "
                              "before the open",
    "latest_session_missing": "the latest session's data is not available yet",
    "latest_session_unconfirmed": "the latest session is not yet confirmed by a second source",
    "vix_unconfirmed": "India VIX for the latest session is not yet confirmed",
    "latest_session_disputed": "sources disagree about the latest session",
    "implausible_move": "the latest move is implausibly large; check the data",
    "special_session": "the next session is a special (Muhurat or weekend) session",
    "code_changed": "the model's code differs from the frozen version",
    "exchanges_disagree": "NSE and BSE list different sessions",
}


def _band(values: list[float], low: int, high: int) -> str:
    return f"{values[low]:,.0f} to {values[high]:,.0f}"


def show(code: str, model: str, outputs: dict[str, Any], abstained: str | None) -> None:
    print(f"\n{NAMES[code]} ({model})")
    if abstained:
        print(f"  No forecast: {EXPLAIN.get(abstained, abstained)} [{abstained}]")
        return
    q = outputs["quantiles"]
    close = outputs["previous"]["close"]
    print(f"  Previous close ({outputs['previous_session']}): {close:,.2f}")
    print("               middle     50% range              80% range              "
          "95% range")
    for name in ("open", "high", "low", "close"):
        values = q[name]
        print(f"  {name.capitalize():>6}  {values[3]:>10,.0f}   {_band(values, 2, 4):>20}   "
              f"{_band(values, 1, 5):>20}   {_band(values, 0, 6):>20}")
    print(f"  Expected high-low range: {outputs['expected_range']:,.0f} points "
          f"({outputs['expected_range_pct']:.2f}% of the previous close)")
    if "vix_implied_move_points" in outputs:
        print(f"  For comparison, India VIX {outputs['vix']:.2f} implies a typical daily move of "
              f"{outputs['vix_implied_move_points']:,.0f} points "
              f"({outputs['vix_implied_move_pct']:.2f}%)")
    p = outputs["probabilities"]
    print(f"  Chance the day trades above the previous high: {100 * p['break_high']:.0f}%")
    print(f"  Chance the day trades below the previous low:  {100 * p['break_low']:.0f}%")
    print(f"  Chance of closing up: {100 * p['close_up']:.0f}%  -- {outputs['close_up_note']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--store", action="store_true",
                        help="record the forecasts and outcomes in the database")
    arguments = parser.parse_args()
    now = datetime.now(timezone.utc)
    print(LABEL)
    if arguments.store:
        from packages.database.session import build_session_factory  # noqa: PLC0415
        from packages.forecasting.wingspan_store import run_daily  # noqa: PLC0415
        run = run_daily(build_session_factory(), active_models(), now, arguments.raw,
                        fetch=not arguments.no_fetch)
        print(run.summary())
        for line in run.issued + run.held + run.attached + run.problems:
            print(" ", line)
        return 0
    if not arguments.no_fetch:
        report = refresh_raw(arguments.raw, now.astimezone(IST).date())
        for problem in report.problems:
            print(f"  data problem: {problem}")
    plan = plan_sessions(now, cached_timing(arguments.raw, now.astimezone(IST).date()))
    inputs = build_inputs(arguments.raw, plan.latest) if plan.latest is not None else None
    problem = quality_problem(inputs, plan.latest) if inputs is not None and plan.latest \
        else None
    if plan.target is not None:
        print(f"Forecast for the session on {plan.target:%A %d %B %Y}, from data up to the "
              f"{plan.latest} close.")
    for model in active_models():
        for code in FORECAST_INDICES:
            issued = issue(model, code, inputs, plan, problem)
            show(code, model.key, dict(issued.outputs), issued.abstained)
    print(f"\n{LABEL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
