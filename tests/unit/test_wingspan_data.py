"""Wingspan's data layer: exact parsing, a fixed reconciliation policy, no credentials sent."""

import asyncio
import json
from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest

from packages.forecasting.wingspan_data import (
    MUHURAT_SESSIONS,
    Observation,
    PublicCandleTransport,
    SourceError,
    bars_by_day,
    muhurat_checks,
    odd_timestamps,
    parse_nse_archive,
    parse_yahoo_chart,
    reconcile,
    special_reason,
)
from packages.market_data.contracts import HistoricalBar
from packages.market_data.upstox import UpstoxMarketDataProvider

HEADER = ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,"
          "Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,"
          "Div Yield\n")


def archive(*rows: str) -> bytes:
    return (HEADER + "".join(row + "\n" for row in rows)).encode()


def obs(day: date, *prices: str) -> Observation:
    return Observation(day, *(Decimal(price) for price in prices))


def test_archive_reads_renamed_nifty_and_four_decimal_vix_exactly():
    day = date(2026, 11, 27)
    raw = archive("Nifty 50,27-11-2026,25839.25,25909.15,25565.9,25607.2,-277.3,-1.07,1,2,3,4,5",
                  "Nifty Next 50,27-11-2026,1,2,0.5,1.5,0,0,1,2,3,4,5",
                  "India VIX,27-11-2026,16.835,16.8625,15.1675,16.55,-0.29,-1.72,-,-,-,-,-")
    found, problems = parse_nse_archive(raw, day)
    assert problems == {}
    assert found["NIFTY"] == obs(day, "25839.25", "25909.15", "25565.9", "25607.2")
    assert found["VIX"].close == Decimal("16.55") and found["VIX"].high == Decimal("16.8625")
    old, _ = parse_nse_archive(archive("S&P CNX Nifty,31-12-2012,5901.2,5919,5897.15,5905.1,"
                                       "-3.25,-.06,1,2,3,4,5"), date(2012, 12, 31))
    assert old["NIFTY"].close == Decimal("5905.1") and "VIX" not in old
    slashed, _ = parse_nse_archive(archive("CNX Nifty,01/06/2015,8417.25,8467.15,8405.4,"
                                           "8433.4,-0.25,0,1,2,3,4,5"), date(2015, 6, 1))
    assert slashed["NIFTY"].close == Decimal("8433.4")


@pytest.mark.parametrize("raw", [
    archive("Nifty 50,26-11-2026,1,2,0.5,1.5,0,0,1,2,3,4,5"),  # row date differs
    archive("Nifty 50,11-27-2026,1,2,0.5,1.5,0,0,1,2,3,4,5"),  # month and day swapped
    archive("Nifty 50,27-11-2026,1,2,0.5,1.5,0,0,1,2,3,4,5",
            "CNX Nifty,27-11-2026,1,2,0.5,1.5,0,0,1,2,3,4,5"),  # two NIFTY rows
    archive("Nifty 50,27-11-2026,1,2,1.2,1.5,0,0,1,2,3,4,5"),  # low above open
    archive("Nifty 50,27-11-2026,x,2,0.5,1.5,0,0,1,2,3,4,5"),  # not a number
])
def test_archive_drops_any_row_that_is_not_exact(raw):
    found, problems = parse_nse_archive(raw, date(2026, 11, 27))
    assert "NIFTY" not in found and "NIFTY" in problems


def test_a_bad_vix_row_keeps_the_nifty_row_and_a_bad_file_raises():
    day = date(2021, 2, 12)
    found, problems = parse_nse_archive(archive(
        "Nifty 50,12-02-2021,15186.2,15243.5,15081,15163.3,-10.0,-.07,1,2,3,4,5",
        "India VIX,12-02-2021,-,-,-,23.05,0.0,0,-,-,-,-,-"), day)
    assert found["NIFTY"].close == Decimal("15163.3") and "VIX" not in found
    assert problems == {"VIX": "invalid OHLC values"}
    with pytest.raises(SourceError):
        parse_nse_archive(b"Index Name,Index Date\nNifty 50,12-02-2021\n", day)


def test_yahoo_rounds_to_two_decimals_and_drops_unusable_rows():
    payload = {"chart": {"result": [{"meta": {"gmtoffset": 19800},
                                     "timestamp": [1764560700, 1764647100, 1764733500],
                                     "indicators": {"quote": [{
                                         "open": [26237.44921875, None, 100.0],
                                         "high": [26280.75, 1.0, 99.0],
                                         "low": [26172.400390625, 1.0, 98.0],
                                         "close": [26202.94921875, 1.0, 98.5]}]}}]}}
    rows, unusable = parse_yahoo_chart(json.dumps(payload).encode())
    assert unusable == 2  # a missing open and a high below the open
    assert rows == [obs(date(2025, 12, 1), "26237.45", "26280.75", "26172.40", "26202.95")]


def bar(stamp: str, close: float) -> HistoricalBar:
    return HistoricalBar(timestamp=datetime.fromisoformat(stamp), open=close, high=close + 1,
                         low=close - 1, close=close, volume=0)


