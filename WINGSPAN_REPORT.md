# Wingspan — next-session NIFTY 50 and SENSEX forecasts (research report)

**Status:** personal research only. Every number below is from **simulated** forecasts scored
against history. Nothing here is investment advice or a promise about future accuracy, and
nothing in Wingspan feeds paper or live trading, strategy ranking or risk limits (a test fails
if any app or trading/ranking/risk module imports `packages.forecasting`).

## Results in brief

* **Built:** daily next-session forecasts for NIFTY 50 and SENSEX — median and 50/80/95% bands
  for open, high, low, close and range, the expected range in points and percent, and
  P(close up), P(break the prior high), P(break the prior low) — plus a ten-year walk-forward
  backtest with a frozen, digest-pinned holdout. Pure Python, no new dependencies.
* **Data:** 4,684 trading sessions per index (2008-01-01 to 2026-11-30) from Upstox public candles,
  checked against NSE's own archive (NIFTY, India VIX) and Yahoo (all three). No session in the
  scored decade was disputed or missing; 33 special sessions (19 Muhurat, 14 weekend sessions)
  were flagged and never scored as normal days.
* **Holdout (Jan 2023 – Nov 2026, 960 sessions per index, run once):** bands were well
  calibrated (every 80%/95% band passed Kupiec). Range forecasts had the lowest losses of all
  six methods and were 10–41% better than ATR, EWMA, pivots and a flat random walk, but only
  about 2.5% better than calibrated VIX/sqrt(252) bands, which is **not statistically
  significant** (p = 0.27 and 0.33), so the pre-declared "range beats baselines" test **failed**.
  Price bands were no better than the best baseline (−0.9%, p = 0.10).
* **Probabilities:** P(break prior high) and P(break prior low) beat base rates clearly (Brier
  skill +20% to +27%, intervals well above zero), but a calibrated VIX baseline does just as
  well. **P(close up) has no reliable edge** (skill +0.1% to +0.2%, intervals spanning zero).
* **Search:** 11 logged design variants (budget 20) plus one unread plumbing run; the spec was
  frozen and pushed (commit `c02e4f4`) before the holdout ran.


## 1. What was built

| Piece | Where | What it does |
| --- | --- | --- |
| Day parts and HAR pieces | `packages/forecasting/volatility.py` (extended) | Splits a session into overnight gap `ln(O/prevC)`, up-move `ln(H/O)`, down-move `ln(O/L)` and return `ln(C/O)`; HAR rows with 1/5/22-session means, India VIX, weekday and holiday-gap terms; running normal equations so daily refits are cheap; EWMA update. |
| Forecast engine | `packages/forecasting/wingspan.py` | Point-in-time walk-forward loop: HAR per part refit daily on earlier sessions only; the last 500–1,000 historical day shapes standardized by the forecasts made for them at the time, rescaled into coherent OHLC scenarios; medians and 50/80/95% bands with conformal recalibration; P(close up), P(break prior high/low), expected range; the five baselines in the same loop. |
| Scoring | `packages/forecasting/scoring.py`, `wingspan_eval.py` | Pinball loss, MAE, coverage with Kupiec and Christoffersen tests, QLIKE, Brier skill, Diebold-Mariano (Newey-West t from `volatility.py`), paired moving-block bootstrap intervals; breakdowns by year and VIX; worst misses. |
| Data | `packages/forecasting/wingspan_data.py`, `scripts/wingspan-fetch.py`, `scripts/wingspan-build-dataset.py` | Source parsers, fixed reconciliation policy, special-session flags, digest-pinned design and holdout artifacts (private, under `work/`). |
| Frozen study | `packages/forecasting/wingspan_study.py`, `scripts/wingspan-study.py` | Design trials (logged, budgeted), freeze, the single holdout run with a receipt, and the next-session forecast. |
| Report tables | `scripts/wingspan-report.py` | Renders the aggregate tables used below. |
| Tests | `tests/unit/test_wingspan_*.py` | Future data cannot change past forecasts; every scenario is a coherent candle; scoring math against hand-computed values; missing, stale and special inputs abstain; reconciliation policy; holdout gate; research-only import boundary. |

Reused rather than rebuilt: the Upstox provider's `get_historical` and market timings (through a
transport that strips any credential and refuses anything but public candle/timing GETs),
`official_index_close` archive constants and URL, `learning/features.Context.load` for India
VIX closes and the owner's event calendar, `DailyResearchDataset`, `TrialManifest`,
`prepare_daily_windows` and `fingerprint` for digest-pinned inputs and the frozen manifest.

## 2. Model

For the session after each close, Wingspan forecasts the **size** of each of the four parts
(absolute gap, up-move, down-move, absolute return). Each part has its own HAR regression:

`size(t) = b0 + b1·mean1 + b5·mean5 + b22·mean22 + bv·VIX(t-1)/100/sqrt(252) + Mon..Thu dummies + bh·weekday holidays skipped`

