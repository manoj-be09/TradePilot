"""Wingspan every day: sessions, data checks, issuing, scoring, the store and the scorecard."""

import json
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from math import log

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

from packages.database import models  # noqa: F401 - register tables
from packages.database.base import Base
from packages.database.models import WingspanForecast, WingspanOutcome
from packages.forecasting.wingspan import CalendarDay, walk_forward
from packages.forecasting.wingspan_daily import (
    LABEL,
    DailyInputs,
    ModelVersion,
    SessionPlan,
    Timing,
    issue,
    outcome_for,
    parse_timings,
    plan_sessions,
    quality_problem,
    score,
)
from packages.forecasting.wingspan_data import IST, Observation, SessionRecord
from packages.forecasting.wingspan_store import (
    attach_outcomes,
    run_daily,
    save_issued,
    scorecard,
    suppression,
    wilson,
)
from tests.unit.test_wingspan_model import SPEC, synthetic


def _ms(day: date, at: time) -> int:
    return int(datetime.combine(day, at, IST).timestamp() * 1000)


def _timing(day: date, start: time = time(9, 15), end: time = time(15, 30),
            bse: bool = True) -> Timing:
    rows = [{"exchange": "NSE", "start_time": _ms(day, start), "end_time": _ms(day, end)}]
    if bse:
        rows.append({"exchange": "BSE", "start_time": _ms(day, start),
                     "end_time": _ms(day, end)})
    return parse_timings(day, json.dumps({"status": "success", "data": rows}).encode())


def _calendar(sessions: dict[date, Timing]):
    def lookup(day: date) -> Timing:
        return sessions.get(day, Timing(day, None, None))
    return lookup


WEEK = {date(2026, 12, d): _timing(date(2026, 12, d)) for d in (1, 2, 3, 4, 7)}


def at_ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), IST).astimezone(timezone.utc)


# --- sessions -------------------------------------------------------------------------------


def test_after_the_close_the_target_is_the_next_listed_session():
    plan = plan_sessions(at_ist(date(2026, 12, 4), 16, 45), _calendar(WEEK))
    assert (plan.latest, plan.target, plan.abstained) == (date(2026, 12, 4), date(2026, 12, 7),
                                                          None)


def test_before_the_close_buffer_the_previous_session_is_latest_and_target_has_begun():
    plan = plan_sessions(at_ist(date(2026, 12, 3), 15, 45), _calendar(WEEK))
    assert plan.latest == date(2026, 12, 2)
    assert plan.abstained == "target_session_started"


def test_late_evening_and_early_morning_plan_the_same_target():
    evening = plan_sessions(at_ist(date(2026, 12, 2), 22, 0), _calendar(WEEK))
    morning = plan_sessions(at_ist(date(2026, 12, 3), 8, 0), _calendar(WEEK))
    assert evening.target == morning.target == date(2026, 12, 3)
    assert evening.abstained is morning.abstained is None


def test_exchanges_must_agree_and_special_hours_are_flagged():
    split = dict(WEEK)
    split[date(2026, 12, 7)] = _timing(date(2026, 12, 7), bse=False)
    assert plan_sessions(at_ist(date(2026, 12, 4), 17), _calendar(split)).abstained == \
        "exchanges_disagree"
    evening = dict(WEEK)
    evening[date(2026, 12, 7)] = _timing(date(2026, 12, 7), time(18, 0), time(19, 10))
    plan = plan_sessions(at_ist(date(2026, 12, 4), 17), _calendar(evening))
    assert plan.target_special == "non_standard_hours"


def test_timings_parser_refuses_malformed_rows():
    bad = {"status": "success", "data": [{"exchange": "NSE", "start_time": "x", "end_time": 1}]}
    with pytest.raises(ValueError):
        parse_timings(date(2026, 12, 1), json.dumps(bad).encode())


# --- data checks and issuing ---------------------------------------------------------------


def _inputs(days: list[CalendarDay], vix: dict[date, float],
            status: str = "verified") -> DailyInputs:
    def records(rows: list[tuple[date, tuple[float, float, float, float]]]) -> list[
            SessionRecord]:
        return [SessionRecord(day, status if at == len(rows) - 1 else "verified",  # type: ignore[arg-type]
                              Observation(day, *(Decimal(str(round(v, 2))) for v in candle)),
                              ("upstox", "nse")) for at, (day, candle) in enumerate(rows)]
    candles = [(day.day, day.candle) for day in days if day.candle is not None]
    vix_rows = [(day, (value, value, value, value)) for day, value in sorted(vix.items())]
    calendars = {code: tuple(days) for code in ("NIFTY", "SENSEX")}
    return DailyInputs({"NIFTY": records(candles), "SENSEX": records(candles),
                        "VIX": records(vix_rows)}, calendars, vix, "d" * 64)


def _model(spec=SPEC) -> ModelVersion:
    return ModelVersion("test-v1", spec.describe(), "c" * 64, lambda: "c" * 64,
                        lambda calendar, vix, target: walk_forward(
                            calendar, vix, spec, report_from=target)[0])