def test_two_bars_for_one_date_are_both_unusable_and_odd_stamps_are_suspect():
    bars = [bar("2015-06-29T08:59:23+05:30", 18.17), bar("2015-06-29T11:54:10+05:30", 17.3),
            bar("2015-06-30T09:15:00+05:30", 17.0), bar("2015-07-01T00:00:00+05:30", 16.0)]
    found, conflicts = bars_by_day(bars)
    assert conflicts == {date(2015, 6, 29)} and sorted(found) == [date(2015, 6, 30),
                                                                  date(2015, 7, 1)]
    assert odd_timestamps(bars) == {date(2015, 6, 29)}


D1, D2, D3, D4, D5, D6 = (date(2021, 2, day) for day in (22, 23, 24, 25, 26, 19))


def test_reconciliation_policy_is_fixed_and_never_fills_from_yahoo():
    base = ("100.00", "101.00", "99.00", "100.50")
    primary = {D1: obs(D1, *base), D2: obs(D2, *base), D3: obs(D3, *base), D4: obs(D4, *base)}
    official = {D1: obs(D1, *base),                                   # identical
                D2: obs(D2, "100.00", "101.00", "99.00", "100.55"),   # 0.05% apart: minor
                D3: obs(D3, "100.00", "101.00", "97.00", "100.50"),   # 2% apart: disputed
                D5: obs(D5, *base)}                                    # primary missing
    yahoo = {D4: obs(D4, *base), D6: obs(D6, *base)}                   # D6: Yahoo alone
    records = {record.day: record for record in reconcile(primary, official, yahoo)}
    assert records[D1].status == "verified" and records[D1].observation == primary[D1]
    assert records[D2].status == "minor_difference" and records[D2].observation == primary[D2]
    assert records[D2].differences == {"nse": {"close": "100.50 vs 100.55"}}
    assert records[D3].status == "disputed" and records[D3].observation is None
    assert records[D4].status == "cross_checked"
    assert records[D5].status == "official_fallback" and records[D5].observation == official[D5]
    assert records[D6].status == "rejected" and records[D6].observation is None
    assert not records[D6].accepted and records[D1].accepted


def test_conflicting_or_oddly_stamped_primary_bars_need_the_official_archive():
    base = ("10.00", "11.00", "9.00", "10.50")
    records = {record.day: record for record in reconcile(
        {D2: obs(D2, *base)}, {D1: obs(D1, *base)}, {D2: obs(D2, *base)},
        primary_conflicts=frozenset({D1, D3}), suspect=frozenset({D2}))}
    assert records[D1].status == "official_fallback"
    assert records[D2].status == "disputed"  # odd timestamp, only Yahoo agrees
    assert records[D3].status == "disputed"  # two primary bars, nothing official


def test_vix_is_reconciled_on_the_close_only():
    primary = {D1: obs(D1, "22.95", "23.48", "2.30", "22.75")}  # a bad low print
    official = {D1: obs(D1, "22.96", "23.49", "22.20", "22.75")}
    record = reconcile(primary, official, {}, fields=("close",))[0]
    assert record.status == "verified"
    full = reconcile(primary, official, {})[0]
    assert full.status == "disputed"


def test_special_sessions_are_flagged_from_the_calendar():
    assert special_reason(date(2024, 11, 1)) == "muhurat"  # a Friday Muhurat session
    assert special_reason(date(2024, 1, 20)) == "weekend_session"
    assert special_reason(date(2024, 1, 22)) is None
    assert all(day.year == year for year, day in MUHURAT_SESSIONS.items())


def test_muhurat_check_reports_presence_and_relative_range():
    days = [date(2024, 10, day) for day in range(1, 32) if date(2024, 10, day).weekday() < 5]
    observations = {day: obs(day, "100", "102", "98", "101") for day in days}
    observations[date(2024, 11, 1)] = obs(date(2024, 11, 1), "100", "100.4", "99.8", "100.2")
    check = next(item for item in muhurat_checks(observations)
                 if item.day == date(2024, 11, 1))
    assert check.present and check.range_ratio is not None and check.range_ratio < 0.25


def test_public_transport_sends_no_credential_and_refuses_other_calls():
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "success", "data": {"candles": [
            ["2026-11-30T00:00:00+05:30", 1.0, 2.0, 0.5, 1.5, 0, 0]]}})

    transport = PublicCandleTransport(httpx.MockTransport(answer))
    provider = UpstoxMarketDataProvider("placeholder", transport=transport)
    bars = asyncio.run(provider.get_historical(
        "NSE_INDEX|Nifty 50", datetime(2026, 11, 1), datetime(2026, 11, 30), "1d"))
    assert len(bars) == 1 and len(seen) == 1
    assert "authorization" not in seen[0].headers
    assert seen[0].url.path.startswith("/v3/historical-candle/")
    assert transport.received[0][1].startswith(b'{"status"')
    with pytest.raises(Exception, match="not a public read"):
        asyncio.run(provider.get_quote("NSE_INDEX|Nifty 50"))
    assert len(seen) == 1  # the refused call never left the process
