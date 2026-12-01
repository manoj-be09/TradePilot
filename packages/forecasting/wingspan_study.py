"""Wingspan's frozen study: digest-pinned inputs, one frozen spec, one holdout run.

The dataset builder writes each period to its own files: design (sessions to 2022-12-31) and
holdout (2023-01-01 onward). Index OHLC uses the repository's `DailyResearchDataset` contract,
India VIX closes use the `{date: close}` file `packages/learning/features.py` reads, and a
sessions file carries every date's reconciliation status and special-session flag. Design
runs read only the design files, after `prepare_daily_windows` has checked them against a
`TrialManifest` whose separate holdout digest makes it reject any input that runs past the
design period. Freezing pins the spec, every artifact digest, the calculation source and the
number of variants tried. The holdout runs once, only if all of those still match and no
earlier receipt exists. A digest proves identity, not an access boundary: whoever builds the
dataset can read every file (see HOLDOUT_ACCESS_AUDIT.md).
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.forecasting.wingspan import CalendarDay, WingspanSpec
from packages.forecasting.wingspan_data import (
    ACCEPTED,
    IST,
    SessionRecord,
    jsonable,
    special_reason,
)
from packages.learning.features import EVENTS, Context
from packages.market_data.contracts import HistoricalBar
from packages.regime.candidate_registry import TrialManifest, fingerprint
from packages.regime.research_identity import research_code_digest
from packages.regime.research_inputs import DailyResearchDataset, prepare_daily_windows

ROOT = Path(__file__).resolve().parents[2]
WARMUP_START = date(2008, 1, 1)
DESIGN_START = date(2016, 12, 1)
DESIGN_END = date(2022, 12, 31)
HOLDOUT_START = date(2023, 1, 1)
HOLDOUT_END = date(2026, 11, 30)
PROVIDER = "wingspan"
PERIODS = ("design", "holdout")
INDEX_FILES = ("NIFTY", "SENSEX")
CALCULATION_FILES = (
    "packages/forecasting/volatility.py",
    "packages/forecasting/scoring.py",
    "packages/forecasting/wingspan.py",
    "packages/forecasting/wingspan_data.py",
    "packages/forecasting/wingspan_eval.py",
    "packages/forecasting/wingspan_study.py",
)


def calculation_digest(files: Sequence[str] = CALCULATION_FILES) -> str:
    """Hash the declared calculation source with names and byte boundaries (as research does)."""
    digest = hashlib.sha256()
    for name in files:
        source = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(len(source).to_bytes(8, "big"))
        digest.update(source)
    return digest.hexdigest()


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# --- artifacts ------------------------------------------------------------------------------


def index_artifact(code: str, instrument_key: str, records: Sequence[SessionRecord]) -> bytes:
    """Accepted sessions of one index as a `DailyResearchDataset` (stamped at the 15:30 close)."""
    bars = [HistoricalBar(
        timestamp=datetime.combine(record.day, time(15, 30), IST),
        open=record.observation.open, high=record.observation.high,
        low=record.observation.low, close=record.observation.close, volume=0)
        for record in records if record.accepted and record.observation is not None]
    dataset = DailyResearchDataset(provider=PROVIDER, instrument_key=instrument_key, bars=bars)
    return dataset.model_dump_json().encode("utf-8")


def vix_artifact(records: Sequence[SessionRecord]) -> bytes:
    """Accepted India VIX closes in the `{date: close}` form `learning/features.py` loads."""
    closes = {record.day.isoformat(): str(record.observation.close)
              for record in records if record.accepted and record.observation is not None}
    return json.dumps(closes, sort_keys=True).encode("utf-8")


def sessions_artifact(records: Mapping[str, Sequence[SessionRecord]]) -> bytes:
    """Every date's status, sources, differences and special-session flag, per instrument."""
    payload = {code: [{**jsonable(record), "special": special_reason(record.day)}
                      for record in rows] for code, rows in records.items()}
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def trial_manifest(design_raw: bytes, holdout_raw: bytes, *, experiment: str,
                   trials: int, budget: int) -> TrialManifest:
    """Windows and digests for one index; the separate holdout digest keeps design input short."""

    def days(raw: bytes) -> list[date]:
        data = DailyResearchDataset.model_validate_json(raw)
        return [bar.timestamp.astimezone(IST).date() for bar in data.bars]

    design, holdout = days(design_raw), days(holdout_raw)
    return TrialManifest(
        dataset_digest=sha256(design_raw), holdout_artifact_digest=sha256(holdout_raw),
        calculation_digest=research_code_digest(), cost_model_id="none-forecast-only",
        experiment_family=experiment, trial_number=trials, declared_search_budget=budget,
        seed=0,
        train_start=design[0], train_end=max(day for day in design if day < DESIGN_START),
        validation_start=min(day for day in design if day >= DESIGN_START),
        validation_end=design[-1], holdout_start=holdout[0], holdout_end=holdout[-1],
    )


# --- loading ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexInput:
    code: str
    calendar: tuple[CalendarDay, ...]
    statuses: Mapping[date, str]


@dataclass(frozen=True)
class StudyInputs:
    indices: Mapping[str, IndexInput]
    vix: Mapping[date, float]
    events: frozenset[date]
    digests: Mapping[str, str]


