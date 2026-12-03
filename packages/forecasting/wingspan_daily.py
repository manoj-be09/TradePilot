"""Wingspan every day: refresh the data, check the session, issue and score forecasts.

After the close this module keeps a private raw store current (Upstox public daily candles,
Yahoo chart data and NSE's `ind_close_all` archive), reconciles it with the frozen v1 policy,
checks that the latest NSE and BSE session is complete and confirmed by a second source, and
runs a frozen model's walk-forward up to the next session. Every forecast carries what it was
built from: the last session it read, a digest of the reconciled inputs and the model's spec
and calculation digests. Anything missing, stale, unconfirmed or implausible abstains with a
reason; nothing is filled in.

Simulated statistical estimate for research. Not investment advice. Nothing here feeds paper
or live trading, strategy ranking, sizing or risk limits.
"""

import asyncio
import hashlib
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from math import log, sqrt
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from packages.forecasting.scoring import pinball
from packages.forecasting.volatility import TRADING_DAYS, qlike
from packages.forecasting.wingspan import (
    BANDS,
    LEVELS,
    MEDIAN,
    PRICES,
    PROBABILITIES,
    QUANTITIES,
    CalendarDay,
    DayForecast,
    Prediction,
    WingspanSpec,
    walk_forward,
)
from packages.forecasting.wingspan_data import (
    ACCEPTED,
    FORECAST_INDICES,
    INSTRUMENTS,
    IST,
    PublicCandleTransport,
    SessionRecord,
    SourceError,
    load_sources,
    nse_archive_name,
    parse_upstox_payload,
    reconcile,
    special_reason,
)
from packages.forecasting.wingspan_study import calculation_digest

LABEL = "Simulated statistical estimate for research. Not investment advice."
CLOSE_UP_NOTE = "no reliable edge (direction was not forecastable in testing)"
RAW = Path("work/wingspan/daily_raw")
FIRST_DAY = date(2008, 1, 1)
NSE_FIRST = date(2012, 1, 1)
# The fixed Upstox chunks reproduce the frozen study's inputs; later sessions live in one file.
FIXED_CHUNKS: tuple[tuple[date, date], ...] = (
    (date(2008, 1, 1), date(2017, 12, 31)), (date(2018, 1, 1), date(2026, 11, 30)))
LIVE_START = date(2026, 12, 1)
CLOSE_BUFFER = timedelta(minutes=30)
REGULAR_OPEN, REGULAR_CLOSE = time(9, 15), time(15, 30)
MAX_ABS_LOG_MOVE = 0.20  # beyond the exchanges' 20% index circuit: treat as bad data
# Statuses where a second source agreed with the value used (not primary alone).
CONFIRMED = frozenset({"verified", "cross_checked", "minor_difference", "official_fallback"})
# Abstentions that may clear by themselves later the same evening (data not yet posted).
RETRIABLE = frozenset({"latest_session_missing", "latest_session_unconfirmed",
                       "vix_unconfirmed", "session_not_complete", "source_unavailable"})
FIELDS = {"NIFTY": ("open", "high", "low", "close"), "SENSEX": ("open", "high", "low", "close"),
          "VIX": ("close",)}
_USER_AGENT = "research-script/1.0"
_YAHOO = "https://query1.finance.yahoo.com"
_NSE = "https://archives.nseindia.com/"


# --- the frozen models --------------------------------------------------------------------


@dataclass(frozen=True)
class ModelVersion:
    """A frozen forecaster: its spec, the calculation source it must run on, and its runner."""

    key: str
    spec: Mapping[str, Any]
    calculation_digest: str
    calculation: Callable[[], str]
    runner: Callable[[Sequence[CalendarDay], Mapping[date, float], date], DayForecast]
    frozen_manifest_digest: str | None = None

    @property
    def spec_digest(self) -> str:
        return digest_json({"key": self.key, "spec": dict(self.spec)})

    def code_problem(self) -> str | None:
        """None when the calculation source is still the frozen one."""
        return None if self.calculation() == self.calculation_digest else "code_changed"


V1_SPEC = WingspanSpec(library_size=500)  # frozen trial 9 of the v1 study


def _run_v1(calendar: Sequence[CalendarDay], vix: Mapping[date, float],
            target: date) -> DayForecast:
    return walk_forward(calendar, vix, V1_SPEC, report_from=target)[0]