def _plan(days: list[CalendarDay]) -> SessionPlan:
    last = days[-1].day
    return SessionPlan(last, last + timedelta(days=1 if last.weekday() < 4 else 3), None, None)


def test_quality_checks_abstain_on_unconfirmed_missing_and_implausible_data():
    days, vix = synthetic()
    assert quality_problem(_inputs(days, vix), days[-1].day) is None
    assert quality_problem(_inputs(days, vix, "primary_only"), days[-1].day) == \
        "latest_session_unconfirmed"
    assert quality_problem(_inputs(days, vix), days[-1].day + timedelta(days=1)) == \
        "latest_session_missing"
    jump = list(days)
    o, h, low, c = jump[-1].candle
    jump[-1] = replace(jump[-1], candle=(o, h * 1.4, low, h * 1.39))
    assert quality_problem(_inputs(jump, vix), days[-1].day) == "implausible_move"


def test_issued_forecast_is_coherent_labelled_and_has_the_vix_comparison():
    days, vix = synthetic()
    issued = issue(_model(), "NIFTY", _inputs(days, vix), _plan(days), None)
    assert issued.abstained is None
    q = issued.outputs["quantiles"]
    assert issued.outputs["label"] == LABEL
    for at in range(7):
        assert q["low"][at] <= min(q["open"][at], q["close"][at])
        assert max(q["open"][at], q["close"][at]) <= q["high"][at]
    assert all(q[name] == sorted(q[name]) for name in q)
    assert issued.outputs["vix_implied_move_points"] > 0
    assert "baseline_vix" in issued.outputs
    assert "no reliable edge" in issued.outputs["close_up_note"]


def test_changing_data_after_the_latest_session_does_not_change_the_forecast():
    days, vix = synthetic()
    cut = days[:-5]
    later = days[-5:]
    extended = cut + [replace(day, candle=tuple(v * 1.3 for v in day.candle))
                      for day in later]
    plan = _plan(cut)
    first = issue(_model(), "NIFTY", _inputs(cut, vix), plan, None)
    second = issue(_model(), "NIFTY", _inputs(extended, vix), plan, None)
    assert first.outputs == second.outputs


def test_abstentions_carry_their_reason_and_no_numbers():
    days, vix = synthetic()
    plan = _plan(days)
    assert issue(_model(), "NIFTY", _inputs(days, vix), plan,
                 "latest_session_unconfirmed").abstained == "latest_session_unconfirmed"
    special = replace(plan, target_special="muhurat")
    assert issue(_model(), "NIFTY", _inputs(days, vix), special, None).abstained == \
        "special_session"
    changed = replace(_model(), calculation=lambda: "e" * 64)
    found = issue(changed, "NIFTY", _inputs(days, vix), plan, None)
    assert found.abstained == "code_changed" and "quantiles" not in found.outputs


# --- scoring ----------------------------------------------------------------------------------


def _outputs() -> dict:
    levels = [0.025, 0.1, 0.25, 0.5, 0.75, 0.9, 0.975]
    band = {"open": [96, 97, 98, 100, 102, 103, 104], "high": [99, 100, 101, 102, 103, 104, 106],
            "low": [94, 95, 96, 98, 99, 100, 101], "close": [95, 96, 98, 100, 102, 104, 105],
            "range": [1, 2, 3, 4, 5, 6, 8]}
    return {"levels": levels, "quantiles": band, "previous": {"open": 99, "high": 101, "low": 98,
                                                              "close": 100},
            "range_variance": 0.0016, "probabilities": {"close_up": 0.5, "break_high": 0.4,
                                                        "break_low": 0.3},
            "climatology": {"close_up": 0.5, "break_high": 0.5, "break_low": 0.5},
            "baseline_vix": {"quantiles": band, "range_variance": 0.0025,
                             "probabilities": {"close_up": 0.5, "break_high": 0.5,
                                               "break_low": 0.5}}}


def test_scores_match_hand_computed_values():
    found = score(_outputs(), (100.0, 103.0, 99.0, 101.0))
    # Close 101 against [95, 96, 98, 100, 102, 104, 105] (prior close 100, so percent = points).
    expected = (0.025 * 6 + 0.1 * 5 + 0.25 * 3 + 0.5 * 1 + 0.25 * 1 + 0.1 * 3 + 0.025 * 4) / 7
    assert found["pinball"]["close"] == pytest.approx(expected)
    assert found["hits"]["close"] == {"0.50": True, "0.80": True, "0.95": True}
    assert found["hits"]["high"]["0.50"] is True and found["hits"]["range"]["0.50"] is True
    realized = log(103 / 99) ** 2
    assert found["qlike"] == pytest.approx(realized / 0.0016 - log(realized / 0.0016) - 1)
    assert found["brier"] == pytest.approx({"close_up": 0.25, "break_high": 0.36,
                                            "break_low": 0.09})
    assert found["brier_vix"]["break_high"] == pytest.approx(0.25)


