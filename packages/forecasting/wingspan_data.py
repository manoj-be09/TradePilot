"""Wingspan daily index data: parse each source, reconcile them and flag special sessions.

Research only; nothing here feeds paper or live trading, strategy ranking or risk limits.
Sources, in order of trust for a value:

* Upstox public daily candles (primary), read through the existing provider's `get_historical`
  with no credential: `PublicCandleTransport` strips any Authorization header and refuses
  every request other than a public candle or market-timings GET.
* NSE's `ind_close_all` archive (official second source for NIFTY 50 and India VIX; NSE
  publishes it from April 2012). BSE's index archive refuses non-browser clients from this
  environment, so SENSEX has no official second source here.
* Yahoo Finance chart data, as a cross-check and to plug an isolated primary gap only.

Nothing is filled, forward-filled or guessed. A day the sources dispute stays out of the
dataset, and so does a day only a cross-check source has outside the primary's coverage.
Special sessions (Muhurat, weekend sessions) are flagged so they are never treated as normal
days.
"""

import csv
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx

from packages.market_data.contracts import HistoricalBar
from packages.paper_trading.official_index_close import MAX_ARCHIVE_BYTES, REQUIRED_COLUMNS

IST = ZoneInfo("Asia/Kolkata")
UPSTOX_HOST = "api.upstox.com"
_PUBLIC_UPSTOX_PATHS = ("/v3/historical-candle/", "/v2/market/timings/")


@dataclass(frozen=True)
class Instrument:
    code: str
    upstox_key: str
    nse_names: tuple[str, ...]  # exact archive names, newest first; NSE renamed NIFTY twice
    yahoo_symbol: str
    exchange: Literal["NSE", "BSE"]


INSTRUMENTS: Mapping[str, Instrument] = {
    "NIFTY": Instrument("NIFTY", "NSE_INDEX|Nifty 50", ("Nifty 50", "CNX Nifty", "S&P CNX Nifty"),
                        "^NSEI", "NSE"),
    "SENSEX": Instrument("SENSEX", "BSE_INDEX|SENSEX", (), "^BSESN", "BSE"),
    "VIX": Instrument("VIX", "NSE_INDEX|India VIX", ("India VIX",), "^INDIAVIX", "NSE"),
}
FORECAST_INDICES = ("NIFTY", "SENSEX")

# Muhurat (Diwali) sessions: about an hour long, so never a normal day. Dates from the
# exchanges' annual circulars; `muhurat_checks` confirms each against the candles.
MUHURAT_SESSIONS: Mapping[int, date] = {
    2008: date(2008, 10, 28), 2009: date(2009, 10, 17), 2010: date(2010, 11, 5),
    2011: date(2011, 10, 26), 2012: date(2012, 11, 13), 2013: date(2013, 11, 3),
    2014: date(2014, 10, 23), 2015: date(2015, 11, 11), 2016: date(2016, 10, 30),
    2017: date(2017, 10, 19), 2018: date(2018, 11, 7), 2019: date(2019, 10, 27),
    2020: date(2020, 11, 14), 2021: date(2021, 11, 4), 2022: date(2022, 10, 24),
    2023: date(2023, 11, 12), 2024: date(2024, 11, 1), 2025: date(2025, 10, 21),
    2026: date(2026, 11, 8),
}


class SourceError(ValueError):
    """A source response cannot be trusted as a whole."""


@dataclass(frozen=True)
class Observation:
    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal

    @property
    def prices(self) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        return self.open, self.high, self.low, self.close


def consistent(observation: Observation) -> bool:
    """Finite, positive and low <= open, close <= high."""
    prices = observation.prices
    return (all(price.is_finite() and price > 0 for price in prices)
            and observation.low <= min(observation.open, observation.close)
            and max(observation.open, observation.close) <= observation.high)


# --- Upstox (primary) ---------------------------------------------------------------------


