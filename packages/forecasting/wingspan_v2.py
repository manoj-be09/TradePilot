"""Wingspan v2 challenger: v1 plus scheduled-event and expiry terms in the part HAR models.

The event calendar (`data/wingspan_events.csv`, public dates checked against the issuers'
official pages) lists RBI policy decisions, US FOMC decisions and US CPI releases; NIFTY
expiry days come from NSE's own F&O contract files. Each event is mapped to the NSE session
it can first affect: an RBI decision (announced during Indian hours) to its own session, an
FOMC statement or a CPI release (both after the NSE close in IST) to the next session. A term
is used for a forecast only if the event was known before the forecast was issued (the evening
before the target session); unscheduled actions are announced on the day, so they never enter
a forecast. The loop is v1's, unchanged except for the extra columns appended to each part's
regressors, so with no terms it reproduces v1 exactly (tested).

Simulated statistical estimate for research. Not investment advice. Nothing here feeds paper
or live trading, strategy ranking, sizing or risk limits.
"""

import csv
import json
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from math import exp, isfinite, log, sqrt
from pathlib import Path

from packages.forecasting.volatility import (
    TRADING_DAYS,
    day_parts,
    har_part_row,
    solve_normal,
)
from packages.forecasting.wingspan import (
    BANDS,
    QUANTITIES,
    CalendarDay,
    DayForecast,
    LibraryDay,
    Prediction,
    WingspanSpec,
    _Baselines,
    _PartModel,
    band_score,
    lags_available,
    outcome_values,
    recalibrate,
    scenario_prediction,
    weekday_holidays,
)

DATA = Path(__file__).resolve().parent / "data"
EVENTS_CSV = DATA / "wingspan_events.csv"
EXPIRIES_JSON = DATA / "nifty_expiries.json"
CATEGORIES = ("rbi_policy", "fomc", "us_cpi")
# How each category reaches the Indian session: during it, or before the next open.
SAME_SESSION = frozenset({"rbi_policy"})
TERMS = ("rbi", "fomc", "cpi", "expiry_monthly", "expiry_weekly")


@dataclass(frozen=True)
class Event:
    day: date
    category: str
    scheduled: bool
    known_at: date | None  # None: on the issuer's published schedule before the year began


def load_events(path: Path = EVENTS_CSV) -> list[Event]:
    events: list[Event] = []
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["category"] not in CATEGORIES:
                continue
            events.append(Event(date.fromisoformat(row["date"]), row["category"],
                                row["scheduled"] == "true",
                                date.fromisoformat(row["known_at"]) if row["known_at"] else None))
    return events


@dataclass(frozen=True)
class Expiries:
    """NIFTY expiry days: confirmed history, then listings known before each forecast.

    Up to `through` an expiry counts only if NSE's contract file of that very day carried a
    contract expiring then (holiday-moved dates drop out) and an earlier sampled file listed
    it. After `through`, the expiry must be listed in the latest private listing recorded on
    or before the evening the forecast is issued (`live`, from the nightly job).
    """

    monthly: frozenset[date]
    weekly: frozenset[date]
    first_seen: Mapping[date, date]
    through: date = date.max
    live: Mapping[date, tuple[frozenset[date], frozenset[date]]] = field(default_factory=dict)

    def kind(self, previous: date, target: date) -> str | None:
        if target <= self.through:
            seen = self.first_seen.get(target)
            if seen is None or seen > previous:
                return None
            return "monthly" if target in self.monthly else \
                "weekly" if target in self.weekly else None
        known = [day for day in self.live if day <= previous]
        if not known:
            return None
        listed, futures = self.live[max(known)]
        if target not in listed:
            return None
        return "monthly" if target in futures else "weekly"