V1 = ModelVersion(
    key="wingspan-v1",
    spec=V1_SPEC.describe(),
    calculation_digest="b6e2c7f13fce705db308f861e70dbe682a0dd070579b51954cf09bd321e72644",
    calculation=calculation_digest,
    runner=_run_v1,
    frozen_manifest_digest="e9b7515481ab5be7c3f5be50300b2845ded422a43d0214021ae17a3cbb74ba52",
)
# The v1 study's pinned artifact digests (WINGSPAN_REPORT.md section 6).
V1_ARTIFACT_DIGESTS: Mapping[str, str] = {
    "design/NIFTY": "faf55f26f06e3db5793446967f8f3af66e968e3d2f72085d0e5a02370b97c0c5",
    "design/SENSEX": "f97fb87492aa09ad2d3ec9bd1031a622b1e2deae95e567899461989406606b1e",
    "design/VIX": "f8ff34668ed08b8b2538dac5e4c6dffbfa2973eca8801b5c877963e1fcbd75b0",
    "design/sessions": "902efda9f404766dcaf0c970dacfec853818845cfc83d210c2506e78c9d050a0",
    "holdout/NIFTY": "9bbf7ea88f8971fa93ef1ab9e36490ac1317ef51e98fd245d3a33affc3bf186b",
    "holdout/SENSEX": "1a0074593abfeddeca06cb490d73703ebcb66a804d6fc9469e5e4f566a633c72",
    "holdout/VIX": "e937d19f16ec1309366af536f2f6902c408ab1ddd20ef6acf1e07c41c2e6a140",
    "holdout/sessions": "6e58574920da34a95413637368514fe78fa542f9f9958a7e80f4943e29b7d3e9",
}


