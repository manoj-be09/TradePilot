"""Reconcile Wingspan's raw sources into digest-pinned design and holdout artifacts.

Usage (from the repo root, after scripts/wingspan-fetch.py):
  .venv/bin/python -I scripts/wingspan-build-dataset.py --raw work/wingspan/raw \
      --out work/wingspan/dataset

Writes design/ (sessions to 2022-12-31) and holdout/ (2023-01-01 to 2026-11-30) artifacts,
`dataset_manifest.json` (digests, trial manifests, the fixed source policy) and `qa.json`
(every disagreement, gap, rejected date and special session). Private data stays in work/.
"""

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from packages.forecasting.wingspan_data import (  # noqa: E402
    DEFAULT_TOLERANCE,
    INSTRUMENTS,
    PRICE_FIELDS,
    SessionRecord,
    calendar_gaps,
    jsonable,
    load_sources,
    muhurat_checks,
    reconcile,
    special_reason,
)
from packages.forecasting.wingspan_study import (  # noqa: E402
    DESIGN_END,
    HOLDOUT_END,
    HOLDOUT_START,
    index_artifact,
    sessions_artifact,
    sha256,
    trial_manifest,
    vix_artifact,
)

DECLARED_SEARCH_BUDGET = 20
EXPERIMENT = "wingspan-session-ohlc"
FIELDS = {"NIFTY": PRICE_FIELDS, "SENSEX": PRICE_FIELDS, "VIX": ("close",)}


def _period(day: date) -> str | None:
    if day <= DESIGN_END:
        return "design"
    if HOLDOUT_START <= day <= HOLDOUT_END:
        return "holdout"
    return None


def _qa(code: str, records: list[SessionRecord], sources: Any) -> dict[str, Any]:
    by_year: dict[str, Counter[str]] = {}
    for record in records:
        by_year.setdefault(str(record.day.year), Counter())[record.status] += 1
    accepted = {record.day: record.observation for record in records
                if record.accepted and record.observation is not None}
    special = [{"day": record.day.isoformat(), "reason": special_reason(record.day),
                "status": record.status} for record in records
               if special_reason(record.day) is not None]
    checks = [{"day": check.day.isoformat(), "present": check.present,
               "range_vs_recent_median": None if check.range_ratio is None
               else round(check.range_ratio, 3)}
              for check in muhurat_checks(accepted)] if code != "VIX" else []
    return {
        "status_counts": dict(Counter(record.status for record in records)),
        "status_by_year": {year: dict(counts) for year, counts in sorted(by_year.items())},
        "coverage": {"upstox": [min(sources.primary).isoformat(),
                                max(sources.primary).isoformat()] if sources.primary else None,
                     "nse": [min(sources.official).isoformat(),
                             max(sources.official).isoformat()] if sources.official else None,
                     "yahoo": [min(sources.yahoo).isoformat(),
                               max(sources.yahoo).isoformat()] if sources.yahoo else None},
        "primary_conflicts": sorted(day.isoformat() for day in sources.primary_conflicts),
        "suspect_timestamps": len(sources.suspect),
        "yahoo_unusable_rows": sources.yahoo_unusable,
        "nse_invalid_files": sources.invalid_files,
        "not_accepted": [jsonable(record) for record in records if not record.accepted],
        "minor_differences": [jsonable(record) for record in records
                              if record.status == "minor_difference"],
        "special_sessions": special,
        "muhurat_checks": checks,
        "gaps_over_5_days": [[a.isoformat(), b.isoformat()]
                             for a, b in calendar_gaps(sorted(accepted))],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=Path("work/wingspan/raw"))
    parser.add_argument("--out", type=Path, default=Path("work/wingspan/dataset"))
    arguments = parser.parse_args()
    records: dict[str, list[SessionRecord]] = {}
    qa: dict[str, Any] = {}
    for code in INSTRUMENTS:
        sources = load_sources(arguments.raw, code)
        records[code] = [record for record in reconcile(
            sources.primary, sources.official, sources.yahoo, fields=FIELDS[code],
            tolerance=DEFAULT_TOLERANCE,
            primary_conflicts=frozenset(sources.primary_conflicts),
            suspect=frozenset(sources.suspect)) if _period(record.day) is not None]
        qa[code] = _qa(code, records[code], sources)
        print(f"{code}: {qa[code]['status_counts']}", flush=True)
    sets = {code: {record.day for record in rows if record.status != "rejected"}
            for code, rows in records.items()}
    qa["calendar_differences"] = {
        f"{a}_not_{b}": sorted(day.isoformat() for day in sets[a] - sets[b])
        for a, b in (("NIFTY", "SENSEX"), ("SENSEX", "NIFTY"), ("NIFTY", "VIX"),
                     ("VIX", "NIFTY"))}
    digests: dict[str, str] = {}
    raw_artifacts: dict[str, bytes] = {}
    for period in ("design", "holdout"):
        target = arguments.out / period
        target.mkdir(parents=True, exist_ok=True)
        rows = {code: [record for record in records[code] if _period(record.day) == period]
                for code in INSTRUMENTS}
        artifacts = {
            "NIFTY": index_artifact("NIFTY", INSTRUMENTS["NIFTY"].upstox_key, rows["NIFTY"]),
            "SENSEX": index_artifact("SENSEX", INSTRUMENTS["SENSEX"].upstox_key,
                                     rows["SENSEX"]),
            "VIX": vix_artifact(rows["VIX"]),
            "sessions": sessions_artifact(rows),
        }
        for name, raw in artifacts.items():
            (target / f"{name}.json").write_bytes(raw)
            digests[f"{period}/{name}"] = sha256(raw)
            raw_artifacts[f"{period}/{name}"] = raw
    trials = {code: trial_manifest(raw_artifacts[f"design/{code}"],
                                   raw_artifacts[f"holdout/{code}"], experiment=EXPERIMENT,
                                   trials=1, budget=DECLARED_SEARCH_BUDGET).model_dump(mode="json")
              for code in ("NIFTY", "SENSEX")}
    log_path = arguments.raw / "fetch_log.jsonl"
    manifest = {
        "artifact_digests": digests,
        "trials": trials,
        "declared_search_budget": DECLARED_SEARCH_BUDGET,
        "policy": {
            "primary": "Upstox public daily candles",
            "official": "NSE ind_close_all (NIFTY 50, India VIX); none reachable for SENSEX",
            "cross_check": "Yahoo Finance chart data; never used to supply a value",
            "rounding_points": str(DEFAULT_TOLERANCE.rounding),
            "gross_relative": str(DEFAULT_TOLERANCE.gross),
            "fields": {code: list(fields) for code, fields in FIELDS.items()},
        },
        "fetch_log_sha256": sha256(log_path.read_bytes()) if log_path.exists() else None,
    }
    (arguments.out / "dataset_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    (arguments.out / "qa.json").write_text(json.dumps(qa, indent=2, sort_keys=True),
                                           encoding="utf-8")
    print(json.dumps({key: value[:12] for key, value in digests.items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