def test_wilson_interval_matches_the_textbook_value():
    low, high = wilson(48, 60)
    # By hand: centre (0.8 + 1.96²/120) / (1 + 1.96²/60) = 0.78195, half-width 0.09977.
    assert low == pytest.approx(0.68218, abs=1e-4) and high == pytest.approx(0.88171, abs=1e-4)


def test_scorecard_stages_and_suppression_limits():
    good = score(_outputs(), (100.0, 103.0, 99.0, 101.0))
    card = scorecard([good] * 30)
    assert card["stage"] == "no conclusion yet" and card["rolling_coverage_80"] is None
    miss = score(_outputs(), (90.0, 91.0, 89.0, 90.0))
    bad = scorecard([miss] * 60)
    assert bad["rolling_coverage_80"]["coverage"] == 0.0

    class Latest:
        status, abstention_reason = "ISSUED", None
    assert "outside 65-92%" in (suppression(bad, Latest()) or "")  # type: ignore[arg-type]
    assert suppression(scorecard([good] * 30), Latest()) is None  # type: ignore[arg-type]


# --- the store ------------------------------------------------------------------------------


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'store.db'}")
    Base.metadata.create_all(engine)
    from runpy import run_path
    statements = run_path("alembic/versions/0045_wingspan_forecasts.py")["append_only_statements"]
    with engine.begin() as connection:
        for statement in statements("sqlite"):
            connection.execute(text(statement))
    return sessionmaker(bind=engine, expire_on_commit=False)


def test_issue_is_idempotent_and_records_are_never_edited(factory):
    days, vix = synthetic()
    issued = issue(_model(), "NIFTY", _inputs(days, vix), _plan(days), None)
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    with factory() as session:
        first, created = save_issued(session, issued, now, now)
        session.commit()
        assert created and first.status == "ISSUED"
        again, created_again = save_issued(session, replace(issued, outputs={"x": 1}),
                                           now + timedelta(hours=1), now)
        assert not created_again and again.outputs == issued.outputs
        session.commit()
    with factory() as session, pytest.raises(DatabaseError):
        session.execute(text("UPDATE wingspan_forecasts SET status = 'ABSTAINED'"))
    with factory() as session, pytest.raises(DatabaseError):
        session.execute(text("DELETE FROM wingspan_forecasts"))


def test_outcomes_attach_once_only_after_the_session_is_confirmed(factory):
    days, vix = synthetic()
    cut, realized = days[:-1], days[-1]
    plan = SessionPlan(cut[-1].day, realized.day, None, None)
    issued = issue(_model(), "NIFTY", _inputs(cut, vix), plan, None)
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    with factory() as session:
        save_issued(session, issued, now, now)
        session.commit()
        assert attach_outcomes(session, _inputs(cut, vix), now) == []
        assert attach_outcomes(session, _inputs(days, vix, "primary_only"), now) == []
        assert outcome_for(_inputs(days, vix, "primary_only"), "NIFTY", realized.day)[0] == \
            "waiting"
        attached = attach_outcomes(session, _inputs(days, vix), now)
        assert len(attached) == 1 and attached[0].endswith("SCORED")
        assert attach_outcomes(session, _inputs(days, vix), now) == []
        session.commit()
        outcome = session.scalar(select(WingspanOutcome))
        assert outcome is not None and set(outcome.scores["hits"]) >= {"open", "close"}


def test_nightly_run_holds_retriable_abstentions_until_the_final_attempt(factory):
    days, vix = synthetic()
    inputs = _inputs(days, vix, "primary_only")
    last = days[-1].day
    sessions = {last: _timing(last), last + timedelta(days=1): _timing(last + timedelta(days=1)),
                last + timedelta(days=3): _timing(last + timedelta(days=3))}
    lookup = _calendar(sessions)
    early = run_daily(factory, [_model()], at_ist(last, 17), fetch=False, timing_lookup=lookup,
                      inputs_builder=lambda raw, through: inputs)
    assert early.retry and not early.issued
    late = run_daily(factory, [_model()], at_ist(last, 22, 30), fetch=False,
                     timing_lookup=lookup, inputs_builder=lambda raw, through: inputs)
    assert not late.retry and len(late.issued) == 2
    with factory() as session:
        rows = session.scalars(select(WingspanForecast)).all()
        assert {row.abstention_reason for row in rows} == {"latest_session_unconfirmed"}


def test_sqlite_migration_upgrade_and_downgrade_run(tmp_path):
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    module = run_path("alembic/versions/0045_wingspan_forecasts.py")
    with engine.begin() as connection:
        connection.execute(text("PRAGMA foreign_keys=ON"))
        module["upgrade"].__globals__["op"] = Operations(MigrationContext.configure(connection))
        module["upgrade"]()
        names = {row[0] for row in connection.execute(text(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')"))}
        assert {"wingspan_forecasts", "wingspan_outcomes",
                "wingspan_forecasts_no_update", "wingspan_outcomes_no_delete"} <= names
        module["downgrade"]()
        names = {row[0] for row in connection.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'table'"))}
        assert "wingspan_forecasts" not in names
