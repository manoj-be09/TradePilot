"""Wingspan v2: v1 plus point-in-time event and expiry terms."""

from datetime import date

from packages.forecasting.wingspan import walk_forward
from packages.forecasting.wingspan_v2 import (
    EVENTS_CSV,
    TERMS,
    Event,
    EventTerms,
    Expiries,
    V2Spec,
    load_events,
    term_row,
    walk_forward_v2,
)
from tests.unit.test_wingspan_model import SPEC, synthetic


def test_without_terms_v2_reproduces_v1_exactly():
    days, vix = synthetic()
    first = walk_forward(days, vix, SPEC, report_from=days[380].day)
    second = walk_forward_v2(days, vix, V2Spec(SPEC, terms=()), None,
                             report_from=days[380].day)
    assert [f.wingspan for f in first] == [f.wingspan for f in second]
    assert [f.abstained for f in first] == [f.abstained for f in second]


def test_events_reach_the_right_session_only_when_known_before_issue():
    events = [
        Event(date(2018, 12, 19), "fomc", True, None),  # statement after the NSE close
        Event(date(2018, 12, 5), "rbi_policy", True, None),  # during Indian hours
        Event(date(2020, 3, 15), "fomc", False, date(2020, 3, 15)),  # unscheduled (Sunday)
        Event(date(2027, 2, 5), "rbi_policy", True, date(2026, 3, 23)),
    ]
    terms = EventTerms(events, None)
    assert terms.values(date(2018, 12, 19), date(2018, 12, 20))["fomc"] == 1.0
    assert terms.values(date(2018, 12, 18), date(2018, 12, 19))["fomc"] == 0.0
    assert terms.values(date(2018, 12, 4), date(2018, 12, 5))["rbi"] == 1.0
    assert terms.values(date(2018, 12, 5), date(2018, 12, 6))["rbi"] == 0.0
    assert terms.values(date(2020, 3, 13), date(2020, 3, 16))["fomc"] == 0.0
    assert terms.values(date(2027, 2, 4), date(2027, 2, 5))["rbi"] == 1.0
    # A schedule published after the forecast was issued cannot be used.
    late = EventTerms([Event(date(2026, 4, 8), "rbi_policy", True, date(2026, 4, 9))], None)
    assert late.values(date(2026, 4, 7), date(2026, 4, 8))["rbi"] == 0.0


def test_expiry_counts_only_once_listed_before_issue():
    expiries = Expiries(frozenset({date(2024, 1, 25)}), frozenset({date(2024, 1, 18)}),
                        {date(2024, 1, 25): date(2023, 10, 1),
                         date(2024, 1, 18): date(2024, 1, 17)})
    terms = EventTerms([], expiries)
    assert terms.values(date(2024, 1, 24), date(2024, 1, 25))["expiry_monthly"] == 1.0
    assert terms.values(date(2024, 1, 16), date(2024, 1, 18))["expiry_weekly"] == 0.0
    assert terms.values(date(2024, 1, 17), date(2024, 1, 18))["expiry_weekly"] == 1.0


def test_matched_spec_puts_overnight_terms_in_the_gap_only():
    values = dict.fromkeys(TERMS, 1.0)
    spec = V2Spec(SPEC, matched=True)
    assert len(term_row(spec, values, 0)) == 2  # fomc, cpi
    assert len(term_row(spec, values, 1)) == 3  # rbi, monthly, weekly
    assert len(term_row(V2Spec(SPEC, pooled_expiry=True), values, 2)) == 4


def test_committed_calendar_is_well_formed_and_sourced():
    events = load_events()
    assert len(events) > 400
    text = EVENTS_CSV.read_text(encoding="utf-8")
    for line in text.splitlines()[1:]:
        assert "https://www.federalreserve.gov/" in line or "https://www.bls.gov/" in line \
            or "https://www.rbi.org.in/" in line
    unscheduled = [event for event in events if not event.scheduled]
    assert unscheduled and all(event.known_at == event.day for event in unscheduled)


def test_event_terms_run_through_the_loop():
    days, vix = synthetic()
    events = [Event(day.day, "fomc", True, None) for day in days[100::7]]
    found = walk_forward_v2(days, vix, V2Spec(SPEC, terms=("fomc", "expiry_weekly")),
                            EventTerms(events, None), report_from=days[380].day)
    assert sum(item.wingspan is not None for item in found) > 100


def test_after_the_committed_history_only_the_latest_listing_before_issue_counts():
    listing = {date(2026, 12, 4): (frozenset({date(2026, 12, 8), date(2026, 12, 29)}),
                                   frozenset({date(2026, 12, 29)})),
               date(2026, 12, 7): (frozenset({date(2026, 12, 29)}),
                                   frozenset({date(2026, 12, 29)}))}
    expiries = Expiries(frozenset(), frozenset(), {}, date(2026, 12, 2), listing)
    # 8 Dec was listed on the 4th but dropped by the 7th (moved): the later listing wins.
    assert expiries.kind(date(2026, 12, 4), date(2026, 12, 8)) == "weekly"
    assert expiries.kind(date(2026, 12, 7), date(2026, 12, 8)) is None
    assert expiries.kind(date(2026, 12, 28), date(2026, 12, 29)) == "monthly"
    assert expiries.kind(date(2026, 12, 3), date(2026, 12, 29)) is None  # nothing known yet


def test_committed_expiry_history_is_confirmed_contract_data():
    from packages.forecasting.wingspan_v2 import load_expiries
    expiries = load_expiries()
    assert len(expiries.monthly) > 200 and len(expiries.weekly) > 300
    assert date(2008, 12, 25) not in expiries.monthly | expiries.weekly  # moved for Christmas
    assert all(day <= expiries.through for day in expiries.monthly | expiries.weekly)
