"""Wingspan's append-only forecast store, the nightly run and the forward scorecard.

One record per index, target session and model version holds what was issued (or why it
abstained), when, and from which inputs, spec and code. Outcomes and scores are separate
records attached once the session's data is confirmed. Nothing is ever edited: issuing again
returns the existing record, and the database refuses UPDATE and DELETE on both tables.

Simulated statistical estimate for research. Not investment advice. Nothing here feeds paper
or live trading, strategy ranking, sizing or risk limits.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from math import sqrt
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from packages.database.models import WingspanForecast, WingspanOutcome
from packages.forecasting.nse_expiries import record_listing
from packages.forecasting.scoring import diebold_mariano
from packages.forecasting.wingspan import PRICES, PROBABILITIES
from packages.forecasting.wingspan_daily import (
    LABEL,
    RAW,
    RETRIABLE,
    DailyInputs,
    Issued,
    ModelVersion,
    SessionPlan,
    build_inputs,
    cached_timing,
    issue,
    outcome_for,
    plan_sessions,
    quality_problem,
    refresh_raw,
    score,
)
from packages.forecasting.wingspan_data import FORECAST_INDICES, IST, SourceError

# Before this time a retriable abstention is not stored: the evening's data may still arrive.
FINAL_ATTEMPT = time(22, 0)
NO_CONCLUSION_BEFORE = 60
DECISION_REVIEW_AT = 120
ROLLING = 60
COVERAGE_LIMITS = (0.65, 0.92)  # rolling 80%-band coverage outside this suppresses the card
REPORTS = Path("work/wingspan/forward")


# --- the store ------------------------------------------------------------------------------


def save_issued(session: Session, issued: Issued, issued_at: datetime,
                received_at: datetime | None) -> tuple[WingspanForecast, bool]:
    """Insert once; an existing record for the same key is returned unchanged (idempotent)."""
    existing = session.scalar(select(WingspanForecast).where(
        WingspanForecast.index_code == issued.index_code,
        WingspanForecast.target_session == issued.target,
        WingspanForecast.model_version == issued.model))
    if existing is not None:
        return existing, False
    row = WingspanForecast(
        index_code=issued.index_code, target_session=issued.target,
        model_version=issued.model, issued_at=issued_at, inputs_as_of=issued.latest,
        data_received_at=received_at, dataset_digest=issued.dataset_digest,
        spec_digest=issued.spec_digest, code_digest=issued.code_digest,
        status="ABSTAINED" if issued.abstained else "ISSUED",
        abstention_reason=issued.abstained, outputs=dict(issued.outputs))
    try:
        with session.begin_nested():
            session.add(row)
    except IntegrityError:  # issued concurrently: keep the first
        found = session.scalar(select(WingspanForecast).where(
            WingspanForecast.index_code == issued.index_code,
            WingspanForecast.target_session == issued.target,
            WingspanForecast.model_version == issued.model))
        if found is None:
            raise
        return found, False
    return row, True


def attach_outcomes(session: Session, inputs: DailyInputs, now: datetime) -> list[str]:
    """Score every issued forecast whose session is now confirmed; record disputed ones."""
    attached: list[str] = []
    waiting = session.scalars(
        select(WingspanForecast).outerjoin(
            WingspanOutcome, WingspanOutcome.forecast_id == WingspanForecast.id)
        .where(WingspanForecast.status == "ISSUED", WingspanOutcome.id.is_(None))
        .order_by(WingspanForecast.target_session)).all()
    for forecast in waiting:
        state, candle = outcome_for(inputs, forecast.index_code, forecast.target_session)
        if state == "waiting":
            continue
        outcome: dict[str, Any]
        if state == "ready" and candle is not None:
            outcome = {"open": candle[0], "high": candle[1], "low": candle[2], "close": candle[3]}
            scores = score(forecast.outputs, candle)
            status = "SCORED"
        else:
            outcome, scores, status = {"reason": "session_data_disputed"}, {}, "UNAVAILABLE"
        try:
            with session.begin_nested():
                session.add(WingspanOutcome(forecast_id=forecast.id, recorded_at=now,
                                            status=status, outcome=outcome, scores=scores))
        except IntegrityError:
            continue
        attached.append(f"{forecast.model_version} {forecast.index_code} "
                        f"{forecast.target_session} {status}")
    return attached


# --- the nightly run -------------------------------------------------------------------------


@dataclass
class DailyRun:
    plan: SessionPlan | None = None
    issued: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # retriable abstentions not stored yet
    attached: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def retry(self) -> bool:
        return bool(self.held)

    def summary(self) -> str:
        parts = [f"issued {len(self.issued)}", f"held {len(self.held)}",
                 f"outcomes {len(self.attached)}"]
        if self.plan is not None and self.plan.target is not None:
            parts.insert(0, f"target {self.plan.target}")
        return ", ".join(parts)


def run_daily(factory: sessionmaker[Session], models: Sequence[ModelVersion], now: datetime,
              raw: Path = RAW, *, fetch: bool = True,
              timing_lookup: Callable[[date], Any] | None = None,
              inputs_builder: Callable[[Path, date], DailyInputs] | None = None) -> DailyRun:
    """Refresh data, attach yesterday's outcomes, issue the next session's forecasts."""
    run = DailyRun()
    local = now.astimezone(IST)
    received: datetime | None = None
    if fetch:
        refreshed = refresh_raw(raw, local.date())
        received = refreshed.received_at
        run.problems.extend(refreshed.problems)
    timing = timing_lookup or cached_timing(raw, local.date())
    try:
        run.plan = plan_sessions(now, timing)
    except (SourceError, OSError, ValueError) as error:
        run.problems.append(f"timings: {type(error).__name__}")
        run.plan = SessionPlan(None, None, None, "source_unavailable")
    plan = run.plan
    inputs: DailyInputs | None = None
    problem: str | None = None
    if plan.latest is not None:
        try:
            inputs = (inputs_builder or build_inputs)(raw, plan.latest)
            problem = quality_problem(inputs, plan.latest)
        except (SourceError, OSError, ValueError) as error:
            run.problems.append(f"inputs: {type(error).__name__}: {error}")
            problem = "source_unavailable"
    if fetch and plan.latest is not None:
        try:  # private listing of NIFTY expiries for the frozen v2 model's expiry terms
            run.problems.extend([] if record_listing(plan.latest).startswith(("recorded",
                                                                              "already"))
                                else [f"expiry listing for {plan.latest} not posted yet"])
        except (OSError, ValueError, KeyError) as error:
            run.problems.append(f"expiry listing: {type(error).__name__}")
    with factory() as session:
        if inputs is not None:
            run.attached = attach_outcomes(session, inputs, now)
        if plan.target is not None and plan.abstained != "target_session_started":
            for model in models:
                for code in FORECAST_INDICES:
                    issued = issue(model, code, inputs, plan, problem)
                    if issued.abstained in RETRIABLE and local.time() < FINAL_ATTEMPT:
                        run.held.append(f"{model.key} {code}: {issued.abstained}")
                        continue
                    _, created = save_issued(session, issued, now, received)
                    if created:
                        run.issued.append(f"{model.key} {code} {issued.target}: "
                                          f"{issued.abstained or 'issued'}")
        session.commit()
    return run


# --- the forward scorecard ------------------------------------------------------------------


def wilson(hits: int, count: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for a proportion."""
    if count == 0:
        return None
    p = hits / count
    centre = (p + z * z / (2 * count)) / (1 + z * z / count)
    half = z * sqrt(p * (1 - p) / count + z * z / (4 * count * count)) / (1 + z * z / count)
    return max(0.0, centre - half), min(1.0, centre + half)


