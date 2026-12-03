"""The private GIFT Nifty 08:45 snapshot picks the right minute and refuses bad payloads."""

import json
from datetime import date, datetime, timezone

import pytest

from packages.forecasting.gift_nifty import pick_snapshot, record
from packages.forecasting.wingspan_data import SourceError


def _payload(stamps: list[str]) -> bytes:
    return json.dumps({"status": "success", "data": {"candles": [
        [stamp, 100.0, 101.0, 99.0, 100.5, 0, 0] for stamp in stamps]}}).encode()


def test_picks_the_0845_candle_or_the_last_one_before_it():
    day = date(2026, 12, 2)
    exact = _payload(["2026-12-02T08:46:00+05:30", "2026-12-02T08:45:00+05:30",
                      "2026-12-02T08:44:00+05:30"])
    assert pick_snapshot(exact, day)[0] == "2026-12-02T08:45:00+05:30"
    gap = _payload(["2026-12-02T08:47:00+05:30", "2026-12-02T08:42:00+05:30"])
    assert pick_snapshot(gap, day)[0] == "2026-12-02T08:42:00+05:30"
    assert pick_snapshot(_payload(["2026-12-02T08:30:00+05:30"]), day) is None
    assert pick_snapshot(_payload(["2026-12-01T08:45:00+05:30"]), day) is None


def test_refuses_failed_payloads_and_early_calls(tmp_path):
    with pytest.raises(SourceError):
        pick_snapshot(json.dumps({"status": "error"}).encode(), date(2026, 12, 2))
    early = datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)  # 08:30 IST
    assert record(date(2026, 12, 2), early, tmp_path / "s.jsonl") == "too_early"
