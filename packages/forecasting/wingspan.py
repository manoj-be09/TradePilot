"""Wingspan: next-session open/high/low/close bands for NIFTY 50 and SENSEX, as research.

After each close the model forecasts the size of four parts of the next session: the
overnight gap ln(O/prev C), the intraday up-move ln(H/O), down-move ln(O/L) and return
ln(C/O). Each part has its own HAR regression (1/5/22-session mean sizes, India VIX, weekday
and holiday-gap terms) refit every day on earlier sessions only. The last ~1,000 historical
sessions, each standardized by the forecasts that were made for it at the time, are rescaled
by tomorrow's forecasts into OHLC scenarios that are coherent by construction (low <= open,
close <= high). Scenario quantiles give medians and 50/80/95% bands of open, high, low, close
and range, recalibrated with conformal scores from earlier forecasts; the same scenarios give
P(close up), P(break the prior high / low) and the expected range.

The loop issues the forecast for a session before it reads that session, so changing later
data cannot change an earlier forecast. Missing, disputed or stale inputs abstain with a
reason instead of being filled. Five baselines run in the same loop: a flat random walk with
historical-simulation bands, ATR, classic pivots, VIX/sqrt(252) and EWMA(0.94); each turns its
own volatility scale into bands with the empirical quantiles of its own trailing standardized
outcomes, so they are calibrated on average and differ only in how they track volatility.

Simulated research only: nothing here feeds paper or live trading, strategy ranking or risk
limits, and nothing here is investment advice.
"""

from bisect import bisect_left, bisect_right, insort
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from math import ceil, exp, isfinite, log, sqrt
from typing import Literal

from packages.forecasting.scoring import quantile
from packages.forecasting.volatility import (
    HAR_LAGS,
    TRADING_DAYS,
    NormalEquations,
    day_parts,
    ewma_variance,
    har_part_row,
)

Candle = tuple[float, float, float, float]  # open, high, low, close
QUANTITIES = ("open", "high", "low", "close", "range")
PRICES = ("open", "high", "low", "close")
LEVELS = (0.025, 0.1, 0.25, 0.5, 0.75, 0.9, 0.975)
MEDIAN = 3
BANDS: Mapping[float, tuple[int, int]] = {0.5: (2, 4), 0.8: (1, 5), 0.95: (0, 6)}
PROBABILITIES = ("close_up", "break_high", "break_low")
BASELINES = ("random_walk", "atr", "pivots", "vix", "ewma")
ATR_SESSIONS = 14
EWMA_DECAY = 0.94
# A HAR lag window may skip at most this many unavailable regular sessions; the most recent
# regular session must always be available (no stale "yesterday").
MAX_MISSING_IN_WINDOW = 5


@dataclass(frozen=True)
class CalendarDay:
    """One exchange session; `candle` is None when its data is missing or disputed."""

    day: date
    candle: Candle | None
    special: str | None = None  # why it is not a normal day (Muhurat, weekend session)