def digest_json(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# --- exchange sessions ----------------------------------------------------------------------


@dataclass(frozen=True)
class Timing:
    """One day's NSE and BSE equity hours (None where the exchange lists no session)."""

    day: date
    nse: tuple[datetime, datetime] | None
    bse: tuple[datetime, datetime] | None

    @property
    def is_session(self) -> bool:
        return self.nse is not None or self.bse is not None

    def special(self) -> str | None:
        """Why this session is not a normal day: calendar flags, then non-standard hours."""
        reason = special_reason(self.day)
        if reason is not None:
            return reason
        for hours in (self.nse, self.bse):
            if hours is not None and (hours[0].astimezone(IST).time() != REGULAR_OPEN
                                      or hours[1].astimezone(IST).time() < REGULAR_CLOSE):
                return "non_standard_hours"
        return None


def parse_timings(day: date, raw: bytes) -> Timing:
    """Upstox `/v2/market/timings/{day}`: NSE and BSE rows, checked like the provider does."""
    payload = json.loads(raw)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if payload.get("status") != "success" or not isinstance(rows, list):
        raise SourceError("Market-timings response is not a successful list")
    found: dict[str, tuple[datetime, datetime]] = {}
    for exchange in ("NSE", "BSE"):
        matches = [row for row in rows if isinstance(row, dict)
                   and row.get("exchange") == exchange]
        if not matches:
            continue
        if len(matches) != 1:
            raise SourceError(f"Duplicate {exchange} market timings")
        start_ms, end_ms = matches[0].get("start_time"), matches[0].get("end_time")
        if type(start_ms) is not int or type(end_ms) is not int:
            raise SourceError(f"Invalid {exchange} market timings")
        start = datetime.fromtimestamp(start_ms / 1000, timezone.utc)
        end = datetime.fromtimestamp(end_ms / 1000, timezone.utc)
        if (end <= start or start.astimezone(IST).date() != day
                or end.astimezone(IST).date() != day):
            raise SourceError(f"Invalid {exchange} market timings")
        # Upstox stamps the regular close at 15:30; keep evening special sessions as they are.
        close = datetime.combine(day, REGULAR_CLOSE, IST)
        found[exchange] = (start, min(end, close) if start < close else end)
    return Timing(day, found.get("NSE"), found.get("BSE"))


@dataclass(frozen=True)
class SessionPlan:
    latest: date | None  # the latest completed session (both exchanges)
    target: date | None  # the next session, the one being forecast
    target_special: str | None
    abstained: str | None


def plan_sessions(now: datetime, timing: Callable[[date], Timing]) -> SessionPlan:
    """The latest completed NSE/BSE session and the next one, from the exchange hours.

    A session counts as complete 30 minutes after its close. The target is the next listed
    session; a forecast must be issued before it opens. NSE and BSE must agree on both days.
    """
    local = now.astimezone(IST)
    latest: Timing | None = None
    for back in range(0, 12):
        candidate = timing(local.date() - timedelta(days=back))
        if not candidate.is_session:
            continue
        if (candidate.nse is None) != (candidate.bse is None):
            return SessionPlan(None, None, None, "exchanges_disagree")
        assert candidate.nse is not None and candidate.bse is not None  # noqa: S101  # nosec B101
        end = max(candidate.nse[1], candidate.bse[1])
        if now < end + CLOSE_BUFFER:
            if back == 0:
                continue  # today's session is not complete yet: look further back
            return SessionPlan(None, None, None, "session_not_complete")
        latest = candidate
        break
    if latest is None:
        return SessionPlan(None, None, None, "no_recent_session")
    for ahead in range(1, 12):
        candidate = timing(latest.day + timedelta(days=ahead))
        if not candidate.is_session:
            continue
        if (candidate.nse is None) != (candidate.bse is None):
            return SessionPlan(latest.day, candidate.day, None, "exchanges_disagree")
        opens = min(hours[0] for hours in (candidate.nse, candidate.bse) if hours is not None)
        if now >= opens:
            # The latest completed session is behind; the next one has already begun.
            return SessionPlan(latest.day, candidate.day, None, "target_session_started")
        return SessionPlan(latest.day, candidate.day, candidate.special(), None)
    return SessionPlan(latest.day, None, None, "no_next_session_listed")


# --- the raw store ---------------------------------------------------------------------------


def _upstox_files(code: str) -> list[tuple[Path, date, date | None]]:
    files: list[tuple[Path, date, date | None]] = [
        (Path(f"{code}_{first}_{last}.json"), first, last) for first, last in FIXED_CHUNKS]
    files.append((Path(f"{code}_{LIVE_START}_live.json"), LIVE_START, None))
    return files


async def _upstox_get(path: str, transport: PublicCandleTransport) -> bytes:
    async with httpx.AsyncClient(transport=transport, base_url="https://api.upstox.com",
                                 timeout=30.0) as client:
        response = await client.get(path, headers={"Accept": "application/json"})
    if response.status_code != 200:
        raise SourceError(f"Upstox answered HTTP {response.status_code} for {path}")
    return response.content


def _candle_path(key: str, first: date, last: date) -> str:
    return f"/v3/historical-candle/{quote(key, safe='')}/days/1/{last}/{first}"


def _http_get(url: str) -> tuple[int, bytes | None, str]:
    if not url.startswith((_YAHOO + "/", _NSE)):
        raise ValueError("Refusing a host outside the declared sources")
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310  # nosec B310
            return int(response.status), bytes(response.read()), response.headers.get(
                "Content-Type", "")
    except urllib.error.HTTPError as error:
        return int(error.code), None, ""


@dataclass
class RefreshReport:
    received_at: datetime
    fetched: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def refresh_raw(raw: Path, today: date, *, nse: bool = True,
                pause: Callable[[], None] | None = None) -> RefreshReport:
    """Bring the private raw store up to `today` (IST). Read-only public GETs only.

    Fixed Upstox chunks are fetched once; the live chunk, Yahoo's series and recent NSE
    archive days are fetched again. An NSE 404 is remembered only for days at least five days
    old (the archive for an evening may not be posted yet). Problems are reported, not hidden.
    """
    report = RefreshReport(datetime.now(timezone.utc))
    (raw / "upstox").mkdir(parents=True, exist_ok=True)
    (raw / "yahoo").mkdir(parents=True, exist_ok=True)
    (raw / "nse").mkdir(parents=True, exist_ok=True)

    async def upstox() -> None:
        for code, instrument in INSTRUMENTS.items():
            for name, first, last in _upstox_files(code):
                target = raw / "upstox" / name
                if last is not None and target.exists():
                    continue
                end = last if last is not None else today
                if end < first:
                    continue
                transport = PublicCandleTransport()
                try:
                    body = await _upstox_get(_candle_path(instrument.upstox_key, first, end),
                                             transport)
                    parse_upstox_payload(body)  # refuse to store anything unreadable
                    target.write_bytes(body)
                    report.fetched.append(str(name))
                except (SourceError, httpx.HTTPError, ValueError) as error:
                    report.problems.append(f"upstox {code}: {type(error).__name__}: {error}")
                finally:
                    await transport.aclose()

    asyncio.run(upstox())
    start = int(datetime.combine(FIRST_DAY, time(0), IST).timestamp())
    end = int(datetime.combine(today + timedelta(days=1), time(0), IST).timestamp())
    for code, instrument in INSTRUMENTS.items():
        url = (f"{_YAHOO}/v8/finance/chart/{quote(instrument.yahoo_symbol, safe='')}"
               f"?period1={start}&period2={end}&interval=1d&events=history")
        try:
            status, body, _ = _http_get(url)
        except OSError as error:
            report.problems.append(f"yahoo {code}: {type(error).__name__}")
            continue
        if status == 200 and body:
            (raw / "yahoo" / f"{code}.json").write_bytes(body)
            report.fetched.append(f"yahoo {code}")
        else:
            report.problems.append(f"yahoo {code}: HTTP {status}")
    if nse:
        _refresh_nse(raw, today, report, pause)
    return report


def _refresh_nse(raw: Path, today: date, report: RefreshReport,
                 pause: Callable[[], None] | None) -> None:
    absent_path = raw / "nse_absent.json"
    absent = set(json.loads(absent_path.read_text(encoding="utf-8"))) \
        if absent_path.exists() else set()
    day = NSE_FIRST
    refusals = 0
    while day <= today:
        if day.weekday() < 5 and day.isoformat() not in absent:
            path = raw / "nse" / nse_archive_name(day)
            if not path.exists():
                try:
                    status, body, kind = _http_get(f"{_NSE}content/indices/{path.name}")
                except OSError:
                    status, body, kind = 0, None, ""
                if status == 200 and body and kind.split(";")[0].strip() == "text/csv":
                    path.write_bytes(body)
                    report.fetched.append(path.name)
                elif status == 404 and (today - day).days >= 5:
                    absent.add(day.isoformat())
                elif status != 404:
                    refusals += 1
                    report.problems.append(f"nse {day}: HTTP {status}")
                    if refusals >= 3:
                        report.problems.append("nse: stopped after repeated refusals")
                        break
                if pause is not None:
                    pause()
        day += timedelta(days=1)
    absent_path.write_text(json.dumps(sorted(absent)), encoding="utf-8")


def cached_timing(raw: Path, today: date) -> Callable[[date], Timing]:
    """Market timings, cached on disk for past days (future days are always asked afresh)."""
    folder = raw / "timings"
    folder.mkdir(parents=True, exist_ok=True)

    def lookup(day: date) -> Timing:
        path = folder / f"{day}.json"
        if day < today and path.exists():
            return parse_timings(day, path.read_bytes())

        async def fetch() -> bytes:
            transport = PublicCandleTransport()
            try:
                return await _upstox_get(f"/v2/market/timings/{day}", transport)
            finally:
                await transport.aclose()

        body = asyncio.run(fetch())
        timing = parse_timings(day, body)
        if day < today:
            path.write_bytes(body)
        return timing

    return lookup


# --- reconciled inputs ---------------------------------------------------------------------


@dataclass(frozen=True)
class DailyInputs:
    records: Mapping[str, Sequence[SessionRecord]]  # per instrument, every reconciled date
    calendars: Mapping[str, tuple[CalendarDay, ...]]  # NIFTY and SENSEX
    vix: Mapping[date, float]
    digest: str  # of the reconciled values actually used


def build_inputs(raw: Path, through: date,
                 special: Callable[[date], str | None] = special_reason) -> DailyInputs:
    """Reconcile the raw store with the v1 policy, keeping only sessions up to `through`."""
    records: dict[str, list[SessionRecord]] = {}
    for code in INSTRUMENTS:
        sources = load_sources(raw, code)
        records[code] = [record for record in reconcile(
            sources.primary, sources.official, sources.yahoo, fields=FIELDS[code],
            primary_conflicts=frozenset(sources.primary_conflicts),
            suspect=frozenset(sources.suspect)) if FIRST_DAY <= record.day <= through]
    calendars: dict[str, tuple[CalendarDay, ...]] = {}
    for code in FORECAST_INDICES:
        days: list[CalendarDay] = []
        for record in records[code]:
            if record.status == "rejected":
                continue  # only the cross-check source had it: not evidence of a session
            observation = record.observation if record.accepted else None
            candle = None if observation is None else (
                float(observation.open), float(observation.high), float(observation.low),
                float(observation.close))
            days.append(CalendarDay(record.day, candle, special(record.day)))
        calendars[code] = tuple(days)
    vix = {record.day: float(record.observation.close) for record in records["VIX"]
           if record.accepted and record.observation is not None}
    digest = digest_json({
        "calendars": {code: [[day.day, day.candle, day.special] for day in days]
                      for code, days in calendars.items()},
        "vix": sorted(vix.items())})
    return DailyInputs(records, calendars, vix, digest)


def frozen_period_digests(raw: Path) -> dict[str, str]:
    """Rebuild the v1 study's design and holdout artifacts from this raw store, for comparison."""
    from packages.forecasting.wingspan_study import (  # noqa: PLC0415 - only on demand
        DESIGN_END,
        HOLDOUT_END,
        HOLDOUT_START,
        index_artifact,
        sessions_artifact,
        sha256,
        vix_artifact,
    )
    built = build_inputs(raw, HOLDOUT_END)
    found: dict[str, str] = {}
    for period, first, last in (("design", FIRST_DAY, DESIGN_END),
                                ("holdout", HOLDOUT_START, HOLDOUT_END)):
        rows = {code: [record for record in built.records[code] if first <= record.day <= last]
                for code in INSTRUMENTS}
        found[f"{period}/NIFTY"] = sha256(index_artifact(
            "NIFTY", INSTRUMENTS["NIFTY"].upstox_key, rows["NIFTY"]))
        found[f"{period}/SENSEX"] = sha256(index_artifact(
            "SENSEX", INSTRUMENTS["SENSEX"].upstox_key, rows["SENSEX"]))
        found[f"{period}/VIX"] = sha256(vix_artifact(rows["VIX"]))
        found[f"{period}/sessions"] = sha256(sessions_artifact(rows))
    return found


def quality_problem(inputs: DailyInputs, latest: date) -> str | None:
    """Why the data for the latest completed session is not fit to forecast from, if it is not."""
    for code in (*FORECAST_INDICES, "VIX"):
        record = next((item for item in inputs.records[code] if item.day == latest), None)
        if record is None:
            return "latest_session_missing"
        if not record.accepted:
            return "latest_session_disputed"
        if record.status not in CONFIRMED:
            return "vix_unconfirmed" if code == "VIX" else "latest_session_unconfirmed"
    for code in FORECAST_INDICES:
        days = [day for day in inputs.calendars[code] if day.candle is not None]
        if not days or days[-1].day != latest or len(days) < 2:
            return "latest_session_missing"
        today, before = days[-1].candle, days[-2].candle
        assert today is not None and before is not None  # noqa: S101  # nosec B101
        if (abs(log(today[0] / before[3])) > MAX_ABS_LOG_MOVE
                or abs(log(today[3] / before[3])) > MAX_ABS_LOG_MOVE):
            return "implausible_move"
    return None


# --- issuing ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Issued:
    """One model's forecast (or abstention) for one index and target session."""

    index_code: str
    model: str
    target: date
    latest: date | None
    abstained: str | None
    outputs: Mapping[str, Any]
    dataset_digest: str | None
    spec_digest: str
    code_digest: str


def _prediction_json(prediction: Prediction) -> dict[str, Any]:
    return {"quantiles": {name: [round(v, 4) for v in prediction.quantiles[name]]
                          for name in QUANTITIES},
            "probabilities": {name: round(v, 6) for name, v in prediction.probabilities.items()},
            "range_variance": prediction.range_variance,
            "expected_range": round(prediction.expected_range, 4)}


def forecast_outputs(forecast: DayForecast) -> dict[str, Any]:
    """The stored payload: bands, probabilities, VIX-implied move and the VIX baseline."""
    assert forecast.wingspan is not None and forecast.previous is not None  # noqa: S101  # nosec B101
    previous = forecast.previous
    close = previous[3]
    payload: dict[str, Any] = {
        "label": LABEL,
        "levels": list(LEVELS),
        "previous_session": forecast.previous_day.isoformat(),
        "previous": {"open": previous[0], "high": previous[1], "low": previous[2],
                     "close": close},
        **_prediction_json(forecast.wingspan),
        "close_up_note": CLOSE_UP_NOTE,
        "climatology": dict(forecast.climatology),
    }
    payload["median"] = {name: payload["quantiles"][name][MEDIAN] for name in QUANTITIES}
    payload["expected_range_pct"] = round(100 * forecast.wingspan.expected_range / close, 4)
    if forecast.vix is not None:
        move = forecast.vix / 100 / sqrt(TRADING_DAYS)
        payload["vix"] = forecast.vix
        payload["vix_implied_move_pct"] = round(100 * move, 4)
        payload["vix_implied_move_points"] = round(close * move, 2)
    baseline = forecast.baselines.get("vix")
    if baseline is not None:
        payload["baseline_vix"] = _prediction_json(baseline)
    return payload


def issue(model: ModelVersion, code: str, inputs: DailyInputs | None, plan: SessionPlan,
          problem: str | None) -> Issued:
    """Run one frozen model for the planned target, or record why it abstains."""
    reason = plan.abstained or problem or model.code_problem()
    target = plan.target or date.min
    outputs: dict[str, Any] = {"label": LABEL}
    if reason is None and inputs is not None and plan.target is not None:
        calendar = [day for day in inputs.calendars[code] if day.day <= (plan.latest or target)]
        calendar.append(CalendarDay(plan.target, None, plan.target_special))
        forecast = model.runner(calendar, inputs.vix, plan.target)
        reason = forecast.abstained
        if reason is None and forecast.wingspan is not None:
            outputs = forecast_outputs(forecast)
        elif reason is None:
            reason = "no_forecast"
    return Issued(code, model.key, target, plan.latest, reason, outputs,
                  None if inputs is None else inputs.digest, model.spec_digest,
                  model.calculation())


# --- scoring -----------------------------------------------------------------------------------


def _losses(prediction: Mapping[str, Any], close: float,
            actual: Mapping[str, float]) -> dict[str, float]:
    found: dict[str, float] = {}
    for name in QUANTITIES:
        values = prediction["quantiles"][name]
        y = 100 * actual[name] / close
        found[name] = sum(pinball(y, 100 * q / close, level)
                          for q, level in zip(values, LEVELS, strict=True)) / len(LEVELS)
    found["prices"] = sum(found[name] for name in PRICES) / len(PRICES)
    return found


def score(outputs: Mapping[str, Any], candle: tuple[float, float, float, float]) -> dict[str, Any]:
    """Band hits, pinball (percent of prior close), range QLIKE and Brier, for the model and
    the VIX baseline issued with it. Same definitions as the v1 study's evaluation."""
    previous = outputs["previous"]
    close = float(previous["close"])
    open_, high, low, last = candle
    actual = {"open": open_, "high": high, "low": low, "close": last, "range": high - low}
    events = {"close_up": last > close, "break_high": high > float(previous["high"]),
              "break_low": low < float(previous["low"])}
    realized = log(high / low) ** 2
    hits = {name: {f"{level:.2f}": outputs["quantiles"][name][at[0]] <= actual[name]
                   <= outputs["quantiles"][name][at[1]] for level, at in BANDS.items()}
            for name in QUANTITIES}
    scores: dict[str, Any] = {
        "hits": hits, "events": events, "pinball": _losses(outputs, close, actual),
        "qlike": qlike(realized, outputs["range_variance"]) if realized > 0 else None,
        "brier": {name: (outputs["probabilities"][name] - float(events[name])) ** 2
                  for name in PROBABILITIES},
    }
    climate = outputs.get("climatology") or {}
    if len(climate) == len(PROBABILITIES):
        scores["brier_climatology"] = {name: (climate[name] - float(events[name])) ** 2
                                       for name in PROBABILITIES}
    baseline = outputs.get("baseline_vix")
    if baseline is not None:
        scores["pinball_vix"] = _losses(baseline, close, actual)
        scores["qlike_vix"] = qlike(realized, baseline["range_variance"]) \
            if realized > 0 else None
        scores["brier_vix"] = {name: (baseline["probabilities"][name] - float(events[name])) ** 2
                               for name in PROBABILITIES}
    return scores


Candle4 = tuple[float, float, float, float]


def outcome_for(inputs: DailyInputs, code: str, day: date) -> tuple[str, Candle4 | None]:
    """The realized session for scoring: ready (with candle), disputed or waiting."""
    record = next((item for item in inputs.records[code] if item.day == day), None)
    if record is None:
        return "waiting", None
    if record.status in ("disputed", "rejected") or (
            not record.accepted and record.status not in ACCEPTED):
        return "disputed", None
    if record.status not in CONFIRMED or record.observation is None:
        return "waiting", None
    o = record.observation
    return "ready", (float(o.open), float(o.high), float(o.low), float(o.close))