class PublicCandleTransport(httpx.AsyncBaseTransport):
    """Send only public, read-only Upstox GETs, never with an Authorization header.

    The provider always adds a bearer header; the public candle endpoint needs none and this
    workspace holds no broker credential, so the header is dropped before anything leaves the
    process. Every response body is kept with its receipt time for provenance.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport | None = None) -> None:
        # Without an explicit inner transport the client honours the environment's proxy and
        # CA settings, as the provider's own client would.
        self._client = httpx.AsyncClient(transport=inner, timeout=30.0)
        self.received: list[tuple[str, bytes, datetime]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (request.method != "GET" or request.url.host != UPSTOX_HOST
                or not request.url.path.startswith(_PUBLIC_UPSTOX_PATHS)):
            raise SourceError(f"Refusing {request.method} {request.url.path}: not a public read")
        headers = [(name, value) for name, value in request.headers.raw
                   if name.lower() not in (b"authorization", b"host")]
        response = await self._client.send(httpx.Request("GET", request.url, headers=headers))
        body = response.content
        self.received.append((str(request.url), body, datetime.now(timezone.utc)))
        kind = response.headers.get("content-type", "application/octet-stream")
        return httpx.Response(response.status_code, headers={"content-type": kind},
                              content=body, request=request)

    async def aclose(self) -> None:
        await self._client.aclose()


def bars_by_day(bars: Iterable[HistoricalBar]) -> tuple[dict[date, Observation], set[date]]:
    """Daily bars keyed by IST session date, and the dates that carry more than one bar.

    Two bars for one date cannot both be that session; neither is used (no picking).
    """
    found: dict[date, Observation] = {}
    conflicts: set[date] = set()
    for bar in bars:
        day = bar.timestamp.astimezone(IST).date()
        if day in found:
            conflicts.add(day)
        found[day] = Observation(day, bar.open, bar.high, bar.low, bar.close)
    for day in conflicts:
        del found[day]
    return found, conflicts


def odd_timestamps(bars: Iterable[HistoricalBar]) -> set[date]:
    """Dates whose daily bar is stamped at neither midnight nor 09:15 IST (suspect labels)."""
    usual = {(0, 0, 0), (9, 15, 0)}
    found = set()
    for bar in bars:
        local = bar.timestamp.astimezone(IST)
        if (local.hour, local.minute, local.second) not in usual:
            found.add(local.date())
    return found


def parse_upstox_payload(raw: bytes) -> list[HistoricalBar]:
    """Re-read a stored Upstox candle response, with the provider's own bar contract."""
    payload = json.loads(raw)
    candles = payload.get("data", {}).get("candles") if isinstance(payload, dict) else None
    if payload.get("status") != "success" or not isinstance(candles, list):
        raise SourceError("Stored Upstox response is not a successful candle payload")
    bars = []
    for row in candles:
        if not isinstance(row, list) or len(row) < 6:
            raise SourceError("Stored Upstox response has a malformed candle")
        bars.append(HistoricalBar(timestamp=datetime.fromisoformat(row[0]), open=row[1],
                                  high=row[2], low=row[3], close=row[4], volume=row[5]))
    return bars


# --- NSE archive (official second source) ------------------------------------------------