@dataclass(frozen=True)
class WingspanSpec:
    """Every modelling choice; the frozen study pins one of these."""

    har_transform: Literal["abs", "log"] = "abs"
    har_window: int | None = None  # None = expanding window
    use_vix: bool = True
    calendar_terms: bool = True
    min_train_rows: int = 250
    library_size: int = 1000
    min_library: int = 500
    coherence: Literal["repair", "shared"] = "repair"
    conformal: Literal["none", "rolling"] = "rolling"
    conformal_window: int = 250
    min_calibration: int = 100
    log_floor: float = 1e-5
    baseline_window: int = 1000

    def describe(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class Prediction:
    quantiles: Mapping[str, tuple[float, ...]]  # quantity -> values at LEVELS
    point: Mapping[str, float]  # quantity -> point forecast
    probabilities: Mapping[str, float]
    range_variance: float  # forecast of E[ln(H/L)^2], scored with QLIKE
    expected_range: float  # points


@dataclass(frozen=True)
class DayForecast:
    day: date
    previous_day: date
    previous: Candle | None
    vix: float | None
    after_special: bool
    abstained: str | None
    wingspan: Prediction | None
    raw: Prediction | None  # Wingspan before conformal recalibration
    baselines: Mapping[str, Prediction] = field(default_factory=dict)
    climatology: Mapping[str, float] = field(default_factory=dict)
    scales: tuple[float, float, float, float] | None = None
    repaired_share: float | None = None


# --- small helpers ----------------------------------------------------------------------


class TrailingWindow:
    """The last `size` values, kept sorted for quantiles and tail shares."""

    def __init__(self, size: int) -> None:
        self.size = size
        self._order: deque[float] = deque()
        self.sorted: list[float] = []
        self.total = 0.0

    def add(self, value: float) -> None:
        self._order.append(value)
        insort(self.sorted, value)
        self.total += value
        if len(self._order) > self.size:
            old = self._order.popleft()
            del self.sorted[bisect_left(self.sorted, old)]
            self.total -= old

    def __len__(self) -> int:
        return len(self._order)

    def quantile(self, level: float) -> float:
        return quantile(self.sorted, level)

    def mean(self) -> float:
        return self.total / len(self._order)

    def share_above(self, threshold: float) -> float:
        return (len(self.sorted) - bisect_right(self.sorted, threshold)) / len(self.sorted)

    def share_below(self, threshold: float) -> float:
        return bisect_left(self.sorted, threshold) / len(self.sorted)


def weekday_holidays(previous: date, following: date) -> int:
    """Weekdays strictly between two consecutive sessions, i.e. weekday holidays skipped."""
    return sum(1 for offset in range(1, (following - previous).days)
               if (previous + timedelta(days=offset)).weekday() < 5)


def conformal_quantile(scores: Sequence[float], level: float) -> float:
    """Split-conformal quantile with the finite-sample (n + 1) correction."""
    ordered = sorted(scores)
    rank = ceil((len(ordered) + 1) * level)
    return ordered[-1] if rank > len(ordered) else ordered[rank - 1]


def band_score(values: Sequence[float], outcome: float, band: tuple[int, int]) -> float:
    """How far outside a band the outcome fell, in units of that side's half-width (<= 0 in)."""
    low, high, middle = values[band[0]], values[band[1]], values[MEDIAN]
    tiny = 1e-12 * (abs(middle) + 1.0)
    return max((low - outcome) / max(middle - low, tiny),
               (outcome - high) / max(high - middle, tiny))


def coherent_quantiles(quantiles: dict[str, list[float]]) -> dict[str, tuple[float, ...]]:
    """Sort each quantity's quantiles, keep range >= 0, and keep H >= O, C >= L level by level.

    Every scenario has low <= open, close <= high, so the true quantiles obey the same order
    at each level; recalibrated marginal bands are clamped back into it.
    """
    fixed = {name: sorted(values) for name, values in quantiles.items()}
    fixed["range"] = [max(value, 0.0) for value in fixed["range"]]
    for at in range(len(LEVELS)):
        upper = max(fixed["open"][at], fixed["close"][at])
        lower = min(fixed["open"][at], fixed["close"][at])
        fixed["high"][at] = max(fixed["high"][at], upper)
        fixed["low"][at] = min(fixed["low"][at], lower)
    return {name: tuple(values) for name, values in fixed.items()}


# --- the Wingspan scenario model -------------------------------------------------------


class _PartModel:
    """HAR fit for one part: running normal equations over an expanding or rolling window."""

    def __init__(self, window: int | None) -> None:
        self._window = window
        self._rows: deque[tuple[list[float], float]] = deque()
        self._normal: NormalEquations | None = None

    def add(self, row: list[float], target: float) -> None:
        if self._normal is None:
            self._normal = NormalEquations(len(row))
        self._normal.add(row, target)
        if self._window is not None:
            self._rows.append((row, target))
            if len(self._rows) > self._window:
                old_row, old_target = self._rows.popleft()
                self._normal.remove(old_row, old_target)

    def predict(self, row: Sequence[float], min_rows: int) -> float | None:
        normal = self._normal
        if normal is None or normal.count < max(min_rows, len(row) + 1):
            return None
        try:
            beta = normal.solve()
        except ValueError:
            return None
        return sum(b * x for b, x in zip(beta, row, strict=True))


@dataclass(frozen=True)
class LibraryDay:
    parts: tuple[float, float, float, float]  # signed gap, up, down, signed return
    scales: tuple[float, float, float, float]  # the forecasts issued for that session


def scenario_parts(entry: LibraryDay, scales: Sequence[float],
                   coherence: Literal["repair", "shared"]) -> tuple[float, float, float, float,
                                                                    bool]:
    """One library day rescaled to tomorrow: (gap, up, down, return, lifted).

    Each part is scaled by tomorrow's forecast over the forecast issued for that day; with
    `shared` the three intraday parts share one ratio (their geometric mean). Gap and return
    keep their sign. The up and down moves are then lifted where needed so that the high is
    at least max(open, close) and the low at most min(open, close): every scenario is a
    coherent candle whatever the ratios are.
    """
    ratio = [scale / past for scale, past in zip(scales, entry.scales, strict=True)]
    if coherence == "shared":
        shared = (ratio[1] * ratio[2] * ratio[3]) ** (1 / 3)
        ratio[1] = ratio[2] = ratio[3] = shared
    gap = entry.parts[0] * ratio[0]
    ret = entry.parts[3] * ratio[3]
    up_raw = entry.parts[1] * ratio[1]
    down_raw = entry.parts[2] * ratio[2]
    up = max(up_raw, ret, 0.0)
    down = max(down_raw, -ret, 0.0)
    return gap, up, down, ret, up != up_raw or down != down_raw


def scenario_candles(previous: Candle, scales: Sequence[float], library: Sequence[LibraryDay],
                     coherence: Literal["repair", "shared"]) -> list[Candle]:
    """Every scenario as an explicit (open, high, low, close) candle."""
    close = previous[3]
    candles: list[Candle] = []
    for entry in library:
        gap, up, down, ret, _ = scenario_parts(entry, scales, coherence)
        open_ = close * exp(gap)
        candles.append((open_, open_ * exp(up), open_ * exp(-down), open_ * exp(ret)))
    return candles


def scenario_prediction(previous: Candle, scales: Sequence[float],
                        library: Sequence[LibraryDay],
                        coherence: Literal["repair", "shared"]) -> tuple[Prediction, float]:
    """Quantiles, probabilities and expected range over every rescaled library day.

    Works in log terms relative to the prior close (quantiles commute with exp). Returns the
    prediction and the share of scenarios whose up or down move the coherence lift changed.
    """
    _, prev_high, prev_low, prev_close = previous
    log_close = log(prev_close)
    high_threshold = log(prev_high / prev_close)
    low_threshold = log(prev_low / prev_close)
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    ranges: list[float] = []
    log_range_sq = 0.0
    up_closes = breaks_high = breaks_low = repaired = 0
    for entry in library:
        gap, up, down, ret, lifted = scenario_parts(entry, scales, coherence)
        repaired += lifted
        opens.append(gap)
        highs.append(gap + up)
        lows.append(gap - down)
        closes.append(gap + ret)
        ranges.append(prev_close * exp(gap) * (exp(up) - exp(-down)))
        log_range_sq += (up + down) ** 2
        up_closes += (gap + ret > 0)
        breaks_high += (gap + up > high_threshold)
        breaks_low += (gap - down < low_threshold)
    count = len(library)
    quantiles: dict[str, list[float]] = {}
    for name, values in (("open", opens), ("high", highs), ("low", lows), ("close", closes)):
        values.sort()
        quantiles[name] = [exp(log_close + quantile(values, level)) for level in LEVELS]
    ranges.sort()
    quantiles["range"] = [quantile(ranges, level) for level in LEVELS]
    final = coherent_quantiles(quantiles)
    prediction = Prediction(
        quantiles=final,
        point={name: final[name][MEDIAN] for name in QUANTITIES},
        probabilities={"close_up": up_closes / count, "break_high": breaks_high / count,
                       "break_low": breaks_low / count},
        range_variance=log_range_sq / count,
        expected_range=sum(ranges) / count,
    )
    return prediction, repaired / count


def recalibrate(raw: Prediction, scores: Mapping[tuple[str, float], Sequence[float]],
                min_calibration: int) -> Prediction | None:
    """Widen or narrow each band by the conformal quantile of earlier band scores.

    None until every quantity and band has `min_calibration` earlier scores. A band can
    shrink at most to the median (score quantile floored at -1).
    """
    adjusted: dict[str, list[float]] = {}
    for name in QUANTITIES:
        values = list(raw.quantiles[name])
        middle = values[MEDIAN]
        for level, (low_at, high_at) in BANDS.items():
            history = scores[(name, level)]
            if len(history) < min_calibration:
                return None
            shift = max(conformal_quantile(history, level), -1.0)
            low, high = raw.quantiles[name][low_at], raw.quantiles[name][high_at]
            values[low_at] = low - shift * (middle - low)
            values[high_at] = high + shift * (high - middle)
        adjusted[name] = values
    final = coherent_quantiles(adjusted)
    return Prediction(quantiles=final, point={name: final[name][MEDIAN] for name in QUANTITIES},
                      probabilities=raw.probabilities, range_variance=raw.range_variance,
                      expected_range=raw.expected_range)


def outcome_values(candle: Candle) -> dict[str, float]:
    open_, high, low, close = candle
    return {"open": open_, "high": high, "low": low, "close": close, "range": high - low}


# --- baselines ---------------------------------------------------------------------------


class _ScaleBaseline:
    """Bands = centre + prior close * scale * trailing quantiles of standardized outcomes."""

    def __init__(self, name: str, window: int, min_history: int) -> None:
        self.name = name
        self.min_history = min_history
        self.windows = {name: TrailingWindow(window) for name in QUANTITIES}
        self.log_range = TrailingWindow(window)  # (ln(H/L) / scale)^2

    def predict(self, previous: Candle, scale: float, centre: float,
                point: Mapping[str, float] | None = None) -> Prediction | None:
        if len(self.log_range) < self.min_history or not (scale > 0 and isfinite(scale)):
            return None
        _, prev_high, prev_low, prev_close = previous
        unit = prev_close * scale
        quantiles: dict[str, list[float]] = {}
        for name in PRICES:
            quantiles[name] = [centre + unit * self.windows[name].quantile(level)
                               for level in LEVELS]
        quantiles["range"] = [unit * self.windows["range"].quantile(level) for level in LEVELS]
        final = coherent_quantiles(quantiles)
        points = {name: final[name][MEDIAN] for name in QUANTITIES}
        if point is not None:
            points.update(point)
        return Prediction(
            quantiles=final, point=points,
            probabilities={
                "close_up": self.windows["close"].share_above((prev_close - centre) / unit),
                "break_high": self.windows["high"].share_above((prev_high - centre) / unit),
                "break_low": self.windows["low"].share_below((prev_low - centre) / unit),
            },
            range_variance=scale * scale * self.log_range.mean(),
            expected_range=unit * self.windows["range"].mean(),
        )

    def update(self, candle: Candle, previous: Candle, scale: float, centre: float) -> None:
        if not (scale > 0 and isfinite(scale)):
            return
        unit = previous[3] * scale
        for name, value in outcome_values(candle).items():
            self.windows[name].add(value / unit if name == "range" else (value - centre) / unit)
        self.log_range.add((log(candle[1] / candle[2]) / scale) ** 2)


class _Baselines:
    def __init__(self, window: int, min_history: int) -> None:
        self.models = {name: _ScaleBaseline(name, window, min_history) for name in BASELINES}
        self.climate = {name: TrailingWindow(window) for name in PROBABILITIES}
        self.min_history = min_history
        self.atr: float | None = None
        self._true_ranges: list[float] = []
        self.ewma: float | None = None
        self._returns: list[float] = []

    def scales(self, previous: Candle, vix: float | None) -> dict[str, tuple[float, float]]:
        """Each baseline's (scale, centre) for the next session, from data before it."""
        _, high, low, close = previous
        found: dict[str, tuple[float, float]] = {"random_walk": (1.0, close)}
        if self.atr is not None:
            found["atr"] = (self.atr / close, close)
        if high > low:
            found["pivots"] = ((high - low) / close, (high + low + close) / 3)
        if vix is not None and vix > 0:
            found["vix"] = (vix / 100 / sqrt(TRADING_DAYS), close)
        if self.ewma is not None:
            found["ewma"] = (sqrt(self.ewma), close)
        return found

    def predict(self, previous: Candle,
                scales: Mapping[str, tuple[float, float]]) -> dict[str, Prediction]:
        _, high, low, close = previous
        found: dict[str, Prediction] = {}
        for name, (scale, centre) in scales.items():
            point: dict[str, float] | None = None
            if name == "random_walk":  # the flat random walk: everything at the prior close
                point = {price: close for price in PRICES}
            elif name == "pivots":  # classic floor pivots: P, R1 = 2P - L, S1 = 2P - H
                point = {"open": close, "close": centre, "high": 2 * centre - low,
                         "low": 2 * centre - high, "range": high - low}
            prediction = self.models[name].predict(previous, scale, centre, point)
            if prediction is not None:
                found[name] = prediction
        return found

    def climatology(self) -> dict[str, float] | None:
        if len(self.climate["close_up"]) < self.min_history:
            return None
        return {name: window.mean() for name, window in self.climate.items()}

    def update(self, candle: Candle, previous: Candle,
               scales: Mapping[str, tuple[float, float]]) -> None:
        for name, (scale, centre) in scales.items():
            self.models[name].update(candle, previous, scale, centre)
        self.climate["close_up"].add(float(candle[3] > previous[3]))
        self.climate["break_high"].add(float(candle[1] > previous[1]))
        self.climate["break_low"].add(float(candle[2] < previous[2]))
        true_range = max(candle[1], previous[3]) - min(candle[2], previous[3])
        if self.atr is None:
            self._true_ranges.append(true_range)
            if len(self._true_ranges) == ATR_SESSIONS:
                self.atr = sum(self._true_ranges) / ATR_SESSIONS
        else:
            self.atr = ((ATR_SESSIONS - 1) * self.atr + true_range) / ATR_SESSIONS
        ret = log(candle[3] / previous[3])
        if self.ewma is None:
            self._returns.append(ret)
            if len(self._returns) == HAR_LAGS[-1]:
                self.ewma = sum(r * r for r in self._returns) / len(self._returns)
        else:
            self.ewma = ewma_variance(self.ewma, ret, EWMA_DECAY)


def lags_available(flags: Sequence[bool], needed: int = HAR_LAGS[-1],
                   allowed_missing: int = MAX_MISSING_IN_WINDOW) -> bool:
    """Is the newest regular session available, and are `needed` sizes within reach?

    `flags` has one entry per regular session (special sessions excluded), oldest first:
    True when that session's parts could be measured.
    """
    if not flags or not flags[-1]:
        return False
    found = missing = 0
    for available in reversed(flags):
        if available:
            found += 1
            if found == needed:
                return True
        else:
            missing += 1
            if missing > allowed_missing:
                return False
    return False


# --- the walk-forward loop ----------------------------------------------------------------


def walk_forward(
    calendar: Sequence[CalendarDay],
    vix: Mapping[date, float],
    spec: WingspanSpec,
    *,
    report_from: date,
    report_to: date | None = None,
    on_forecast: Callable[[DayForecast], None] | None = None,
) -> list[DayForecast]:
    """Issue a forecast for every session in [report_from, report_to], each from earlier data.

    Sessions before `report_from` warm the fits, library, calibration and baselines up. For
    each session the forecast is built and recorded first; only then is the session read.
    """
    days = list(calendar)
    if any(a.day >= b.day for a, b in zip(days, days[1:], strict=False)):
        raise ValueError("Calendar must be strictly chronological")
    log_floor = spec.log_floor if spec.har_transform == "log" else None
    history: list[list[float]] = [[], [], [], []]
    measured: list[bool] = []  # per regular session: were its parts measurable?
    models = [_PartModel(spec.har_window) for _ in range(4)]
    library: deque[LibraryDay] = deque(maxlen=spec.library_size)
    scores: dict[tuple[str, float], deque[float]] = {
        (name, level): deque(maxlen=spec.conformal_window)
        for name in QUANTITIES for level in BANDS}
    baselines = _Baselines(spec.baseline_window, spec.min_library)
    found: list[DayForecast] = []
    for index in range(1, len(days)):
        today, prev = days[index], days[index - 1]
        previous = prev.candle
        vix_prev = vix.get(prev.day)
        rows: list[list[float]] | None = None
        if previous is not None and lags_available(measured) and (
                vix_prev is not None or not spec.use_vix):
            built = [har_part_row(
                history[part], vix=vix_prev if spec.use_vix else None,
                weekday=today.day.weekday() if spec.calendar_terms else None,
                holiday_gap=weekday_holidays(prev.day, today.day) if spec.calendar_terms
                else None, log_floor=log_floor) for part in range(4)]
            rows = None if any(row is None for row in built) else [
                row for row in built if row is not None]
        scales: tuple[float, float, float, float] | None = None
        raw: Prediction | None = None
        final: Prediction | None = None
        repaired: float | None = None
        reason: str | None = None
        if today.special is not None:
            reason = "special_session"
        elif previous is None:
            reason = "previous_session_unavailable"
        elif spec.use_vix and vix_prev is None:
            reason = "vix_unavailable"
        elif rows is None:
            reason = "lags_incomplete"
        else:
            predicted = [models[part].predict(rows[part], spec.min_train_rows)
                         for part in range(4)]
            if any(value is None for value in predicted):
                reason = "model_warmup"
            else:
                values = [float(value) for value in predicted if value is not None]
                if spec.har_transform == "log":
                    values = [exp(value) for value in values]
                if not all(value > 0 and isfinite(value) for value in values):
                    reason = "degenerate_scale"
                else:
                    scales = (values[0], values[1], values[2], values[3])
                    if len(library) < spec.min_library:
                        reason = "library_warmup"
                    else:
                        raw, repaired = scenario_prediction(previous, scales, library,
                                                            spec.coherence)
                        if spec.conformal == "rolling":
                            final = recalibrate(raw, scores, spec.min_calibration)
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
            forecast = DayForecast(
                day=today.day, previous_day=prev.day, previous=previous, vix=vix_prev,
                after_special=prev.special is not None, abstained=reason,
                wingspan=final if reason is None else None, raw=raw,
                baselines=baseline_predictions, climatology=climatology,
                scales=scales, repaired_share=repaired)
            found.append(forecast)
            if on_forecast is not None:
                on_forecast(forecast)
        # Only now is the session itself read.
        if today.special is not None:
            continue  # flagged, never a normal day: no lags, fits, library or scores
        if today.candle is None or previous is None:
            measured.append(False)  # ATR and EWMA simply skip it; no value is filled in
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