fitted by least squares on earlier sessions only and refit every session. The last regular
sessions (500 in the frozen spec; ~1,000 was the starting point and is statistically
indistinguishable, see section 5), each divided part by part by the forecasts that were issued
for it at the time, are multiplied by tomorrow's forecasts. Gap and return keep their sign, then the up and
down moves are lifted where needed so the high is at least max(open, close) and the low at most
min(open, close): **every scenario is a coherent candle by construction** (tested). Scenario
quantiles give medians and bands; a split-conformal step rescales each band by the quantile of
earlier band scores (a band's miss distance in units of its half-width, last 250 forecasts),
then quantiles are re-sorted and kept coherent level by level (H ≥ O, C ≥ L). The same
scenarios give P(close up), P(break prior high), P(break prior low), the expected range
(mean), and the forecast of E[ln(H/L)²] scored by QLIKE.

Baselines (all in the same point-in-time loop, all scored on the same sessions):

| Baseline | Scale for tomorrow | Point forecast |
| --- | --- | --- |
| Flat random walk | constant (unconditional historical simulation of relative moves) | open = high = low = close = prior close |
| ATR(14) | Wilder ATR / prior close | band medians |
| Classic pivots | prior range, centred on P = (H+L+C)/3 | open = prior close, close = P, high = R1 = 2P−L, low = S1 = 2P−H |
| VIX/sqrt(252) | India VIX / 100 / sqrt(252) | band medians |
| EWMA(0.94) | RiskMetrics close-to-close volatility | band medians |

Each baseline turns its scale into bands with the empirical quantiles of its **own** trailing
1,000 standardized outcomes, so every baseline is calibrated on average and the comparison
isolates how well each method tracks volatility from day to day. This makes the baselines
stronger than textbook versions with fixed multipliers.

## 3. Data

Daily OHLC for NIFTY 50 and SENSEX and India VIX closes, 2008-01-01 to 2026-11-30, fetched on
1 December 2026 and kept private under `work/wingspan/` (gitignored; nothing from it is
committed except the aggregates in this report).

| Source | Used for | Reach from this environment |
| --- | --- | --- |
| Upstox public daily candles (`/v3/historical-candle`, no credential sent) | **Primary** for `NSE_INDEX\|Nifty 50`, `BSE_INDEX\|SENSEX`, `NSE_INDEX\|India VIX` | Reachable after `api.upstox.com` was added to the environment's allowed hosts (approved by the owner during this work). No token exists in this workspace and none was used. |
| NSE `ind_close_all` daily archive | **Official second source** for NIFTY 50 and India VIX | Files exist from 2012-02-21; India VIX rows appear from 2014-05-14. NIFTY's archive name changed from "S&P CNX Nifty" to "CNX Nifty" to "Nifty 50"; files from 2014–2015 write dates as DD/MM/YYYY. |
| BSE index archive | Intended second source for SENSEX | **Refused** (Akamai "Access Denied" to non-browser clients). Not worked around; SENSEX is checked against Yahoo only. |
| Yahoo Finance chart API (`^NSEI`, `^BSESN`, `^INDIAVIX`) | Cross-check only | Reachable. Never used to supply a value. |

**Fixed reconciliation policy** (decided from source-difference counts, before any forecast was
scored). Two sources *agree* on a field within 0.011 points (rounding). Primary and official
archive both present: all four fields agree → `verified`; a larger difference of at most 0.1%
keeps the primary as `minor_difference`; more than 0.1% → `disputed`, and the day is excluded.
Without the archive, Yahoo plays the same role (`cross_checked`). India VIX is reconciled on its
close only, the one field Wingspan uses. A primary date carrying two different bars is treated
as missing (the archive may supply it); a primary bar with an odd timestamp needs the archive to
confirm it. A date only Yahoo has is `rejected`: Yahoo never fills anything. Excluded days stay
missing; the forecast loop abstains around them instead of filling.

**Reconciliation outcome per session (2008-01-01 to 2026-11-30)**

| Series | verified | cross_checked | minor_difference | primary_only | official_fallback | disputed | rejected |
|---|---|---|---|---|---|---|---|
| NIFTY | 3592 | 1017 | 61 | 12 | 0 | 2 | 0 |
| SENSEX | 0 | 4507 | 70 | 42 | 0 | 65 | 0 |
| VIX | 3086 | 974 | 9 | 13 | 4 | 300 | 250 |

Coverage by source, primary dates with two bars, oddly stamped primary bars, unusable Yahoo rows and NSE files that failed parsing.

| Series | Upstox | NSE archive | Yahoo | Two bars | Odd stamps | Yahoo unusable | NSE invalid |
|---|---|---|---|---|---|---|---|
| NIFTY | 2008-01-01 to 2026-11-30 | 2012-02-21 to 2026-11-30 | 2008-01-01 to 2026-11-30 | 0 | 0 | 31 | 3 |
| SENSEX | 2008-01-01 to 2026-11-30 | none | 2008-01-02 to 2026-11-30 | 0 | 0 | 26 | 0 |
| VIX | 2009-03-02 to 2026-11-30 | 2014-05-14 to 2026-11-30 | 2008-03-03 to 2026-11-30 | 3 | 106 | 34 | 5 |

Years with excluded or minor-difference dates.

| Series | Year | Disputed | Rejected | Minor difference |
|---|---|---|---|---|
| NIFTY | 2009 | 1 | 0 | 6 |
| NIFTY | 2013 | 0 | 0 | 2 |
| NIFTY | 2015 | 1 | 0 | 51 |
| NIFTY | 2023 | 0 | 0 | 1 |
| NIFTY | 2025 | 0 | 0 | 1 |
| SENSEX | 2008 | 32 | 0 | 23 |
| SENSEX | 2009 | 17 | 0 | 40 |
| SENSEX | 2010 | 1 | 0 | 1 |
| SENSEX | 2011 | 0 | 0 | 1 |
| SENSEX | 2012 | 11 | 0 | 3 |
| SENSEX | 2014 | 2 | 0 | 0 |
| SENSEX | 2016 | 2 | 0 | 0 |
| SENSEX | 2021 | 0 | 0 | 1 |
| SENSEX | 2023 | 0 | 0 | 1 |
| VIX | 2008 | 0 | 199 | 0 |
| VIX | 2009 | 179 | 43 | 6 |
| VIX | 2010 | 116 | 0 | 3 |
| VIX | 2013 | 1 | 8 | 0 |
| VIX | 2015 | 4 | 0 | 0 |

**Special sessions flagged (never treated as normal days)**

| Date | Weekday | Reason | NIFTY range / 20-day median | SENSEX range / 20-day median |
|---|---|---|---|---|
| 2008-10-28 | Tue | muhurat | 1.05 | 0.35 |
| 2009-10-17 | Sat | muhurat | 0.69 | 1.01 |
| 2010-02-06 | Sat | weekend_session | n/a | n/a |
| 2010-11-05 | Fri | muhurat | 0.39 | 0.46 |
| 2011-10-26 | Wed | muhurat | 0.27 | 0.27 |
| 2012-01-07 | Sat | weekend_session | n/a | n/a |
| 2012-03-03 | Sat | weekend_session | n/a | n/a |
| 2012-04-28 | Sat | weekend_session | n/a | n/a |
| 2012-09-08 | Sat | weekend_session | n/a | n/a |
| 2012-11-13 | Tue | muhurat | 0.73 | 0.89 |
| 2013-05-11 | Sat | weekend_session | n/a | n/a |
| 2013-11-03 | Sun | muhurat | 0.43 | 0.48 |
| 2014-03-22 | Sat | weekend_session | n/a | n/a |
| 2014-10-23 | Thu | muhurat | 0.24 | 0.31 |
| 2015-02-28 | Sat | weekend_session | n/a | n/a |
| 2015-11-11 | Wed | muhurat | 0.39 | 0.37 |
| 2016-10-30 | Sun | muhurat | 0.86 | 0.86 |
| 2017-10-19 | Thu | muhurat | 1.09 | 1.32 |
| 2018-11-07 | Wed | muhurat | 0.25 | 0.23 |
| 2019-10-27 | Sun | muhurat | 0.48 | 0.46 |
| 2020-02-01 | Sat | weekend_session | n/a | n/a |
| 2020-11-14 | Sat | muhurat | 0.51 | 0.50 |
| 2021-11-04 | Thu | muhurat | 0.21 | 0.28 |
| 2022-10-24 | Mon | muhurat | 0.32 | 0.31 |
| 2023-11-12 | Sun | muhurat | 0.29 | 0.46 |
| 2024-01-20 | Sat | weekend_session | n/a | n/a |
| 2024-03-02 | Sat | weekend_session | n/a | n/a |
| 2024-05-18 | Sat | weekend_session | n/a | n/a |
| 2024-11-01 | Fri | muhurat | 0.32 | 0.40 |
| 2025-02-01 | Sat | weekend_session | n/a | n/a |
| 2025-10-21 | Tue | muhurat | 0.57 | 0.60 |
| 2026-02-01 | Sun | weekend_session | n/a | n/a |
| 2026-11-08 | Sun | muhurat | 0.44 | 0.49 |


What the lists show (full detail is in the private `work/wingspan/dataset/qa.json`):

* **No session in the scored window (Dec 2016 – Nov 2026) is disputed, rejected or missing** for
  NIFTY, SENSEX or India VIX. Every exclusion is in the 2008–2016 warm-up.
* **NIFTY** — 2 disputed days: 2009-10-08 (Upstox and Yahoo differ on high and low) and
  2015-08-10 (Upstox close 8607.55 against 8525.60 in both the NSE archive and Yahoo). The 61
  minor differences are mostly 0.05-point close differences in 2013–2015; two fall in the
  holdout (2023-09-08 low, 1 point; 2025-09-18 high, 0.4 points). Three 2023 archive files
  (6, 10 and 11 April) carry month-swapped dates and were refused; those days are checked
  against Yahoo instead.
* **SENSEX** — 65 disputed days, 49 of them in 2008–2009 (opens, highs and lows differ between
  Upstox and Yahoo by more than 0.1%), 11 in 2012, 2 in 2014 and 2 in November 2016
  (2016-11-07 and 2016-11-10 lows).
* **India VIX** — Upstox's series starts on 2009-03-02; the 250 rejected dates are Yahoo-only:
  237 before that start (2008 and January–February 2009) and 13 where Upstox has gaps
  (2009-12-07 to 2009-12-11 and eight sessions in April–May 2013). 295 of the 300 disputed
  dates are 2009–2010, where Upstox and Yahoo closes disagree grossly (Yahoo's 2009 highs reach
  54–70 while closes are near 38). Upstox also had three dates with two different bars
  (2015-06-29, 2015-07-02, 2015-08-10; the archive supplied all three, and 2019-07-02, which
  Upstox lacks) and 106 bars stamped at odd times (101 in 2015, 5 in 2016–2018): 103 were
  confirmed by the archive and 3 in 2015 had no archive file, so they stay out. One Upstox VIX
  low of 2.30 on 2016-02-25 is a bad print, harmless because only closes are used (that close
  matches the archive). Two 2021 archive rows give only a VIX close; they were
  refused as rows and Yahoo checked those days.
* **Calendars agree**: NIFTY and SENSEX have identical session dates; every India VIX date is a
  NIFTY session date.
* **Muhurat sessions**: all 19 listed dates (2008–2026) are present in the candles; their
  ranges are mostly 0.2–0.9× the median of the 20 sessions before (the 2008 and 2017 sessions
  and SENSEX's 2009 one reach about 1.0–1.3×, in weeks that were unusually wild or quiet). Upstox's
  market-timings endpoint cannot flag historical special sessions (it returns 09:15–15:30 for the
  2008-10-28 Muhurat date and nothing for 2016-10-30), so the calendar is the source.


## 4. Study protocol (fixed before any 2023+ forecast existed)

**Question.** Do daily-refit HAR forecasts of the four day parts, turned into coherent OHLC
scenarios by rescaling historical day shapes and recalibrated conformally, forecast the next
session's open/high/low/close bands and range better than five simple baselines? Do their
probabilities (close up, break prior high, break prior low) show a reliable edge?

**Periods.** Warm-up 2008-01-01 to 2016-11-30 (fits, scenario library, calibration windows,
baseline histories; never scored). **Design** 2016-12-01 to 2022-12-31: every modelling choice
was made on this period only. **Holdout** 2023-01-01 to 2026-11-30: one run, after freezing.
Each forecast is issued after the prior close from data available then; the loop builds and
records it before reading that session, so later data cannot change it (tested).

**Selection rule (declared before the first trial).** Lowest mean pinball loss (7 levels:
2.5/10/25/50/75/90/97.5%; open, high, low, close; percent of prior close) averaged over NIFTY
and SENSEX on the design period, among variants that keep the requested conformal
recalibration (the run without it is an ablation) and whose 15 band coverages (5 quantities ×
50/80/95%) are each within 3 points of nominal on both indices; if none qualifies, the lowest
loss overall. Ties within 0.5% go to the lower mean range QLIKE. Declared search budget: 20
design runs. Declared variant list: base; no recalibration; calibration window 500; HAR
rolling window 1,000 and 2,000; no VIX term; no weekday/holiday terms; log-HAR; library 500 and
1,500; one shared intraday scale ratio; then at most a few combinations of single changes that
helped, each counted.

**Pass/fail rules for the holdout (declared before it ran).**

* *Range forecasts beat the baselines* on an index if Wingspan's mean range QLIKE **and** range
  pinball loss are both lower than the best baseline's on the same sessions, each with a
  two-sided Diebold-Mariano p < 0.05.
* *Price bands beat the baselines* on an index if Wingspan's mean pinball loss over open, high,
  low and close is lower than the best baseline's with DM p < 0.05.
* *Bands are calibrated* if the 80% and 95% bands of every quantity pass Kupiec at the 5%
  level; Christoffersen results are reported alongside.
* *A probability has a reliable edge* only if its Brier skill against trailing climatology is
  positive, its DM p < 0.05 and its 95% block-bootstrap interval excludes zero. Otherwise it is
  reported as **no reliable edge**, whatever the point estimate.
* "Best baseline" is, per loss, the baseline with the lowest mean loss on the evaluated holdout
  sessions themselves: the strictest comparison, chosen after the fact against Wingspan.

**Integrity controls and their limits.** Design runs read only the design artifacts, after
`prepare_daily_windows` has checked them against a `TrialManifest` whose separate holdout
digest makes it reject any input reaching past the design period. Freezing writes a manifest
that pins the spec, all eight artifact digests, the calculation source digest, the design-log
digest and the number of runs; the holdout runner refuses to start if any of them changed or if
a receipt from an earlier holdout run exists. As `HOLDOUT_ACCESS_AUDIT.md` says, a digest
proves identity, not an access boundary: the same agent fetched and reconciled all years.
Data-quality checks (status counts, source disagreements) did run over 2023–2026, and some
recent prices were seen while probing sources, but no forecast, fit or score on a 2023+
session was computed before the freeze commit was pushed.

## 5. Design phase (Dec 2016 – Dec 2022 only)

Eleven logged runs, all on design data only and all with the same calculation source. Each row
is one complete walk-forward over both indices (about 1,500 scored sessions each; the only
abstentions were the 7 special sessions per index). "Mean pinball" is the selection loss.

| # | Variant | Mean pinball | Range QLIKE | Eligible | NIFTY pinball vs best baseline | NIFTY cov95 close | SENSEX pinball vs best baseline | SENSEX cov95 close |
|---|---|---|---|---|---|---|---|---|
| 1 | base | 0.1582 | 0.3489 | yes | 0.1597 vs 0.1599 (atr, p=0.729) | 0.951 | 0.1567 vs 0.1573 (atr, p=0.373) | 0.955 |
| 2 | no-recalibration | 0.1580 | 0.3489 | no | 0.1594 vs 0.1599 (atr, p=0.424) | 0.960 | 0.1566 vs 0.1573 (atr, p=0.235) | 0.959 |
| 3 | calibration-window-500 | 0.1581 | 0.3489 | no | 0.1595 vs 0.1599 (atr, p=0.443) | 0.949 | 0.1567 vs 0.1573 (atr, p=0.262) | 0.949 |
| 4 | har-rolling-1000 | 0.1581 | 0.3592 | yes | 0.1596 vs 0.1599 (atr, p=0.723) | 0.950 | 0.1565 vs 0.1573 (atr, p=0.370) | 0.953 |
| 5 | har-rolling-2000 | 0.1582 | 0.3526 | yes | 0.1596 vs 0.1599 (atr, p=0.714) | 0.950 | 0.1567 vs 0.1573 (atr, p=0.347) | 0.955 |
| 6 | no-vix | 0.1598 | 0.4142 | yes | 0.1610 vs 0.1599 (atr, p=0.013) | 0.949 | 0.1586 vs 0.1573 (atr, p=0.004) | 0.949 |
| 7 | no-calendar-terms | 0.1586 | 0.3539 | yes | 0.1601 vs 0.1599 (atr, p=0.683) | 0.951 | 0.1571 vs 0.1573 (atr, p=0.783) | 0.954 |
| 8 | log-har | 0.1598 | 0.3949 | yes | 0.1620 vs 0.1599 (atr, p=<0.001) | 0.951 | 0.1576 vs 0.1573 (atr, p=0.465) | 0.954 |
| 9 | library-500 | 0.1582 | 0.3486 | yes | 0.1598 vs 0.1599 (atr, p=0.897) | 0.953 | 0.1566 vs 0.1573 (atr, p=0.332) | 0.952 |
| 10 | library-1500 | 0.1583 | 0.3544 | yes | 0.1597 vs 0.1599 (atr, p=0.846) | 0.951 | 0.1568 vs 0.1573 (atr, p=0.494) | 0.954 |
| 11 | shared-intraday-scale | 0.1580 | 0.3570 | yes | 0.1595 vs 0.1599 (atr, p=0.565) | 0.950 | 0.1564 vs 0.1573 (atr, p=0.133) | 0.953 |

**Applying the declared rule.** Trial 2 (no recalibration) is an ablation and also misses the
coverage condition (range 50% band covered 53–54%); trial 3 misses it on SENSEX's open 50% band
(46.8%). Among the eligible runs the lowest loss is trial 11 (0.15797); trials 1, 4, 5, 7, 9,
10 and 11 all lie within the 0.5% tie margin, so the lowest mean range QLIKE decides: **trial 9,
library of 500 sessions (0.3486)**, against the base's 0.3489. That margin is negligible; the
base with ~1,000 shapes is statistically indistinguishable on every design metric, and the
rule, not a judgement after the fact, made the choice. No combination runs were made: no single
change beat the base by more than the tie margin, so combining them could only add search.

What the design period already showed (frozen trial 9; positive change = Wingspan's loss
higher, intervals are 95% moving-block bootstrap):

| Index | Price pinball vs best baseline (ATR) | Range pinball vs VIX/sqrt(252) | Range QLIKE vs VIX/sqrt(252) | Brier skill: break high / break low / close up |
| --- | --- | --- | --- | --- |
| NIFTY | −0.1% (−1.0% to +0.8%), p = 0.90 | −3.6% (−6.9% to −0.6%), p = 0.04 | −8.4% (−13.2% to −3.3%), p = 0.004 | +25.6% / +18.6% / −0.6% |
| SENSEX | −0.4% (−1.2% to +0.4%), p = 0.33 | −5.1% (−8.9% to −1.5%), p = 0.02 | −10.6% (−16.2% to −4.8%), p = 0.002 | +28.3% / +18.7% / −0.5% |

So before the holdout the expected pattern was already visible: range forecasts better than
every baseline, price bands no better than calibrated ATR bands, large skill for breaking the
prior high or low (mostly from where the prior close sits inside the prior range), and no skill
for direction. The removal ablations show where the range skill comes from: dropping the VIX
term raises range QLIKE by 19% and makes price bands worse than ATR; the log-HAR form is worse
than HAR on absolute sizes.

**Everything run on design-period data**, for the count: the 11 logged trials above; one
earlier plumbing run of the `design` and `freeze` commands on a scratch copy of a partial
dataset (library 600), whose metrics were written to a scratch file and discarded unread; one
smoke run of the base spec that printed only session counts, abstention counts and one example
forecast (no accuracy figure). Data-handling rules were set from counts, never from accuracy:
the agreement tolerances from the Upstox–Yahoo difference distribution, Yahoo demoted to
cross-check-only after its 2009 VIX highs, and the lag-window allowance (latest session must be
fresh; at most 5 missing sessions within reach of the 22 lags) after a strict "22 contiguous
sessions" rule, and then an allowance of 3, still turned two disputed SENSEX days of November
2016 into nine abstentions in December 2016.

## 6. Frozen study

`wingspan-session-ohlc-v1`, frozen 2026-12-01 03:53 UTC, manifest digest
`e9b7515481ab5be7c3f5be50300b2845ded422a43d0214021ae17a3cbb74ba52`.

| Field | Value |
| --- | --- |
| Spec | HAR on absolute part sizes, expanding window, India VIX, weekday and holiday-gap terms, minimum 250 training rows; library of 500 standardized sessions; coherence by lifting up/down moves; rolling split-conformal recalibration over the last 250 forecasts (minimum 100); baselines on trailing 1,000 sessions |
| Runs on design data | 11 logged (declared budget 20), plus the unread plumbing run |
| Calculation source digest | `b6e2c7f13fce705db308f861e70dbe682a0dd070579b51954cf09bd321e72644` |
| Design log digest | `3b6d6bddda8b0e35296dd43f94bab64f8eca525a472b93501001712a9386122e` |
| Artifact `design/NIFTY` | `faf55f26f06e3db5793446967f8f3af66e968e3d2f72085d0e5a02370b97c0c5` |
| Artifact `design/SENSEX` | `f97fb87492aa09ad2d3ec9bd1031a622b1e2deae95e567899461989406606b1e` |
| Artifact `design/VIX` | `f8ff34668ed08b8b2538dac5e4c6dffbfa2973eca8801b5c877963e1fcbd75b0` |
| Artifact `design/sessions` | `902efda9f404766dcaf0c970dacfec853818845cfc83d210c2506e78c9d050a0` |
| Artifact `holdout/NIFTY` | `9bbf7ea88f8971fa93ef1ab9e36490ac1317ef51e98fd245d3a33affc3bf186b` |
| Artifact `holdout/SENSEX` | `1a0074593abfeddeca06cb490d73703ebcb66a804d6fc9469e5e4f566a633c72` |
| Artifact `holdout/VIX` | `e937d19f16ec1309366af536f2f6902c408ab1ddd20ef6acf1e07c41c2e6a140` |
| Artifact `holdout/sessions` | `6e58574920da34a95413637368514fe78fa542f9f9958a7e80f4943e29b7d3e9` |

The holdout command checks every value above, refuses to run twice, and writes a receipt.

## 7. Holdout results (Jan 2023 – Nov 2026, run once)

The holdout ran once at 2026-12-01 03:55 UTC, after the freeze commit was pushed (receipt
digest of the results file `53814de27e62…`). Inside that run, the design-period forecasts came
out bit-identical to frozen trial 9 on both indices: adding 2023–2026 data changed no earlier
forecast. In the holdout the only abstentions were the 9 special sessions per index; no data
was missing or stale.

**Verdicts against the rules declared before the run**

| Rule | NIFTY | SENSEX | Verdict |
| --- | --- | --- | --- |
| Range beats the best baseline (QLIKE **and** range pinball, DM p < 0.05) | QLIKE −2.4% (−6.2% to +1.8%), p = 0.27; range pinball −1.5% (−3.3% to +0.4%), p = 0.15, both vs VIX/sqrt(252) | QLIKE −2.6% (−7.1% to +2.5%), p = 0.33; range pinball −1.4% (−3.6% to +1.0%), p = 0.24 | **Not met.** Lowest range losses of all six methods, but not significantly better than VIX/sqrt(252) bands |
| Price bands beat the best baseline (pinball O/H/L/C, DM p < 0.05) | −0.9% (−1.9% to +0.1%), p = 0.10 vs VIX/sqrt(252) | −0.9% (−2.0% to +0.2%), p = 0.10 | **Not met** |
| 80% and 95% bands calibrated (Kupiec at 5%) | all pass (smallest p = 0.47); Christoffersen all > 0.2 | all pass (smallest p = 0.57); Christoffersen all ≥ 0.056 | **Met** |
| Reliable edge: P(break prior high) | Brier skill +27.1% (+21.7% to +32.0%), p < 0.001 | +27.2% (+22.9% to +31.4%), p < 0.001 | **Edge vs climatology**; none vs the calibrated VIX baseline's own probabilities (Brier +0.6%, p = 0.48) |
| Reliable edge: P(break prior low) | +21.1% (+16.8% to +25.0%), p < 0.001 | +19.8% (+15.7% to +23.5%), p < 0.001 | **Edge vs climatology**; none vs the VIX baseline (−0.4% / −0.5%, p ≈ 0.5) |
| Reliable edge: P(close up) | +0.2% (−0.5% to +0.9%), p = 0.66 | +0.1% (−0.5% to +0.7%), p = 0.80 | **No reliable edge** |

Read plainly: against ATR, EWMA, pivots and the flat random walk the range forecasts were far
better in the holdout too (range QLIKE 0.368 against 0.414, 0.432, 0.585 and 0.622 on NIFTY, that
is 11–41% lower; SENSEX alike), but the VIX/sqrt(252) baseline, given the same calibrated
treatment, came within about 2.5%, close enough that four years of sessions cannot separate the
two. The design period's clear range advantage over VIX (8–11% QLIKE) shrank to about a quarter
of that: by year, Wingspan's range QLIKE was below the best baseline's in 2023 and 2024 and
slightly above it in 2025 and 2026. The break-high/low probabilities are useful against base rates, but that usefulness
comes from where the prior close sits inside the prior range plus any sensible volatility scale;
it is not unique to Wingspan. Direction: nothing, as expected.

The worst misses are event days: 2024-06-04 (general-election counting day; NIFTY's low came in
8.1% below the median forecast), 2025-04-07 (global sell-off; open 5.2% below), 2026-02-03
(open 4.8% above), 2024-06-03 (the exit-poll gap), 2024-08-05, and a cluster in March 2026 when
India VIX ran at 19–28. Wingspan has no event calendar, so scheduled shocks arrive as surprises;
bands at VIX 20–25 covered only 88.6–91.4% of closes in the holdout (35 sessions).


### NIFTY: 960 scored sessions, 2023-01-02 to 2026-11-30

Abstained: {'special_session': 9}; left out of the common sample: {'special_session': 9}.

Pinball loss (percent of prior close, mean of 7 quantile levels) and range QLIKE; lower is better.

| Method | Prices (O/H/L/C) | Open | High | Low | Close | Range | Range QLIKE |
|---|---|---|---|---|---|---|---|
| Wingspan | 0.1264 | 0.0955 | 0.1154 | 0.1311 | 0.1637 | 0.0852 | 0.3684 |
| Flat random walk | 0.1350 | 0.1019 | 0.1262 | 0.1397 | 0.1724 | 0.1050 | 0.6218 |
| ATR(14) | 0.1281 | 0.0966 | 0.1170 | 0.1335 | 0.1654 | 0.0889 | 0.4139 |
| Classic pivots | 0.1464 | 0.1157 | 0.1343 | 0.1541 | 0.1816 | 0.1137 | 0.5847 |
| VIX/sqrt(252) | 0.1275 | 0.0963 | 0.1165 | 0.1327 | 0.1646 | 0.0865 | 0.3776 |
| EWMA(0.94) | 0.1296 | 0.0974 | 0.1186 | 0.1356 | 0.1669 | 0.0958 | 0.4323 |

Mean absolute error of the point forecast, points / percent of prior close (Wingspan and band baselines: median; flat random walk: prior close; pivots: P, R1, S1).

| Method | Open | High | Low | Close | Range |
|---|---|---|---|---|---|
| Wingspan | 73.4 / 0.321% | 92.8 / 0.406% | 106.3 / 0.466% | 134.7 / 0.590% | 68.8 / 0.300% |
| Flat random walk | 75.2 / 0.330% | 131.8 / 0.580% | 130.5 / 0.571% | 135.3 / 0.593% | 82.8 / 0.365% |
| ATR(14) | 73.7 / 0.322% | 93.1 / 0.407% | 107.1 / 0.469% | 134.9 / 0.591% | 72.7 / 0.317% |
| Classic pivots | 75.2 / 0.330% | 96.7 / 0.424% | 118.0 / 0.516% | 141.6 / 0.621% | 91.1 / 0.398% |
| VIX/sqrt(252) | 73.7 / 0.321% | 92.9 / 0.406% | 106.8 / 0.468% | 134.9 / 0.591% | 70.5 / 0.308% |
| EWMA(0.94) | 73.7 / 0.322% | 94.7 / 0.414% | 108.7 / 0.476% | 134.9 / 0.591% | 79.1 / 0.344% |

Wingspan band coverage with Kupiec (unconditional) and Christoffersen (independence) p-values; width is the mean band width in percent of prior close.

| Quantity | Nominal | Coverage | Kupiec p | Christoffersen p | Width % | Closest baseline |
|---|---|---|---|---|---|---|
| open | 0.50 | 0.497 | 0.846 | 0.627 | 0.48 | Classic pivots 0.520 |
| open | 0.80 | 0.809 | 0.465 | 0.207 | 1.04 | EWMA(0.94) 0.809 |
| open | 0.95 | 0.950 | 1.000 | 0.695 | 1.99 | EWMA(0.94) 0.950 |
| high | 0.50 | 0.502 | 0.897 | 0.975 | 0.64 | Classic pivots 0.504 |
| high | 0.80 | 0.802 | 0.872 | 0.473 | 1.29 | Classic pivots 0.803 |
| high | 0.95 | 0.951 | 0.882 | 0.830 | 2.35 | EWMA(0.94) 0.950 |
| low | 0.50 | 0.494 | 0.699 | 0.978 | 0.73 | EWMA(0.94) 0.496 |
| low | 0.80 | 0.793 | 0.574 | 0.268 | 1.44 | VIX/sqrt(252) 0.812 |
| low | 0.95 | 0.950 | 1.000 | 0.779 | 2.42 | ATR(14) 0.950 |
| close | 0.50 | 0.494 | 0.699 | 0.422 | 0.97 | Classic pivots 0.500 |
| close | 0.80 | 0.797 | 0.809 | 0.612 | 1.84 | Classic pivots 0.803 |
| close | 0.95 | 0.949 | 0.883 | 0.729 | 3.19 | ATR(14) 0.950 |
| range | 0.50 | 0.515 | 0.366 | 0.744 | 0.48 | EWMA(0.94) 0.497 |
| range | 0.80 | 0.802 | 0.872 | 0.896 | 0.95 | EWMA(0.94) 0.793 |
| range | 0.95 | 0.946 | 0.559 | 0.910 | 1.59 | Classic pivots 0.945 |

Diebold-Mariano test against the baseline with the lowest mean loss on the same sessions (negative t favours Wingspan; Newey-West variance).

| Loss | Best baseline | Wingspan | Baseline | Change | 95% block-bootstrap interval | DM t | p |
|---|---|---|---|---|---|---|---|
| ape_close | ewma | 0.5897 | 0.5907 | -0.2% | -0.7% to +0.3% | -0.62 | 0.532 |
| ape_high | vix | 0.4059 | 0.4064 | -0.1% | -1.0% to +0.9% | -0.21 | 0.836 |
| ape_low | vix | 0.4655 | 0.4680 | -0.5% | -1.7% to +0.7% | -0.88 | 0.381 |
| ape_open | vix | 0.3207 | 0.3215 | -0.3% | -1.1% to +0.5% | -0.60 | 0.547 |
| ape_range | vix | 0.3000 | 0.3077 | -2.5% | -4.5% to -0.6% | -2.51 | 0.012 |
| brier_break_high | vix | 0.1819 | 0.1808 | 0.6% | -1.1% to +2.4% | 0.70 | 0.482 |
| brier_break_low | vix | 0.1963 | 0.1971 | -0.4% | -1.5% to +0.8% | -0.61 | 0.543 |
| brier_close_up | random_walk | 0.2485 | 0.2489 | -0.2% | -0.9% to +0.5% | -0.44 | 0.662 |
| pinball_close | vix | 0.1637 | 0.1646 | -0.6% | -1.6% to +0.4% | -1.19 | 0.233 |
| pinball_high | vix | 0.1154 | 0.1165 | -0.9% | -2.5% to +0.5% | -1.06 | 0.289 |
| pinball_low | vix | 0.1311 | 0.1327 | -1.3% | -2.5% to +0.0% | -1.96 | 0.050 |
| pinball_open | vix | 0.0955 | 0.0963 | -0.8% | -2.4% to +1.0% | -0.88 | 0.379 |
| pinball_prices | vix | 0.1264 | 0.1275 | -0.9% | -1.9% to +0.1% | -1.63 | 0.103 |
| pinball_range | vix | 0.0852 | 0.0865 | -1.5% | -3.3% to +0.4% | -1.43 | 0.152 |
| qlike_range | vix | 0.3684 | 0.3776 | -2.4% | -6.2% to +1.8% | -1.09 | 0.274 |

Probabilities: Brier skill against trailing 1,000-session climatology (DM p on squared errors).

| Event | Event rate | Mean forecast | Brier | Climatology Brier | Skill | 95% interval | DM p |
|---|---|---|---|---|---|---|---|
| close_up | 0.533 | 0.539 | 0.2485 | 0.2489 | 0.2% | -0.5% to +0.9% | 0.662 |
| break_high | 0.528 | 0.536 | 0.1819 | 0.2496 | 27.1% | +21.7% to +32.0% | <0.001 |
| break_low | 0.465 | 0.464 | 0.1963 | 0.2487 | 21.1% | +16.8% to +25.0% | <0.001 |

NIFTY by year

| Group | n | Pinball | Best baseline | DM p | QLIKE | Best baseline QLIKE | Cov95 close | Cov95 high | Cov95 low |
|---|---|---|---|---|---|---|---|---|---|
| 2023 | 245 | 0.1007 | 0.1003 (vix) | 0.601 | 0.287 | 0.302 | 0.943 | 0.943 | 0.943 |
| 2024 | 245 | 0.1295 | 0.1306 (vix) | 0.255 | 0.556 | 0.584 | 0.955 | 0.951 | 0.955 |
| 2025 | 247 | 0.1148 | 0.1167 (vix) | 0.259 | 0.294 | 0.284 | 0.964 | 0.964 | 0.964 |
| 2026 | 223 | 0.1642 | 0.1660 (vix) | 0.300 | 0.334 | 0.332 | 0.933 | 0.946 | 0.937 |

NIFTY by prior-day India VIX

| Group | n | Pinball | Best baseline | DM p | QLIKE | Best baseline QLIKE | Cov95 close | Cov95 high | Cov95 low |
|---|---|---|---|---|---|---|---|---|---|
| 13-16 | 367 | 0.1308 | 0.1307 (vix) | 0.886 | 0.374 | 0.399 | 0.951 | 0.959 | 0.954 |
| 16-20 | 123 | 0.1509 | 0.1498 (vix) | 0.579 | 0.340 | 0.322 | 0.992 | 0.967 | 0.976 |
| 20-25 | 35 | 0.3031 | 0.3310 (ewma) | 0.061 | 1.275 | 1.262 | 0.886 | 0.943 | 0.886 |
| <13 | 428 | 0.0980 | 0.0981 (vix) | 0.936 | 0.301 | 0.303 | 0.939 | 0.939 | 0.944 |
| >=25 | 7 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

NIFTY: 20 worst misses (largest median error, percent of prior close)

| Date | Part | Error % | VIX | Median | Actual | Outside 95% |
|---|---|---|---|---|---|---|
| 2024-06-04 | low | -8.11 | 20.9 | 23167.9 | 21281.5 | low, close |
| 2025-04-07 | open | -5.19 | 13.8 | 22947.2 | 21758.4 | open, high, low, close |
| 2026-02-03 | open | +4.81 | 13.9 | 25101.1 | 26308.0 | open, high, low, close |
| 2026-04-08 | close | +3.61 | 24.7 | 23161.9 | 23997.3 | open, low, close |
| 2025-05-12 | close | +3.60 | 21.6 | 24060.8 | 24924.7 | high, low, close |
| 2024-06-03 | open | +3.36 | 24.6 | 22581.2 | 23337.9 | open, high, low, close |
| 2026-03-19 | close | -3.31 | 18.7 | 23790.1 | 23002.2 | open, high, low, close |
| 2024-06-05 | close | +3.09 | 26.8 | 21945.0 | 22620.3 | none |
| 2024-08-05 | low | -3.05 | 14.3 | 24648.4 | 23893.7 | open, high, low, close |
| 2026-03-23 | close | -2.72 | 22.8 | 23140.9 | 22512.7 | none |
| 2026-03-09 | low | -2.62 | 19.9 | 24337.5 | 23697.8 | open, high |
| 2026-11-05 | close | +2.41 | 15.2 | 23958.2 | 24536.6 | open, high, low, close |
| 2026-04-01 | open | +2.33 | 27.9 | 22377.7 | 22899.0 | none |
| 2024-11-22 | close | +2.30 | 16.0 | 23369.9 | 23907.2 | high, close |
| 2026-03-27 | close | -2.29 | 24.6 | 23354.1 | 22819.6 | none |
| 2026-03-30 | close | -2.29 | 26.8 | 22852.9 | 22331.4 | none |
| 2024-10-03 | close | -2.23 | 12.0 | 25824.7 | 25250.1 | open, high, low, close |
| 2026-03-13 | close | -2.19 | 21.5 | 23668.4 | 23151.1 | none |
| 2026-07-08 | low | -2.18 | 11.7 | 24336.0 | 23805.2 | high, low, close |
| 2024-01-17 | close | -2.16 | 13.6 | 22048.4 | 21572.0 | open, high, low, close |
### SENSEX: 960 scored sessions, 2023-01-02 to 2026-11-30

Abstained: {'special_session': 9}; left out of the common sample: {'special_session': 9}.

Pinball loss (percent of prior close, mean of 7 quantile levels) and range QLIKE; lower is better.

| Method | Prices (O/H/L/C) | Open | High | Low | Close | Range | Range QLIKE |
|---|---|---|---|---|---|---|---|
| Wingspan | 0.1278 | 0.0973 | 0.1177 | 0.1314 | 0.1649 | 0.0858 | 0.3614 |
| Flat random walk | 0.1367 | 0.1040 | 0.1287 | 0.1403 | 0.1737 | 0.1058 | 0.6160 |
| ATR(14) | 0.1294 | 0.0985 | 0.1193 | 0.1334 | 0.1664 | 0.0893 | 0.4033 |
| Classic pivots | 0.1475 | 0.1174 | 0.1361 | 0.1544 | 0.1822 | 0.1138 | 0.5549 |
| VIX/sqrt(252) | 0.1290 | 0.0985 | 0.1186 | 0.1332 | 0.1658 | 0.0870 | 0.3712 |
| EWMA(0.94) | 0.1308 | 0.0988 | 0.1209 | 0.1354 | 0.1680 | 0.0958 | 0.4204 |

Mean absolute error of the point forecast, points / percent of prior close (Wingspan and band baselines: median; flat random walk: prior close; pivots: P, R1, S1).

| Method | Open | High | Low | Close | Range |
|---|---|---|---|---|---|
| Wingspan | 241.3 / 0.321% | 311.2 / 0.415% | 349.5 / 0.466% | 444.9 / 0.594% | 228.2 / 0.304% |
| Flat random walk | 248.3 / 0.330% | 440.5 / 0.590% | 429.0 / 0.572% | 446.7 / 0.597% | 273.9 / 0.368% |
| ATR(14) | 242.6 / 0.323% | 311.9 / 0.416% | 351.4 / 0.469% | 445.8 / 0.595% | 241.4 / 0.321% |
| Classic pivots | 248.3 / 0.330% | 323.9 / 0.433% | 388.1 / 0.517% | 467.0 / 0.624% | 302.6 / 0.402% |
| VIX/sqrt(252) | 242.6 / 0.323% | 311.1 / 0.415% | 351.2 / 0.469% | 446.0 / 0.595% | 231.9 / 0.309% |
| EWMA(0.94) | 241.8 / 0.321% | 317.1 / 0.423% | 356.8 / 0.476% | 445.8 / 0.595% | 260.8 / 0.346% |

Wingspan band coverage with Kupiec (unconditional) and Christoffersen (independence) p-values; width is the mean band width in percent of prior close.

| Quantity | Nominal | Coverage | Kupiec p | Christoffersen p | Width % | Closest baseline |
|---|---|---|---|---|---|---|
| open | 0.50 | 0.517 | 0.302 | 0.195 | 0.46 | VIX/sqrt(252) 0.499 |
| open | 0.80 | 0.804 | 0.746 | 0.100 | 1.03 | VIX/sqrt(252) 0.802 |
| open | 0.95 | 0.951 | 0.882 | 0.314 | 2.05 | Classic pivots 0.948 |
| high | 0.50 | 0.492 | 0.606 | 0.452 | 0.67 | Classic pivots 0.497 |
| high | 0.80 | 0.804 | 0.746 | 0.784 | 1.32 | Classic pivots 0.800 |
| high | 0.95 | 0.948 | 0.769 | 0.235 | 2.44 | ATR(14) 0.944 |
| low | 0.50 | 0.493 | 0.651 | 0.679 | 0.74 | Classic pivots 0.510 |
| low | 0.80 | 0.793 | 0.574 | 0.445 | 1.46 | VIX/sqrt(252) 0.809 |
| low | 0.95 | 0.949 | 0.883 | 0.260 | 2.44 | EWMA(0.94) 0.949 |
| close | 0.50 | 0.497 | 0.846 | 0.186 | 0.98 | Classic pivots 0.500 |
| close | 0.80 | 0.793 | 0.574 | 0.056 | 1.89 | Classic pivots 0.799 |
| close | 0.95 | 0.951 | 0.882 | 0.314 | 3.21 | ATR(14) 0.949 |
| range | 0.50 | 0.489 | 0.478 | 0.266 | 0.49 | EWMA(0.94) 0.501 |
| range | 0.80 | 0.796 | 0.748 | 0.681 | 0.98 | VIX/sqrt(252) 0.797 |
| range | 0.95 | 0.948 | 0.769 | 0.801 | 1.62 | Classic pivots 0.942 |

Diebold-Mariano test against the baseline with the lowest mean loss on the same sessions (negative t favours Wingspan; Newey-West variance).

| Loss | Best baseline | Wingspan | Baseline | Change | 95% block-bootstrap interval | DM t | p |
|---|---|---|---|---|---|---|---|
| ape_close | atr | 0.5938 | 0.5949 | -0.2% | -0.7% to +0.3% | -0.67 | 0.503 |
| ape_high | vix | 0.4150 | 0.4149 | 0.0% | -1.0% to +1.1% | 0.08 | 0.936 |
| ape_low | vix | 0.4660 | 0.4686 | -0.5% | -1.9% to +1.2% | -0.73 | 0.466 |
| ape_open | ewma | 0.3207 | 0.3213 | -0.2% | -1.2% to +0.9% | -0.38 | 0.707 |
| ape_range | vix | 0.3035 | 0.3085 | -1.6% | -4.0% to +0.7% | -1.36 | 0.172 |
| brier_break_high | vix | 0.1825 | 0.1814 | 0.6% | -1.2% to +2.5% | 0.71 | 0.479 |
| brier_break_low | vix | 0.1997 | 0.2007 | -0.5% | -1.9% to +0.9% | -0.70 | 0.483 |
| brier_close_up | random_walk | 0.2490 | 0.2492 | -0.1% | -0.7% to +0.5% | -0.25 | 0.801 |
| pinball_close | vix | 0.1649 | 0.1658 | -0.5% | -1.6% to +0.4% | -1.09 | 0.274 |
| pinball_high | vix | 0.1177 | 0.1186 | -0.8% | -2.3% to +0.6% | -0.96 | 0.338 |
| pinball_low | vix | 0.1314 | 0.1332 | -1.3% | -2.7% to +0.1% | -1.86 | 0.063 |
| pinball_open | atr | 0.0973 | 0.0985 | -1.1% | -2.9% to +0.8% | -1.19 | 0.233 |
| pinball_prices | vix | 0.1278 | 0.1290 | -0.9% | -2.0% to +0.2% | -1.64 | 0.102 |
| pinball_range | vix | 0.0858 | 0.0870 | -1.4% | -3.6% to +1.0% | -1.17 | 0.244 |
| qlike_range | vix | 0.3614 | 0.3712 | -2.6% | -7.1% to +2.5% | -0.98 | 0.327 |

Probabilities: Brier skill against trailing 1,000-session climatology (DM p on squared errors).

| Event | Event rate | Mean forecast | Brier | Climatology Brier | Skill | 95% interval | DM p |
|---|---|---|---|---|---|---|---|
| close_up | 0.526 | 0.535 | 0.2490 | 0.2492 | 0.1% | -0.5% to +0.7% | 0.801 |
| break_high | 0.517 | 0.529 | 0.1825 | 0.2507 | 27.2% | +22.9% to +31.4% | <0.001 |
| break_low | 0.469 | 0.470 | 0.1997 | 0.2488 | 19.8% | +15.7% to +23.5% | <0.001 |

SENSEX by year

| Group | n | Pinball | Best baseline | DM p | QLIKE | Best baseline QLIKE | Cov95 close | Cov95 high | Cov95 low |
|---|---|---|---|---|---|---|---|---|---|
| 2023 | 245 | 0.1000 | 0.0998 (vix) | 0.833 | 0.282 | 0.291 | 0.947 | 0.935 | 0.951 |
| 2024 | 245 | 0.1307 | 0.1312 (vix) | 0.697 | 0.522 | 0.560 | 0.951 | 0.955 | 0.967 |
| 2025 | 247 | 0.1142 | 0.1162 (vix) | 0.213 | 0.301 | 0.293 | 0.972 | 0.955 | 0.955 |
| 2026 | 223 | 0.1704 | 0.1724 (atr) | 0.226 | 0.338 | 0.329 | 0.933 | 0.946 | 0.919 |

SENSEX by prior-day India VIX

| Group | n | Pinball | Best baseline | DM p | QLIKE | Best baseline QLIKE | Cov95 close | Cov95 high | Cov95 low |
|---|---|---|---|---|---|---|---|---|---|
| 13-16 | 367 | 0.1324 | 0.1321 (vix) | 0.672 | 0.376 | 0.404 | 0.951 | 0.954 | 0.959 |
| 16-20 | 123 | 0.1539 | 0.1532 (vix) | 0.764 | 0.336 | 0.313 | 0.992 | 0.976 | 0.967 |
| 20-25 | 35 | 0.3004 | 0.3288 (ewma) | 0.089 | 1.125 | 1.107 | 0.914 | 1.000 | 0.914 |
| <13 | 428 | 0.0990 | 0.0992 (vix) | 0.689 | 0.297 | 0.295 | 0.942 | 0.930 | 0.937 |
| >=25 | 7 | n/a | n/a | n/a | n/a | n/a | n/a | n/a | n/a |

SENSEX: 20 worst misses (largest median error, percent of prior close)

| Date | Part | Error % | VIX | Median | Actual | Outside 95% |
|---|---|---|---|---|---|---|
| 2024-06-04 | low | -7.65 | 20.9 | 76087.5 | 70234.4 | low, close |
| 2025-04-07 | open | -5.35 | 13.8 | 75482.5 | 71449.9 | open, high, low, close |
| 2026-02-03 | high | +4.72 | 13.9 | 82013.7 | 85871.7 | open, high, low, close |
| 2026-04-08 | low | +3.85 | 24.7 | 74166.0 | 77042.1 | open, low, close |
| 2025-05-12 | close | +3.49 | 21.6 | 79658.5 | 82429.9 | none |
| 2026-03-02 | open | -3.48 | 13.7 | 81372.4 | 78543.7 | open, high, low |
| 2024-06-03 | open | +3.36 | 24.6 | 74099.6 | 76583.3 | open, low, close |
| 2026-03-19 | close | -3.31 | 18.7 | 76744.1 | 74207.2 | open, high, low, close |
| 2024-08-05 | open | -3.11 | 14.3 | 81110.1 | 78588.2 | open, high, low, close |
| 2024-06-05 | close | +2.95 | 26.8 | 72256.0 | 74382.2 | none |
| 2026-03-09 | low | -2.68 | 19.9 | 78543.2 | 76424.6 | high |
| 2026-11-05 | close | +2.63 | 15.2 | 77277.7 | 79310.0 | open, high, low, close |
| 2026-03-23 | close | -2.59 | 22.8 | 74630.4 | 72696.4 | none |
| 2024-11-22 | close | +2.45 | 16.0 | 77230.2 | 79117.1 | high, close |
| 2026-03-27 | close | -2.40 | 24.6 | 75387.8 | 73583.2 | none |
| 2026-03-30 | close | -2.38 | 26.8 | 73696.1 | 71947.6 | none |
| 2026-03-04 | open | -2.34 | 17.1 | 80405.9 | 78528.8 | none |
| 2026-04-13 | open | -2.33 | 18.9 | 77741.1 | 75937.2 | none |
| 2024-01-17 | close | -2.29 | 13.6 | 73179.0 | 71500.8 | open, high, low, close |
| 2026-06-12 | close | +2.26 | 15.6 | 73858.3 | 75527.9 | open, high, low, close |


## 8. The whole decade (Dec 2016 – Nov 2026) and how sure we can be

Over all 2,462 scored sessions per index (design period plus holdout; the design period was used
to choose the spec, so only the holdout is an unbiased test):

| Index | Price pinball vs best baseline | Range pinball vs VIX/sqrt(252) | Range QLIKE vs VIX/sqrt(252) | Brier skill: break high / break low / close up | 95% coverage O / H / L / C / range |
| --- | --- | --- | --- | --- | --- |
| NIFTY | −0.5% (−1.2% to +0.2%), p = 0.18 vs ATR | −2.9% (−5.4% to −0.8%), p = 0.02 | −6.1% (−9.8% to −2.6%), p = 0.002 | +26.2% / +19.6% / −0.3% | 94.9 / 95.2 / 95.3 / 95.1 / 94.8% |
| SENSEX | −0.7% (−1.4% to −0.0%), p = 0.06 vs ATR | −3.8% (−6.7% to −1.4%), p = 0.01 | −7.6% (−11.7% to −3.4%), p = 0.002 | +27.8% / +19.1% / −0.3% | 95.0 / 95.2 / 95.0 / 95.2 / 94.9% |

Uncertainty, in order of importance:

* **The holdout is one stretch of markets.** 2023–2026 was mostly calm (India VIX below 16 on
  83% of holdout sessions, above 25 on 7). Wingspan's range advantage was largest in the design
  period, which contains 2020's crash and 2022's selling; whether it reappears in the next
  high-volatility spell is not something four calm-ish years can settle.
* **Sessions are not independent.** Volatility clusters, so losses on neighbouring days move
  together. The DM tests use a Newey-West variance (6 lags for 960 sessions) and the intervals
  resample 20-session blocks; both are wider than naive i.i.d. figures, and still only
  approximations.
* **The two indices are nearly one experiment.** NIFTY and SENSEX moved together almost every
  day, so agreement between them adds little independent evidence.
* **Selection on the design period.** Eleven variants were compared on 2016–2022. The chosen one
  differs from the base by a negligible margin, so selection bias in the design figures is
  small, but the design-period numbers above are still in-sample for the choice.
* **Data.** Exclusions all fall before Dec 2016, so they do not touch scored sessions, but every
  value is from a 2026 snapshot (section 9).

Means of the realized quantities give a sense of scale for the MAE figures: in the holdout the
median-forecast error of NIFTY's close averaged 135 points (0.59% of the prior close), no
better than "no change" (135 points), while the range forecast missed by 69 points (0.30%) on
average against 70–91 points for the baselines.

## 9. Limitations

1. **Data vintage.** Point-in-time vintages were not available; every value is as retrieved on
   1 December 2026. Index values are rarely revised, but which days counted as disputed was
   decided with sources seen in 2026, not with what was known on each day.
2. **SENSEX has no official second source here.** BSE's index archive refuses non-browser
   clients from this environment and that refusal was not worked around, so SENSEX is checked
   only against Yahoo, the weakest source (it disagreed on 2008–2009 opens, highs and lows).
3. **India VIX before 2011.** Upstox's series starts on 2009-03-02 and disagrees grossly with
   Yahoo through 2009–2010, so those days are excluded and the VIX-based fits effectively start
   in 2011. Yahoo's 2008 VIX rows are never used (only Yahoo has them).
4. **Special sessions** are flagged from the calendar: every weekend session and a curated list
   of Muhurat dates (each confirmed present and checked for an unusually narrow range). A
   weekday special session missing from the list would be treated as normal; none is known.
5. **Same-agent holdout.** The holdout separation is process discipline plus digest checks and
   a one-time receipt, not an access-control boundary (see section 4).
6. **Dependence and sample size.** Consecutive sessions share volatility regimes, so the
   ~950 holdout sessions per index are far fewer independent observations than they look.
   DM tests use a Newey-West variance and intervals use 20-session blocks, but 2023–2026 is
   still one stretch of market conditions, mostly low-to-moderate VIX. NIFTY and SENSEX move
   together, so the two indices are not independent confirmations of each other.
7. **Strong, calibrated baselines.** Every baseline gets bands from its own trailing
   standardized outcomes. Against textbook versions with fixed multipliers (for example ±1 ATR
   or ±2σ), Wingspan would look better than it does here; that comparison was not the question.
8. **No events, no intraday path.** Scheduled events (budgets, policy meetings, elections) are
   not modelled; the owner's `work/learning/events.json` was not present in this environment, so
   there is no event-day breakdown. Only daily candles are used, so the order of the high and the
   low within a session is unknown.
9. **Conformal recalibration** is marginal per quantity over a rolling window; time series are
   not exchangeable, so its coverage is empirical, not guaranteed. Adaptive conformal inference
   was not tried.
10. **Nothing was traded.** No costs, slippage or execution are involved, and none of these
    forecasts is a trading signal.

## 10. Reproduce

From the repository root (Windows: `.venv\Scripts\python.exe`; the environment must allow
`api.upstox.com`, `nsearchives.nseindia.com`/`archives.nseindia.com` and Yahoo's chart host).
Everything is written under `work/wingspan/`, which is gitignored.

```bash
.venv/bin/python -I scripts/wingspan-fetch.py --directory work/wingspan/raw --last 2026-11-30
.venv/bin/python -I scripts/wingspan-build-dataset.py
.venv/bin/python -I scripts/wingspan-study.py design --name library-500 --set library_size=500
.venv/bin/python -I scripts/wingspan-study.py freeze --trial 1
.venv/bin/python -I scripts/wingspan-study.py holdout
.venv/bin/python -I scripts/wingspan-study.py next
.venv/bin/python -I scripts/wingspan-report.py > work/wingspan/tables.md
```

Re-fetching later gives a different snapshot, so artifact digests (and possibly a few
statuses) will differ from section 6; the frozen study above can only be re-checked against the
original private files. `next` prints a simulated forecast for the session after the latest
data and is refused until the holdout has run.