def load_expiries(path: Path = EXPIRIES_JSON, live: Path | None = None) -> Expiries:
    """The committed expiry history, plus the private live listings when given."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    through = date.fromisoformat(raw["through"])
    confirmed = {date.fromisoformat(day) for day in raw["confirmed"]}
    first = {date.fromisoformat(k): date.fromisoformat(v) for k, v in raw["first_seen"].items()}
    monthly = frozenset(day for day in confirmed if day.isoformat() in raw["monthly"])
    listings: dict[date, tuple[frozenset[date], frozenset[date]]] = {}
    if live is not None and live.exists():
        for day, row in json.loads(live.read_text(encoding="utf-8")).items():
            listings[date.fromisoformat(day)] = (
                frozenset(date.fromisoformat(item) for item in row["listed"]),
                frozenset(date.fromisoformat(item) for item in row["futures"]))
    return Expiries(monthly, frozenset(confirmed - monthly), first, through, listings)


class EventTerms:
    """Point-in-time event indicators for a target session.

    An RBI decision on any day after the previous session and up to the target counts for the
    target (announced during Indian hours, or on a day without a session). An FOMC statement or
    CPI release from the previous session's day up to the day before the target counts too:
    both come out after the NSE close in IST.
    """

    def __init__(self, events: Sequence[Event], expiries: Expiries | None) -> None:
        self._events = sorted(events, key=lambda event: event.day)
        self._days = [event.day for event in self._events]
        self.expiries = expiries

    def values(self, previous: date, target: date) -> dict[str, float]:
        """Indicators known by the evening of `previous` for the session `target`."""
        found = dict.fromkeys(TERMS, 0.0)
        start = bisect_left(self._days, previous)
        for event in self._events[start:bisect_right(self._days, target)]:
            if event.category in SAME_SESSION:
                if not previous < event.day <= target:
                    continue
            elif not previous <= event.day < target:
                continue
            if not event.scheduled:
                continue  # announced on the day: never known when the forecast was issued
            if event.known_at is not None and event.known_at > previous:
                continue
            found[{"rbi_policy": "rbi", "fomc": "fomc", "us_cpi": "cpi"}[event.category]] = 1.0
        kind = None if self.expiries is None else self.expiries.kind(previous, target)
        if kind is not None:
            found[f"expiry_{kind}"] = 1.0
        return found


@dataclass(frozen=True)
class V2Spec:
    """v1's spec plus which event terms enter which part models."""

    base: WingspanSpec
    terms: tuple[str, ...] = TERMS
    parts: tuple[int, ...] = (0, 1, 2, 3)  # gap, up, down, return
    pooled_expiry: bool = False  # one expiry dummy instead of monthly and weekly
    # Matched: overnight US terms (FOMC, CPI) enter only the gap; RBI and expiry terms only
    # the intraday parts. Otherwise every chosen term enters every part in `parts`.
    matched: bool = False
    # Scaled: each indicator is multiplied by India VIX's daily move (VIX/100/sqrt(252)), so an
    # event's effect is proportional to the volatility level instead of a fixed size.
    scaled: bool = False

    def describe(self) -> dict[str, object]:
        return spec_json(self)


OVERNIGHT = frozenset({"fomc", "cpi"})


def term_row(spec: V2Spec, values: Mapping[str, float], part: int,
             scale: float = 1.0) -> list[float]:
    """The extra regressors of one part (0 gap, 1 up, 2 down, 3 return)."""
    if part not in spec.parts:
        return []
    if spec.scaled:
        values = {name: value * scale for name, value in values.items()}
    names = [name for name in spec.terms
             if not spec.matched or (name in OVERNIGHT) == (part == 0)]
    row = [values[name] for name in names if not name.startswith("expiry")]
    expiry = [name for name in names if name.startswith("expiry")]
    if expiry:
        if spec.pooled_expiry:
            row.append(max(values[name] for name in expiry))
        else:
            row.extend(values[name] for name in expiry)
    return row


EVENT_RIDGE = 1e-6  # keeps a not-yet-seen event column (all zeros) from blocking the fit


class _EventPartModel(_PartModel):
    """v1's part model; the last `extra` coefficients get a negligible ridge.

    An event column with no occurrence in the training rows yet (weekly expiries before 2019)
    is all zeros, which would make the normal equations singular; the ridge sets its
    coefficient to zero instead. Columns with occurrences are practically unaffected.
    """

    def __init__(self, window: int | None, extra: int) -> None:
        super().__init__(window)
        self.extra = extra

    def predict(self, row: Sequence[float], min_rows: int) -> float | None:
        normal = self._normal
        if normal is None or normal.count < max(min_rows, len(row) + 1):
            return None
        xtx = [list(line) for line in normal.xtx]
        for at in range(len(row) - self.extra, len(row)):
            xtx[at][at] += EVENT_RIDGE
        try:
            beta = solve_normal(xtx, normal.xty)
        except ValueError:
            return None
        return sum(b * x for b, x in zip(beta, row, strict=True))