def _coverage(scored: Sequence[Mapping[str, Any]], level: str,
              names: Sequence[str] = PRICES) -> dict[str, Any] | None:
    flags = [bool(item["hits"][name][level]) for item in scored for name in names]
    if not flags:
        return None
    return {"hits": sum(flags), "count": len(flags), "coverage": sum(flags) / len(flags),
            "interval": wilson(sum(flags), len(flags)), "sessions": len(scored)}


def _comparison(model: Sequence[float], baseline: Sequence[float]) -> dict[str, Any] | None:
    if not model or len(model) != len(baseline):
        return None
    mean_model, mean_base = sum(model) / len(model), sum(baseline) / len(baseline)
    found: dict[str, Any] = {"model": mean_model, "baseline": mean_base, "count": len(model),
                             "change": None if mean_base <= 0 else mean_model / mean_base - 1}
    if len(model) >= 20:
        test = diebold_mariano(model, baseline)
        found["dm_p"] = test.p_two_sided
    return found


def scorecard(scored: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Coverage with Wilson intervals, pinball and QLIKE against the VIX baseline, Brier.

    `scored` holds the score dicts of one model and index, oldest first.
    """
    count = len(scored)
    stage = ("no conclusion yet" if count < NO_CONCLUSION_BEFORE else
             "monitoring" if count < DECISION_REVIEW_AT else "decision review due")
    card: dict[str, Any] = {"label": LABEL, "sessions": count, "stage": stage}
    card["coverage_80"] = _coverage(scored, "0.80")
    card["coverage_95"] = _coverage(scored, "0.95")
    rolling = scored[-ROLLING:]
    card["rolling_coverage_80"] = _coverage(rolling, "0.80") if count >= ROLLING else None
    paired = [item for item in scored if "pinball_vix" in item]
    card["pinball_vs_vix"] = _comparison([item["pinball"]["prices"] for item in paired],
                                         [item["pinball_vix"]["prices"] for item in paired])
    qlike_pairs = [item for item in paired if item.get("qlike") is not None
                   and item.get("qlike_vix") is not None]
    card["qlike_vs_vix"] = _comparison([item["qlike"] for item in qlike_pairs],
                                       [item["qlike_vix"] for item in qlike_pairs])
    card["brier"] = {}
    for name in PROBABILITIES:
        rows = [item for item in scored if "brier_vix" in item]
        card["brier"][name] = {
            "vs_vix": _comparison([item["brier"][name] for item in rows],
                                  [item["brier_vix"][name] for item in rows]),
            "vs_climatology": _comparison(
                [item["brier"][name] for item in scored if "brier_climatology" in item],
                [item["brier_climatology"][name] for item in scored
                 if "brier_climatology" in item])}
    return card


def suppression(card: Mapping[str, Any], latest: WingspanForecast | None) -> str | None:
    """Why the card must show 'unavailable', if it must."""
    if latest is None:
        return "no forecast issued yet"
    if latest.status == "ABSTAINED":
        return f"latest forecast abstained: {latest.abstention_reason}"
    rolling = card.get("rolling_coverage_80")
    if rolling is not None and not (COVERAGE_LIMITS[0] <= rolling["coverage"]
                                    <= COVERAGE_LIMITS[1]):
        return (f"rolling {ROLLING}-session 80% band coverage is "
                f"{100 * rolling['coverage']:.0f}%, outside 65-92%")
    return None


def load_track(session: Session, model: str, code: str) -> tuple[
        list[tuple[WingspanForecast, WingspanOutcome | None]], WingspanForecast | None]:
    rows = session.execute(
        select(WingspanForecast, WingspanOutcome).outerjoin(
            WingspanOutcome, WingspanOutcome.forecast_id == WingspanForecast.id)
        .where(WingspanForecast.model_version == model, WingspanForecast.index_code == code)
        .order_by(WingspanForecast.target_session)).all()
    track: list[tuple[WingspanForecast, WingspanOutcome | None]] = [
        (row[0], row[1]) for row in rows]
    return track, (track[-1][0] if track else None)


def overview(session: Session, models: Sequence[str], now: datetime,
             recent: int = 10) -> dict[str, Any]:
    """Everything the read-only API and the weekly report show."""
    found: dict[str, Any] = {"label": LABEL, "generated_at": now.isoformat(), "models": []}
    for model in models:
        indices = []
        for code in FORECAST_INDICES:
            track, latest = load_track(session, model, code)
            scored = [outcome.scores for _, outcome in track
                      if outcome is not None and outcome.status == "SCORED"]
            card = scorecard(scored)
            reason = suppression(card, latest)
            if latest is not None and reason is None and latest.target_session < (
                    now.astimezone(IST).date() - timedelta(days=5)):
                reason = (f"latest forecast is for {latest.target_session}: "
                          "the nightly run is behind")
            indices.append({
                "index": code, "unavailable": reason,
                "latest": None if latest is None else _forecast_json(latest),
                "scorecard": card,
                "recent": [{**_forecast_json(forecast, brief=True),
                            "outcome": None if outcome is None else outcome.status,
                            "close_in_80": None if outcome is None or not outcome.scores
                            else outcome.scores["hits"]["close"]["0.80"],
                            "close_in_95": None if outcome is None or not outcome.scores
                            else outcome.scores["hits"]["close"]["0.95"]}
                           for forecast, outcome in track[-recent:]][::-1],
            })
        found["models"].append({"model": model, "indices": indices})
    return found


def _forecast_json(row: WingspanForecast, brief: bool = False) -> dict[str, Any]:
    found: dict[str, Any] = {
        "target_session": row.target_session.isoformat(), "status": row.status,
        "abstention_reason": row.abstention_reason, "issued_at": row.issued_at.isoformat(),
        "inputs_as_of": None if row.inputs_as_of is None else row.inputs_as_of.isoformat()}
    if not brief:
        found["outputs"] = row.outputs
        found["dataset_digest"] = row.dataset_digest
        found["code_digest"] = row.code_digest
    return found


def write_weekly(session: Session, models: Sequence[str], now: datetime,
                 directory: Path = REPORTS) -> Path | None:
    """Write this ISO week's private scorecard once (work/, never committed)."""
    year, week, _ = now.astimezone(IST).isocalendar()
    path = directory / f"scorecard-{year}-W{week:02d}.md"
    if path.exists():
        return None
    data = overview(session, models, now)
    lines = [f"# Wingspan forward scorecard, {year} week {week}", "", f"_{LABEL}_", "",
             f"Generated {now.astimezone(IST):%Y-%m-%d %H:%M} IST. No conclusion is drawn "
             f"before {NO_CONCLUSION_BEFORE} scored sessions; the decision review is at "
             f"{DECISION_REVIEW_AT}+.", ""]
    for model in data["models"]:
        for item in model["indices"]:
            card = item["scorecard"]
            lines.append(f"## {model['model']} {item['index']}: {card['sessions']} scored "
                         f"sessions ({card['stage']})")
            if item["unavailable"]:
                lines.append(f"- Card unavailable: {item['unavailable']}")
            for key in ("coverage_80", "coverage_95", "rolling_coverage_80"):
                value = card.get(key)
                if value:
                    low, high = value["interval"]
                    lines.append(f"- {key}: {100 * value['coverage']:.1f}% "
                                 f"({value['hits']}/{value['count']} band checks, 95% interval "
                                 f"{100 * low:.1f}-{100 * high:.1f}%)")
            for key in ("pinball_vs_vix", "qlike_vs_vix"):
                value = card.get(key)
                if value and value["change"] is not None:
                    lines.append(f"- {key}: {100 * value['change']:+.1f}% over {value['count']} "
                                 f"sessions (DM p = {value.get('dm_p', 'n/a')})")
            lines.append("")
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
