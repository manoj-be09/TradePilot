"""NIFTY realized-volatility forecasts from daily candles, scored as forecasts.

A day's variance is the overnight gap squared plus the Garman-Klass range estimate for the
session. The HAR model regresses the log of the next `horizon` days' mean variance on the logs of
the last 1, 5 and 22 days' means, optionally with the log of India VIX's implied daily variance.
Fits are ordinary least squares on data strictly before the forecast day, so a walk-forward score
never sees its own target. Research only: it places no trades and makes no claim about profit.

Wingspan (session OHLC forecasts) splits a day into its overnight gap and the intraday up-move,
down-move and open-to-close return, and forecasts each part's absolute size with a HAR
regression that also takes India VIX, weekday and holiday-gap terms. Its refits run daily, so
the normal equations are accumulated incrementally instead of rebuilt from every row.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from math import exp, log, sqrt

Candle = tuple[float, float, float, float]  # open, high, low, close
TRADING_DAYS = 252


def daily_variance(candle: Candle, previous_close: float) -> float:
    """Gap squared plus the Garman-Klass session variance, never negative."""
    open_, high, low, close = candle
    gap = log(open_ / previous_close)
    session = 0.5 * log(high / low) ** 2 - (2 * log(2) - 1) * log(close / open_) ** 2
    return gap * gap + max(session, 0.0)


def variances(candles: Sequence[Candle]) -> list[float]:
    """One variance per candle after the first."""
    return [daily_variance(candles[at], candles[at - 1][3]) for at in range(1, len(candles))]


def har_row(past: Sequence[float], vix: float | None = None) -> list[float] | None:
    """Regressors for the day after `past` ends: 1, log mean of last 1, 5, 22 days (and VIX)."""
    if len(past) < 22:
        return None
    means = [sum(past[-n:]) / n for n in (1, 5, 22)]
    if min(means) <= 0:
        return None
    row = [1.0, *(log(value) for value in means)]
    if vix is not None:
        if vix <= 0:
            return None
        row.append(log(implied_daily_variance(vix)))
    return row


def implied_daily_variance(vix: float) -> float:
    return (vix / 100) ** 2 / TRADING_DAYS


def target(future: Sequence[float]) -> float | None:
    """Mean daily variance over the horizon; None if any day is zero (log undefined)."""
    if not future or min(future) <= 0:
        return None
    return sum(future) / len(future)


def solve(rows: Sequence[Sequence[float]], ys: Sequence[float]) -> list[float]:
    """Least squares by the normal equations and Gaussian elimination with pivoting."""
    k = len(rows[0])
    a = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    b = [sum(r[i] * y for r, y in zip(rows, ys, strict=True)) for i in range(k)]
    return solve_normal(a, b)


def solve_normal(xtx: Sequence[Sequence[float]], xty: Sequence[float]) -> list[float]:
    """Solve X'X beta = X'y by Gaussian elimination with partial pivoting (inputs unchanged)."""
    k = len(xty)
    a = [list(row) for row in xtx]
    b = list(xty)
    scale = max((abs(a[i][i]) for i in range(k)), default=0.0)
    for col in range(k):
        pivot = max(range(col, k), key=lambda i: abs(a[i][col]))
        if abs(a[pivot][col]) <= 1e-12 * max(scale, 1e-300):
            raise ValueError("Regressors are collinear")
        a[col], a[pivot] = a[pivot], a[col]
        b[col], b[pivot] = b[pivot], b[col]
        for i in range(col + 1, k):
            factor = a[i][col] / a[col][col]
            for j in range(col, k):
                a[i][j] -= factor * a[col][j]
            b[i] -= factor * b[col]
    beta = [0.0] * k
    for i in reversed(range(k)):
        beta[i] = (b[i] - sum(a[i][j] * beta[j] for j in range(i + 1, k))) / a[i][i]
    return beta


class NormalEquations:
    """Running X'X, X'y and y'y, so a daily refit costs O(k^3) instead of O(n k^2).

    `remove` takes back a row added earlier, for a rolling window. Weights allow weighted
    least squares; a removed row must be removed with the weight it was added with.
    """

    def __init__(self, k: int) -> None:
        self.k = k
        self.count = 0
        self.weight = 0.0
        self.xtx = [[0.0] * k for _ in range(k)]
        self.xty = [0.0] * k
        self.yty = 0.0

    def add(self, row: Sequence[float], y: float, weight: float = 1.0) -> None:
        self._update(row, y, weight, 1)

    def remove(self, row: Sequence[float], y: float, weight: float = 1.0) -> None:
        self._update(row, y, -weight, -1)

    def _update(self, row: Sequence[float], y: float, weight: float, count: int) -> None:
        if len(row) != self.k:
            raise ValueError("Row length differs from the model's regressor count")
        for i in range(self.k):
            wi = weight * row[i]
            xtx_i = self.xtx[i]
            for j in range(self.k):
                xtx_i[j] += wi * row[j]
            self.xty[i] += wi * y
        self.yty += weight * y * y
        self.weight += weight
        self.count += count

    def solve(self) -> list[float]:
        if self.count < self.k:
            raise ValueError("Fewer rows than regressors")
        return solve_normal(self.xtx, self.xty)

    def residual_variance(self, beta: Sequence[float]) -> float:
        """Weighted residual sum of squares over (rows - k), never negative."""
        fitted = sum(b * v for b, v in zip(beta, self.xty, strict=True))
        quadratic = sum(beta[i] * beta[j] * self.xtx[i][j]
                        for i in range(self.k) for j in range(self.k))
        rss = self.yty - 2 * fitted + quadratic
        return max(rss, 0.0) / max(self.count - self.k, 1)


@dataclass(frozen=True)
class LogModel:
    """log(target) = beta . row; forecasts in variance units with the lognormal bias fix."""

    beta: tuple[float, ...]
    residual_variance: float

    @classmethod
    def fit(cls, rows: Sequence[Sequence[float]], targets: Sequence[float]) -> "LogModel":
        ys = [log(value) for value in targets]
        beta = solve(rows, ys)
        residuals = [y - sum(b * x for b, x in zip(beta, r, strict=True))
                     for r, y in zip(rows, ys, strict=True)]
        dof = max(len(ys) - len(beta), 1)
        return cls(tuple(beta), sum(e * e for e in residuals) / dof)

    def forecast(self, row: Sequence[float]) -> float:
        return exp(sum(b * x for b, x in zip(self.beta, row, strict=True))
                   + self.residual_variance / 2)


@dataclass(frozen=True)
class DayParts:
    """A session in log terms: gap = ln(O/prev C), up = ln(H/O), down = ln(O/L), ret = ln(C/O)."""

    gap: float
    up: float
    down: float
    ret: float

    def magnitudes(self) -> tuple[float, float, float, float]:
        return abs(self.gap), self.up, self.down, abs(self.ret)


PART_NAMES = ("gap", "up", "down", "ret")


def day_parts(candle: Candle, previous_close: float) -> DayParts:
    """Split one session; the candle must be consistent (low <= open, close <= high)."""
    open_, high, low, close = candle
    if (min(candle) <= 0 or previous_close <= 0
            or not low <= min(open_, close) <= max(open_, close) <= high):
        raise ValueError("Inconsistent candle")
    return DayParts(log(open_ / previous_close), log(high / open_), log(open_ / low),
                    log(close / open_))


HAR_LAGS = (1, 5, 22)
WEEKDAY_TERMS = (0, 1, 2, 3)  # Monday..Thursday dummies; Friday is the base day


def har_part_row(
    past: Sequence[float],
    *,
    vix: float | None,
    weekday: int | None,
    holiday_gap: int | None,
    log_floor: float | None = None,
) -> list[float] | None:
    """Regressors for one part's size on the next session, from its earlier sizes only.

    1, the mean of the last 1, 5 and 22 sizes, then optionally India VIX as a daily standard
    deviation (VIX / 100 / sqrt(252)), Monday-Thursday dummies for the forecast session's
    weekday, and the number of weekday holidays since the previous session (capped at 3).
    With `log_floor` the means and VIX enter as logs (means floored first, as sizes can be 0).
    None when fewer than 22 earlier sizes exist or VIX is required but not positive.
    """
    if len(past) < HAR_LAGS[-1]:
        return None
    means = [sum(past[-n:]) / n for n in HAR_LAGS]
    if log_floor is not None:
        means = [log(value + log_floor) for value in means]
    row = [1.0, *means]
    if vix is not None:
        if vix <= 0:
            return None
        daily = vix / 100 / sqrt(TRADING_DAYS)
        row.append(log(daily) if log_floor is not None else daily)
    if weekday is not None:
        row.extend(1.0 if weekday == day else 0.0 for day in WEEKDAY_TERMS)
    if holiday_gap is not None:
        row.append(float(min(max(holiday_gap, 0), 3)))
    return row


def ewma_variance(previous: float, last_return: float, decay: float = 0.94) -> float:
    """RiskMetrics update: decay * previous + (1 - decay) * last return squared."""
    return decay * previous + (1 - decay) * last_return * last_return


def qlike(actual: float, forecast: float) -> float:
    """Patton's robust loss for variance forecasts; zero when the forecast is exact."""
    ratio = actual / forecast
    return ratio - log(ratio) - 1


def newey_west_t(values: Sequence[float], lags: int) -> float | None:
    """t of the mean with Bartlett-weighted autocovariances, for overlapping targets."""
    n = len(values)
    if n < lags + 2:
        return None
    mean = sum(values) / n
    centered = [v - mean for v in values]
    variance = sum(c * c for c in centered) / n
    for lag in range(1, lags + 1):
        cov = sum(centered[i] * centered[i - lag] for i in range(lag, n)) / n
        variance += 2 * (1 - lag / (lags + 1)) * cov
    if variance <= 0:
        return None
    return mean / sqrt(variance / n)
