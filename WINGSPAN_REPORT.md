# Wingspan — next-session NIFTY 50 and SENSEX forecasts (research report)

**Status:** personal research only. Every number below is from **simulated** forecasts scored
against history. Nothing here is investment advice or a promise about future accuracy, and
nothing in Wingspan feeds paper or live trading, strategy ranking or risk limits (a test fails
if any app or trading/ranking/risk module imports `packages.forecasting`).

<!-- RESULTS-SUMMARY -->

## 1. What was built

| Piece | Where | What it does |
| --- | --- | --- |
| Day parts and HAR pieces | `packages/forecasting/volatility.py` (extended) | Splits a session into overnight gap `ln(O/prevC)`, up-move `ln(H/O)`, down-move `ln(O/L)` and return `ln(C/O)`; HAR rows with 1/5/22-session means, India VIX, weekday and holiday-gap terms; running normal equations so daily refits are cheap; EWMA update. |
| Forecast engine | `packages/forecasting/wingspan.py` | Point-in-time walk-forward loop: HAR per part refit daily on earlier sessions only; ~1,000 historical day shapes standardized by the forecasts made for them at the time, rescaled into coherent OHLC scenarios; medians and 50/80/95% bands with conformal recalibration; P(close up), P(break prior high/low), expected range; the five baselines in the same loop. |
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

fitted by least squares on earlier sessions only and refit every session. The last ~1,000
regular sessions, each divided part by part by the forecasts that were issued for it at the
time, are multiplied by tomorrow's forecasts. Gap and return keep their sign, then the up and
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
  (2009-12-07 to 2009-12-11 and eight sessions in April–May 2013). 295 of the 300 disputed dates are 2009–2010, where Upstox and Yahoo closes disagree
  grossly (Yahoo's 2009 highs reach 54–70 while closes are near 38). Upstox also had three dates
  with two different bars (2015-06-29, 2015-07-02, 2015-08-10; the archive supplied all three)
  and 106 bars stamped at odd times in 2015, accepted only where the archive confirmed them. One
  Upstox VIX low of 2.30 on 2016-02-25 is a bad print, harmless because only closes are used
  (the close matches the archive). Two 2021 archive rows give only a VIX close; they were
  refused as rows and Yahoo checked those days.
* **Calendars agree**: NIFTY and SENSEX have identical session dates; every India VIX date is a
  NIFTY session date.
* **Muhurat sessions**: all 19 listed dates (2008–2026) are present in the candles; their
  ranges are mostly 0.2–0.9× the median of the 20 sessions before (2017 and the 2008 NIFTY session
  reach about 1.1–1.3× because the surrounding weeks were unusually quiet or wild). Upstox's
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

## 7. Holdout results

Pending: this section is filled in after the single holdout run, which happens only after this
frozen state is committed and pushed.

<!-- HOLDOUT -->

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