def walk_forward_v2(
    calendar: Sequence[CalendarDay],
    vix: Mapping[date, float],
    spec: V2Spec,
    terms: EventTerms | None,
    *,
    report_from: date,
    report_to: date | None = None,
) -> list[DayForecast]:
    """v1's walk-forward with event columns appended to the chosen parts' regressors.

    Kept line for line with `wingspan.walk_forward`; the only change is `extra` below.
    """
    base = spec.base
    days = list(calendar)
    if any(a.day >= b.day for a, b in zip(days, days[1:], strict=False)):
        raise ValueError("Calendar must be strictly chronological")
    log_floor = base.log_floor if base.har_transform == "log" else None
    history: list[list[float]] = [[], [], [], []]
    measured: list[bool] = []
    blank = dict.fromkeys(TERMS, 0.0)
    models: list[_PartModel] = [
        _EventPartModel(base.har_window, len(term_row(spec, blank, part)))
        if terms is not None and term_row(spec, blank, part) else _PartModel(base.har_window)
        for part in range(4)]
    library: deque[LibraryDay] = deque(maxlen=base.library_size)
    scores: dict[tuple[str, float], deque[float]] = {
        (name, level): deque(maxlen=base.conformal_window)
        for name in QUANTITIES for level in BANDS}
    baselines = _Baselines(base.baseline_window, base.min_library)
    found: list[DayForecast] = []
    for index in range(1, len(days)):
        today, prev = days[index], days[index - 1]
        previous = prev.candle
        vix_prev = vix.get(prev.day)
        rows: list[list[float]] | None = None
        if previous is not None and lags_available(measured) and (
                vix_prev is not None or not base.use_vix):
            built = [har_part_row(
                history[part], vix=vix_prev if base.use_vix else None,
                weekday=today.day.weekday() if base.calendar_terms else None,
                holiday_gap=weekday_holidays(prev.day, today.day) if base.calendar_terms
                else None, log_floor=log_floor) for part in range(4)]
            if all(row is not None for row in built):
                known = terms.values(prev.day, today.day) if terms is not None else None
                daily = (vix_prev or 0.0) / 100 / sqrt(TRADING_DAYS)
                rows = [(row or []) + ([] if known is None
                                       else term_row(spec, known, part, daily))
                        for part, row in enumerate(built)]
        scales: tuple[float, float, float, float] | None = None
        raw: Prediction | None = None
        final: Prediction | None = None
        repaired: float | None = None
        reason: str | None = None
        if today.special is not None:
            reason = "special_session"
        elif previous is None:
            reason = "previous_session_unavailable"
        elif base.use_vix and vix_prev is None:
            reason = "vix_unavailable"
        elif rows is None:
            reason = "lags_incomplete"
        else:
            predicted = [models[part].predict(rows[part], base.min_train_rows)
                         for part in range(4)]
            if any(value is None for value in predicted):
                reason = "model_warmup"
            else:
                values = [float(value) for value in predicted if value is not None]
                if base.har_transform == "log":
                    values = [exp(value) for value in values]
                if not all(value > 0 and isfinite(value) for value in values):
                    reason = "degenerate_scale"
                else:
                    scales = (values[0], values[1], values[2], values[3])
                    if len(library) < base.min_library:
                        reason = "library_warmup"
                    else:
                        raw, repaired = scenario_prediction(previous, scales, library,
                                                            base.coherence)
                        if base.conformal == "rolling":
                            final = recalibrate(raw, scores, base.min_calibration)
                            if final is None:
                                reason = "calibration_warmup"
                        else:
                            final = raw
        baseline_scales: dict[str, tuple[float, float]] = {}
        baseline_predictions: dict[str, Prediction] = {}
        climatology: dict[str, float] = {}
        if today.special is None and previous is not None:
            baseline_scales = baselines.scales(previous, vix_prev)
            baseline_predictions = baselines.predict(previous, baseline_scales)
            climatology = baselines.climatology() or {}
        if today.day >= report_from and (report_to is None or today.day <= report_to):
            found.append(DayForecast(
                day=today.day, previous_day=prev.day, previous=previous, vix=vix_prev,
                after_special=prev.special is not None, abstained=reason,
                wingspan=final if reason is None else None, raw=raw,
                baselines=baseline_predictions, climatology=climatology,
                scales=scales, repaired_share=repaired))
        if today.special is not None:
            continue
        if today.candle is None or previous is None:
            measured.append(False)
            continue
        parts = day_parts(today.candle, previous[3])
        sizes = parts.magnitudes()
        if rows is not None:
            for part in range(4):
                target = sizes[part] if log_floor is None else log(sizes[part] + log_floor)
                models[part].add(rows[part], target)
        if scales is not None:
            library.append(LibraryDay((parts.gap, parts.up, parts.down, parts.ret), scales))
        if raw is not None:
            outcome = outcome_values(today.candle)
            for (name, level), history_scores in scores.items():
                history_scores.append(band_score(raw.quantiles[name], outcome[name],
                                                 BANDS[level]))
        baselines.update(today.candle, previous, baseline_scales)
        for part in range(4):
            history[part].append(sizes[part])
        measured.append(True)
    return found


def make_runner(spec: V2Spec, events: Sequence[Event],
                expiries: Callable[[], Expiries]) -> Callable[
        [Sequence[CalendarDay], Mapping[date, float], date], DayForecast]:
    """A daily runner for the frozen v2 spec (expiry listings re-read on each call)."""

    def run(calendar: Sequence[CalendarDay], vix: Mapping[date, float],
            target: date) -> DayForecast:
        terms = EventTerms(events, expiries())
        return walk_forward_v2(calendar, vix, spec, terms, report_from=target)[0]

    return run


def spec_json(spec: V2Spec) -> dict[str, object]:
    return {"base": asdict(spec.base), "terms": list(spec.terms), "parts": list(spec.parts),
            "pooled_expiry": spec.pooled_expiry, "matched": spec.matched,
            "scaled": spec.scaled}