def parse_nse_archive(raw: bytes, day: date) -> tuple[dict[str, Observation], dict[str, str]]:
    """NIFTY 50 and India VIX rows of one `ind_close_all` file, checked like expiry review.

    Exact names only (no fuzzy match), the row date must be the file's date, each instrument
    may match at most one row, and a row must have consistent, positive OHLC. A bad file
    raises; a bad row only drops that instrument (returned with the reason).
    """
    if not raw or len(raw) > MAX_ARCHIVE_BYTES:
        raise SourceError("NSE archive file has an invalid size")
    try:
        reader = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""))
        if not reader.fieldnames or not REQUIRED_COLUMNS.issubset(reader.fieldnames):
            raise SourceError("NSE archive columns are incomplete")
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as error:
        raise SourceError("NSE archive file is malformed") from error
    found: dict[str, Observation] = {}
    problems: dict[str, str] = {}
    for code, instrument in INSTRUMENTS.items():
        names = set(instrument.nse_names)
        matches = [row for row in rows if (row.get("Index Name") or "").strip() in names]
        if not matches:
            continue
        if len(matches) != 1:
            problems[code] = f"{len(matches)} rows"
            continue
        row = matches[0]
        # NSE wrote DD-MM-YYYY, and DD/MM/YYYY for a stretch of 2014-2015; nothing else passes.
        if (row.get("Index Date") or "").strip() not in (day.strftime("%d-%m-%Y"),
                                                        day.strftime("%d/%m/%Y")):
            problems[code] = f"row date {(row.get('Index Date') or '').strip()!r} differs"
            continue
        try:
            prices = [Decimal((row[column] or "").strip()) for column in (
                "Open Index Value", "High Index Value", "Low Index Value",
                "Closing Index Value")]
        except (InvalidOperation, KeyError):
            problems[code] = "invalid OHLC values"
            continue
        observation = Observation(day, *prices)
        if not consistent(observation):
            problems[code] = "inconsistent OHLC"
            continue
        found[code] = observation
    return found, problems


def nse_archive_name(day: date) -> str:
    return f"ind_close_all_{day:%d%m%Y}.csv"


# --- Yahoo Finance (cross-check / isolated fallback) ---------------------------------------


def parse_yahoo_chart(raw: bytes) -> tuple[list[Observation], int]:
    """Daily rows of a Yahoo chart response and how many were unusable.

    Yahoo stores float32-like values; they are rounded to the index's two decimals. A row with
    a missing field or inconsistent OHLC is counted and dropped, never repaired.
    """
    try:
        result = json.loads(raw)["chart"]["result"][0]
        offset = int(result["meta"]["gmtoffset"])
        stamps = result.get("timestamp") or []
        quote = result["indicators"]["quote"][0]
        columns = [quote[name] for name in ("open", "high", "low", "close")]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise SourceError("Yahoo chart response has an unexpected shape") from error
    if any(len(column) != len(stamps) for column in columns):
        raise SourceError("Yahoo chart columns differ in length")
    found: dict[date, Observation] = {}
    unusable = 0
    for at, stamp in enumerate(stamps):
        values = [column[at] for column in columns]
        if any(not isinstance(value, (int, float)) for value in values):
            unusable += 1
            continue
        day = datetime.fromtimestamp(int(stamp) + offset, timezone.utc).date()
        prices = [Decimal(repr(float(value))).quantize(Decimal("0.01")) for value in values]
        observation = Observation(day, *prices)
        if day in found or not consistent(observation):
            unusable += 1
            continue
        found[day] = observation
    return [found[day] for day in sorted(found)], unusable


# --- Reconciliation ----------------------------------------------------------------------

Status = Literal[
    "verified",          # primary agrees with the official second source
    "cross_checked",     # primary agrees with Yahoo; no official source that day
    "primary_only",      # primary alone
    "minor_difference",  # primary kept; a second source differs beyond rounding, not grossly
    "official_fallback",  # primary missing or self-conflicting; the official archive used
    "disputed",          # sources differ grossly, or the primary conflicts with itself: excluded
    "rejected",          # only the cross-check source has it: excluded, never filled from it
]
ACCEPTED: frozenset[str] = frozenset({
    "verified", "cross_checked", "primary_only", "minor_difference", "official_fallback",
})
PRICE_FIELDS = ("open", "high", "low", "close")


@dataclass(frozen=True)
class Tolerance:
    """Agreement within `rounding` points; a relative difference above `gross` is a dispute."""

    rounding: Decimal = Decimal("0.011")
    gross: Decimal = Decimal("0.001")


DEFAULT_TOLERANCE = Tolerance()


@dataclass(frozen=True)
class SessionRecord:
    day: date
    status: Status
    observation: Observation | None
    sources: tuple[str, ...]
    differences: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    note: str = ""

    @property
    def accepted(self) -> bool:
        return self.status in ACCEPTED and self.observation is not None