def _calendar(bars: Sequence[HistoricalBar], rows: Sequence[Mapping[str, Any]]) -> tuple[
        tuple[CalendarDay, ...], dict[date, str]]:
    """Known sessions in order: accepted ones carry a candle, disputed ones carry none."""
    candles = {bar.timestamp.astimezone(IST).date(): (
        float(bar.open), float(bar.high), float(bar.low), float(bar.close)) for bar in bars}
    days: list[CalendarDay] = []
    statuses: dict[date, str] = {}
    for row in rows:
        day = date.fromisoformat(row["day"])
        status = row["status"]
        statuses[day] = status
        candle = candles.get(day)
        if (status in ACCEPTED) != (candle is not None):
            raise ValueError(f"Artifact and sessions file disagree about {day}")
        if status == "rejected":
            continue  # only the cross-check source had it: not evidence of a session
        days.append(CalendarDay(day=day, candle=candle, special=row.get("special")))
    if len(candles) != sum(1 for item in days if item.candle is not None):
        raise ValueError("Artifact holds a session the sessions file does not accept")
    return tuple(days), statuses


def _read(path: Path, expected: str | None) -> bytes:
    raw = path.read_bytes()
    if expected is not None and sha256(raw) != expected:
        raise ValueError(f"{path.name} does not match its pinned digest")
    return raw


def load_inputs(directory: Path, periods: Sequence[str],
                trials: Mapping[str, TrialManifest],
                pinned: Mapping[str, str] | None = None,
                events: Path = EVENTS) -> StudyInputs:
    """Read the named periods' artifacts; design artifacts must pass `prepare_daily_windows`.

    VIX closes and the owner's scheduled-event calendar load through `learning.features`;
    an absent events file simply means no event days.
    """
    digests: dict[str, str] = {}
    raw: dict[tuple[str, str], bytes] = {}
    for period in periods:
        for name in (*INDEX_FILES, "VIX", "sessions"):
            key = f"{period}/{name}"
            raw[(period, name)] = _read(directory / period / f"{name}.json",
                                        None if pinned is None else pinned[key])
            digests[key] = sha256(raw[(period, name)])
    indices: dict[str, IndexInput] = {}
    for code in INDEX_FILES:
        bars: list[HistoricalBar] = []
        rows: list[Mapping[str, Any]] = []
        for period in periods:
            data = raw[(period, code)]
            if period == "design":
                instrument = DailyResearchDataset.model_validate_json(data).instrument_key
                windows = prepare_daily_windows(data, trials[code], provider=PROVIDER,
                                                instrument_key=instrument)
                if not windows.holdout_input_excluded:
                    raise ValueError("Design input must exclude the holdout period")
            bars.extend(DailyResearchDataset.model_validate_json(data).bars)
            rows.extend(json.loads(raw[(period, "sessions")])[code])
        calendar, statuses = _calendar(bars, rows)
        indices[code] = IndexInput(code, calendar, statuses)
    vix: dict[date, float] = {}
    event_days: frozenset[date] = frozenset()
    for period in periods:
        context = Context.load(events=events, vix=directory / period / "VIX.json")
        vix.update(context.vix)
        event_days = context.events
    return StudyInputs(indices, vix, event_days, digests)


# --- the frozen manifest and the one-time holdout --------------------------------------------


class WingspanStudy(BaseModel):
    """Everything the holdout run must match. Frozen before any 2023+ forecast exists."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    study_key: str = Field(min_length=3, max_length=100)
    objective: str = Field(min_length=20, max_length=1000)
    spec: dict[str, Any]
    trials: dict[str, TrialManifest]
    artifact_digests: dict[str, str]
    calculation_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    design_log_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    variants_tried: int = Field(ge=1, le=1000)
    selection_rule: str = Field(min_length=20, max_length=2000)
    uncertainty_note: str = Field(min_length=20, max_length=1000)
    frozen_at: datetime
    design_start: date = DESIGN_START
    design_end: date = DESIGN_END
    holdout_start: date = HOLDOUT_START
    holdout_end: date = HOLDOUT_END

    @model_validator(mode="after")
    def chronology(self) -> "WingspanStudy":
        if not (WARMUP_START < self.design_start <= self.design_end < self.holdout_start
                <= self.holdout_end):
            raise ValueError("Study windows must be chronological and non-overlapping")
        if any(not key.startswith(PERIODS) for key in self.artifact_digests):
            raise ValueError("Artifact digests must name a period")
        WingspanSpec(**self.spec)  # the spec must be a complete, valid model specification
        return self

    @property
    def manifest(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @property
    def manifest_digest(self) -> str:
        return fingerprint(self.manifest)


def open_holdout(directory: Path, study: WingspanStudy, receipt: Path,
                 events: Path = EVENTS) -> StudyInputs:
    """Release design + holdout inputs once: every pin must match and no receipt may exist."""
    if receipt.exists():
        raise ValueError("The holdout has already been run once for this study")
    if calculation_digest() != study.calculation_digest:
        raise ValueError("Calculation source differs from the frozen study")
    return load_inputs(directory, PERIODS, study.trials, study.artifact_digests, events)


def write_receipt(receipt: Path, study: WingspanStudy, results_raw: bytes) -> None:
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with receipt.open("x", encoding="utf-8") as handle:  # refuses to overwrite
        json.dump({"study_digest": study.manifest_digest,
                   "ran_at": datetime.now(timezone.utc).isoformat(),
                   "results_sha256": sha256(results_raw)}, handle, indent=2)