def _values(observation: Observation, fields: Sequence[str]) -> list[Decimal]:
    return [getattr(observation, name) for name in fields]


def grade(first: Observation, second: Observation, fields: Sequence[str],
          tolerance: Tolerance) -> tuple[Literal["same", "minor", "gross"], dict[str, str]]:
    """Compare the named fields; describe each that differs beyond rounding."""
    worst = "same"
    described: dict[str, str] = {}
    for name, a, b in zip(fields, _values(first, fields), _values(second, fields), strict=True):
        if abs(a - b) <= tolerance.rounding:
            continue
        described[name] = f"{a} vs {b}"
        if abs(a - b) / a > tolerance.gross:
            worst = "gross"
        elif worst == "same":
            worst = "minor"
    return worst, described  # type: ignore[return-value]


def reconcile(
    primary: Mapping[date, Observation],
    official: Mapping[date, Observation],
    yahoo: Mapping[date, Observation],
    *,
    fields: Sequence[str] = PRICE_FIELDS,
    tolerance: Tolerance = DEFAULT_TOLERANCE,
    primary_conflicts: frozenset[date] = frozenset(),
    suspect: frozenset[date] = frozenset(),
) -> list[SessionRecord]:
    """One record per date any source has, decided by the fixed policy below.

    Primary and official both present: agreement within rounding is `verified`, a difference
    up to `tolerance.gross` keeps the primary as `minor_difference`, a larger one is
    `disputed`. Without the official source Yahoo plays the same role (`cross_checked`). A
    primary date with two different bars is treated as missing: the official archive may
    supply it, otherwise it is disputed. Yahoo alone never supplies a value (`rejected`).
    `suspect` dates (odd primary timestamps) need the official archive to be accepted.
    """
    records: list[SessionRecord] = []
    for day in sorted(set(primary) | set(official) | set(yahoo) | set(primary_conflicts)):
        p, o, y = primary.get(day), official.get(day), yahoo.get(day)
        sources = tuple(name for name, value in (("upstox", p), ("nse", o), ("yahoo", y))
                        if value is not None)
        differences: dict[str, dict[str, str]] = {}
        if p is not None and o is not None:
            outcome, described = grade(p, o, fields, tolerance)
            if described:
                differences["nse"] = described
            if y is not None:
                _, against_yahoo = grade(p, y, fields, tolerance)
                if against_yahoo:
                    differences["yahoo"] = against_yahoo
            status: Status = ("verified" if outcome == "same" else
                              "minor_difference" if outcome == "minor" else "disputed")
            records.append(SessionRecord(day, status, None if status == "disputed" else p,
                                         sources, differences))
        elif p is not None and day in suspect:
            records.append(SessionRecord(
                day, "disputed", None, sources,
                note="primary bar has an odd timestamp and no official source confirms it"))
        elif p is not None and y is not None:
            outcome, described = grade(p, y, fields, tolerance)
            if described:
                differences["yahoo"] = described
            status = ("cross_checked" if outcome == "same" else
                      "minor_difference" if outcome == "minor" else "disputed")
            records.append(SessionRecord(day, status, None if status == "disputed" else p,
                                         sources, differences))
        elif p is not None:
            records.append(SessionRecord(day, "primary_only", p, sources))
        elif o is not None:
            note = ("primary has two different bars; official archive used"
                    if day in primary_conflicts else "primary missing; official archive used")
            if y is not None:
                outcome, described = grade(o, y, fields, tolerance)
                if outcome == "gross":
                    records.append(SessionRecord(
                        day, "disputed", None, sources, {"yahoo": described},
                        note + "; but Yahoo differs grossly"))
                    continue
            records.append(SessionRecord(day, "official_fallback", o, sources, note=note))
        elif day in primary_conflicts:
            records.append(SessionRecord(day, "disputed", None, sources,
                                         note="primary has two different bars for this date"))
        else:
            records.append(SessionRecord(
                day, "rejected", None, sources,
                note="only the cross-check source (Yahoo) has this date"))
    return records


# --- Loading stored raw files -------------------------------------------------------------


@dataclass
class SourceSet:
    """Every source's observations for one instrument, as read from stored raw files."""

    code: str
    primary: dict[date, Observation] = field(default_factory=dict)
    primary_conflicts: set[date] = field(default_factory=set)
    suspect: set[date] = field(default_factory=set)
    official: dict[date, Observation] = field(default_factory=dict)
    yahoo: dict[date, Observation] = field(default_factory=dict)
    yahoo_unusable: int = 0
    invalid_files: list[str] = field(default_factory=list)


def load_sources(root: Path, code: str) -> SourceSet:
    """Read `root/upstox/{code}_*.json`, `root/nse/*.csv` and `root/yahoo/{code}.json`."""
    found = SourceSet(code)
    bars: list[HistoricalBar] = []
    for path in sorted((root / "upstox").glob(f"{code}_*.json")):
        bars.extend(parse_upstox_payload(path.read_bytes()))
    found.primary, conflicts = bars_by_day(bars)
    found.primary_conflicts = conflicts
    found.suspect = odd_timestamps(bars) - conflicts
    if INSTRUMENTS[code].nse_names:
        for path in sorted((root / "nse").glob("ind_close_all_*.csv")):
            stamp = path.stem.rsplit("_", 1)[-1]
            day = date(int(stamp[4:]), int(stamp[2:4]), int(stamp[:2]))
            try:
                parsed, problems = parse_nse_archive(path.read_bytes(), day)
            except SourceError as error:
                found.invalid_files.append(f"{path.name}: {error}")
                continue
            if code in problems:
                found.invalid_files.append(f"{path.name}: {code} {problems[code]}")
            if code in parsed:
                found.official[day] = parsed[code]
    yahoo_path = root / "yahoo" / f"{code}.json"
    if yahoo_path.exists():
        rows, found.yahoo_unusable = parse_yahoo_chart(yahoo_path.read_bytes())
        found.yahoo = {row.day: row for row in rows}
    return found


# --- Special sessions ----------------------------------------------------------------------


def special_reason(day: date) -> str | None:
    """Why a session is not a normal day, from the calendar alone."""
    if MUHURAT_SESSIONS.get(day.year) == day:
        return "muhurat"
    if day.weekday() >= 5:
        return "weekend_session"
    return None


@dataclass(frozen=True)
class MuhuratCheck:
    day: date
    present: bool
    range_ratio: float | None  # session range over the median of the 20 regular days before


def muhurat_checks(observations: Mapping[date, Observation]) -> list[MuhuratCheck]:
    """Confirm each listed Muhurat date against the candles: present and unusually narrow."""
    days = sorted(observations)
    checks: list[MuhuratCheck] = []
    for day in sorted(MUHURAT_SESSIONS.values()):
        if not days or not days[0] <= day <= days[-1]:
            continue
        observation = observations.get(day)
        if observation is None:
            checks.append(MuhuratCheck(day, False, None))
            continue
        before = [observations[d] for d in days if d < day and special_reason(d) is None][-20:]
        ranges = sorted(float((o.high - o.low) / o.close) for o in before)
        median = ranges[len(ranges) // 2] if ranges else 0.0
        own = float((observation.high - observation.low) / observation.close)
        checks.append(MuhuratCheck(day, True, own / median if median > 0 else None))
    return checks


def calendar_gaps(days: Sequence[date], longest: int = 5) -> list[tuple[date, date]]:
    """Consecutive sessions more than `longest` calendar days apart (for the QA list)."""
    return [(a, b) for a, b in zip(days, days[1:], strict=False)
            if (b - a) > timedelta(days=longest)]


def jsonable(record: SessionRecord) -> dict[str, Any]:
    observation = record.observation
    return {
        "day": record.day.isoformat(), "status": record.status, "sources": list(record.sources),
        "ohlc": None if observation is None else [str(price) for price in observation.prices],
        "differences": {key: dict(value) for key, value in record.differences.items()},
        "note": record.note,
    }
