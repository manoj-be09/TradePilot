# Wingspan v2 — daily use, event calendar, v2 challenger, GIFT Nifty, forward test

**Simulated statistical estimate for research. Not investment advice.** Every number here
comes from simulated forecasts scored against history. Nothing in Wingspan feeds paper or live
trading, strategy ranking, sizing or risk limits: only the nightly job and one read-only owner
route may import it (`tests/unit/test_wingspan_boundary.py`). No market data, archives or
issued forecasts are committed; they stay under `work/` or in the local database.

## Results in brief

* **Daily use (Step 1): done.** `scripts/wingspan-forecast.py` prints the next session's
  frozen-v1 bands for NIFTY 50 and SENSEX after checking that the NSE and BSE session has ended
  and the data is confirmed by a second source; otherwise it abstains with a reason. Forecasts
  go to new append-only tables (migration 0045) with issue time, inputs-as-of, dataset digest,
  spec and code digests. Outcomes and scores are attached later as separate records. The
  nightly job issues and scores them after 16:30 IST. An owner-only Home card and
  `GET /analytics/wingspan` show the bands and the forward record.
* **v1 inputs reproduce exactly.** A fresh download rebuilt all eight digest-pinned v1 study
  artifacts (design and holdout: NIFTY, SENSEX, India VIX, sessions) **bit for bit**. v1's
  design-period losses also match the frozen trial 9 (range QLIKE 0.3486 average).
* **Event calendar: 526 verified dates plus 536 expiry days.** It covers 167 FOMC decisions
  (federalreserve.gov), 239 US CPI releases (bls.gov), 120 RBI policy decisions (rbi.org.in)
  and 536 NIFTY expiry days confirmed from NSE's own F&O contract files. Union Budget and
  general-election dates are **excluded**: their official sites refused automated reads or
  served an empty page, so no date could be checked on an official page.
* **v2 (event and expiry terms): not frozen.** Eight logged design runs (budget 10) on
  Dec 2016 – Dec 2022 only. Every variant that changes the range forecast made range QLIKE
  **worse** than v1, by 0.8% to 2.3%, and by 3% to 13% on event and expiry sessions. The run
  with FOMC and CPI terms in the overnight gap only left the range forecast unchanged and moved
  price pinball by less than 0.05%. Under the selection rule declared before trial 1, no v2 was
  frozen, so **no 2023+ number for any v2 was computed**. The likely reason is that India VIX
  already prices scheduled events: once VIX is known, event sessions are only modestly more
  volatile, and the extra effect fitted on 2008–2015 did not carry over.
* **GIFT Nifty: no historical 08:45 source; a live one exists.** Upstox's public candle
  endpoint serves timestamped one-minute GIFT Nifty candles (`GLOBAL_INDEX|SGX NIFTY`) only
  from late March 2025, and daily candles from March 2020. Nothing usable covers 2008–2024, so
  no pre-open model was built or backtested. The nightly job now privately records each
  weekday's 08:45 IST candle so that one can be tested later.
* **Forward test (Step 3): set up.** Each evening frozen v1 is issued (and v2 would be, had it
  frozen), outcomes are attached the next evening, a private weekly scorecard goes to
  `work/wingspan/forward/`, and the card turns "unavailable" when rolling 60-session 80%-band
  coverage leaves 65–92% or the data checks fail. The forward record starts with the first
  evening the owner's nightly job runs. No conclusion before 60 sessions; decision review at 120+.

## 1. Step 1 — Wingspan v1 every day

| Piece | Where | What it does |
| --- | --- | --- |
| Daily pipeline | `packages/forecasting/wingspan_daily.py` | Keeps the private raw store `work/wingspan/daily_raw/` current: the fixed Upstox chunks to 2026-11-30 that reproduce the frozen inputs, one live chunk after that, Yahoo, and new NSE archive days. Reconciles with the v1 policy unchanged, plans the session from Upstox's NSE and BSE hours, checks the data and runs the frozen spec. |
| Frozen v1 | `V1` in the same file | Spec of frozen trial 9 (library 500). Pins v1's calculation digest `b6e2c7f1…`; if the six calculation files ever differ, v1 abstains with `code_changed`. |
| Command | `scripts/wingspan-forecast.py` | Plain-language output: medians and 50/80/95% bands for O/H/L/C, expected range in points and percent, P(break prior high/low), the India VIX implied move for comparison, and P(close up) marked "no reliable edge". `--store` records exactly as the nightly job does. |
| Store | `WingspanForecast`, `WingspanOutcome` (`packages/database/models.py`), `alembic/versions/0045_wingspan_forecasts.py`, `packages/forecasting/wingspan_store.py` | One row per index, target session and model version (unique). Re-issuing returns the stored row unchanged. Triggers refuse UPDATE and DELETE on both tables, in PostgreSQL and SQLite; `init_local_db` installs the same SQLite triggers. |
| Nightly step | `apps/nightly/main.py` (`run_wingspan`) | Runs after 16:30 IST, isolated (an error is logged and the loop goes on). Retries every 30 minutes while the evening's data is unconfirmed; from 22:00 it stores an abstention instead. |
| API and card | `apps/api/wingspan.py`, `apps/web/app/WingspanCard.tsx` | GET only, ADMIN role only (others get 403 and the card renders nothing). Shows tomorrow's bands, probabilities, the VIX comparison, the scorecard with intervals, and recent hits, all under the label. |

**Session and data checks (any failure abstains with the reason shown):** the latest session
must have ended at least 30 minutes ago on both NSE and BSE, and the two exchanges must list
the same sessions. The forecast must be issued before the target session opens. A target with
non-standard hours, Muhurat or a weekend session is a special session. For NIFTY, SENSEX and
India VIX, the latest session must be present, undisputed and confirmed by a second source
(`verified`, `cross_checked`, `minor_difference` or `official_fallback`; Upstox alone is not
enough). A gap or close-to-close move beyond 20% is treated as bad data. Lag windows,
warm-ups and special sessions abstain inside the frozen loop exactly as in the study.

**Scores attached to each outcome** (same definitions as the v1 study): band hits for every
quantity at 50/80/95%, pinball loss in percent of the prior close, range QLIKE, and Brier for
the three probabilities. Each comes for the model, for the calibrated VIX/sqrt(252) baseline
issued with it, and Brier also against trailing climatology. A session whose data stays
disputed gets an `UNAVAILABLE` outcome, never a filled-in one.

**Checked here:** a run at 08:30 IST on 3 December planned the 3 December session from data up
to the 2 December close and issued both indices. Re-issuing created nothing. A direct UPDATE
was refused ("Wingspan records are append-only"). `init_local_db` ran twice on a fresh SQLite
file.

## 2. Step 2 — event calendar

`packages/forecasting/data/wingspan_events.csv` (public dates; committed). Each row has date,
category, name, scheduled or not, when it became known, the basis for that, and the official
source URL.

| Category | Dates | Of which unscheduled | In the design window (Dec 2016 – Dec 2022) | Source checked |
| --- | --- | --- | --- | --- |
| US FOMC decision | 167 (2008-01-22 to 2027-11-17) | 8 | 52 | Federal Reserve meeting pages, 2008–2020 by year and the calendars page for 2021–2027 (2027 dates are tentative; the page says each is confirmed at the meeting before it) |
| US CPI release | 239 (2008-01-16 to 2027-12-10) | 0 | 73 | BLS archive of CPI releases (dates from the release file names) and the BLS 2026/2027 schedules |
| RBI policy decision | 120 (2008-01-29 to 2027-02-05) | 5 (2015-01-15, 2015-03-04, 2020-03-27, 2020-05-22, 2022-05-04) | 38 | RBI monetary policy archive, every fiscal year 2007-08 to 2026-27. Each MPC date was checked against the matching minutes title; the one resolution row missing from the archive (2022-06-08) came from those minutes. FY2026-27 dates come from RBI's schedule press release of 23 March 2026 |
| NIFTY expiry | 536 confirmed (222 monthly, 314 weekly; 2008 to 2026-12-01) | — | 73 monthly, 156 weekly | NSE F&O bhavcopies (`packages/forecasting/data/nifty_expiries.json`, dates only, made by `scripts/wingspan-expiries.py`) |

**How dates map to NSE sessions.** An RBI decision (announced during Indian hours) counts for
its own session, or the next one if it fell on a day without a session. An FOMC statement or
CPI release comes out after the NSE close in IST, so it counts for the next session.

**When each became known.** Unscheduled actions are announced on the day, so they never enter
a forecast. Scheduled FOMC and CPI dates are on calendars published ahead of each year; the
pages give no publication date, which is recorded as the basis. RBI MPC dates from FY2020-21
on carry the schedule press-release date. An expiry counts for a forecast only if a contract
file dated before the forecast already listed it.

**Expiry method.** About one F&O bhavcopy per week (970 files, 2008–2026) gave every listed
NIFTY futures and options expiry. Each past expiry was then confirmed in the bhavcopy of that
same day. Thirteen listed dates were never confirmed, because their contracts were moved for
holidays (for example 25 December 2008); they are excluded. Weekly NIFTY expiries start on
2019-02-14. For dates after 2026-12-02 the nightly job keeps a private listing from each
evening's NSE contract file. A later listing replaces an earlier one, so a moved expiry stops
counting.

**Excluded because they could not be verified on an official page (gaps):**
* **Union Budget presentation days 2008–2027**, including the interim budgets of 2009, 2014,
  2019 and 2024 and the July full budgets. indiabudget.gov.in and pib.gov.in answered 403 to
  automated reads. Secondary sources were found but are not official, so none is used.
* **Lok Sabha counting days 2009, 2014, 2019, 2024** and the dates the schedules were
  announced. eci.gov.in and results.eci.gov.in served only an empty shell page. Copies of the
  ECI press notes on state election-office sites were seen in search results, but not read.
  The holdout's worst miss (4 June 2024, counting day) therefore stays outside the calendar.
* **SENSEX expiry days.** BSE's site refuses non-browser clients from here, so there are no
  BSE contract files. v2's expiry terms would have used NIFTY's expiries for both indices.
* **RBI inter-meeting actions before 2015** (for example the 2008 cuts) do not appear in
  RBI's policy archive and are not listed. Being unscheduled, they could not have entered a
  forecast anyway.
* **The October 2025 US CPI** was not published (BLS: "Not published because of 2025 lapse in
  federal government appropriations"); the September 2025 CPI came out on 2025-10-24.

## 3. Step 2 — v2 challenger: design, trials and decision

**Model.** v2 is v1's walk-forward loop line for line (`packages/forecasting/wingspan_v2.py`),
with event columns added to the chosen part regressions. With no columns it reproduces v1
exactly (tested). A negligible ridge (1e-6) on the event columns only lets a not-yet-seen
column, such as weekly expiries before 2019, sit at zero instead of making the fit singular.

**Protocol, declared before trial 1** (written to the private declaration file when the first
trial ran):
* *Selection rule:* lowest mean range QLIKE averaged over NIFTY and SENSEX on Dec 2016 – Dec
  2022. A variant qualifies only if its 15 band coverages are each within 3 points of nominal
  on both indices and its price pinball is at most 0.5% above v1's on either index. **If none
  has lower range QLIKE than v1 on both indices, v2 is not frozen.**
* *Budget:* 10 runs.
* *Inputs:* each design run builds its inputs only up to 2022-12-31.
* *Amendment after trial 5:* the "scaled" form (each indicator multiplied by the India VIX
  daily move) was added after a design-period diagnostic, logged before trials 6 and 7 ran.

**Every run (design period only; change = v2 against frozen v1 on the same ~1,500 sessions
per index; event sessions = the 325 with any event or expiry term)**

| # | Variant | Mean range QLIKE | NIFTY QLIKE change | NIFTY on event sessions | NIFTY price pinball | SENSEX QLIKE change | SENSEX on event sessions | SENSEX price pinball |
|---|---|---|---|---|---|---|---|---|
| — | frozen v1 (reference) | 0.3486 | — | — | — | — | — | — |
| 1 | all terms (RBI, FOMC, CPI, monthly and weekly expiry; all parts) | 0.3549 | +1.8% (p=0.11) | +11.4% | +0.26% | +1.8% (p=0.11) | +9.9% | +0.26% |
| 2 | events only | 0.3514 | +0.8% (p=0.06) | +7.6% | +0.09% | +0.8% (p=0.06) | +7.0% | +0.06% |
| 3 | expiry only | 0.3517 | +0.8% (p=0.36) | +3.2% | +0.14% | +1.0% (p=0.28) | +2.9% | +0.21% |
| 4 | all terms, one pooled expiry column | 0.3515 | +0.8% (p=0.07) | +7.7% | +0.21% | +0.8% (p=0.07) | +7.3% | +0.15% |
| 5 | matched (FOMC/CPI in the gap; RBI/expiry intraday) | 0.3548 | +1.8% (p=0.09) | +11.6% | +0.13% | +1.7% (p=0.11) | +9.9% | +0.10% |
| 6 | scaled all terms | 0.3561 | +2.0% (p=0.14) | +12.6% | +0.29% | +2.3% (p=0.15) | +12.4% | +0.34% |
| 7 | scaled matched | 0.3553 | +1.9% (p=0.19) | +12.2% | +0.12% | +2.0% (p=0.20) | +11.4% | +0.13% |
| 8 | FOMC and CPI in the overnight gap only | 0.3486 | 0.0% (range unchanged) | 0.0% | +0.04% (p=0.42) | 0.0% | 0.0% | +0.02% (p=0.74) |

Every variant kept calibrated bands (80% close coverage 0.800–0.803, 95% close coverage
0.949–0.954), so all were eligible; none beat v1. Positive change means v2's loss is higher.
p is a two-sided Diebold-Mariano test with a Newey-West variance.

**Why it failed (design-period diagnostics, not variants).**
* *Event sessions are only modestly more volatile once India VIX is known* (2010–2022, size
  over the VIX daily move): FOMC nights have about a 28% larger overnight gap; RBI days have
  about a 17% larger high-low range; CPI nights about a 10% larger gap; weekly expiries about
  9% calmer; monthly expiries no different.
* *The fitted RBI effect came from history that did not repeat.* By early 2017 only 45 RBI
  days were in the training rows, and the 2011–2015 ones had large down-moves (for example
  2013-09-20). The fitted term roughly doubled the down-move forecast on 2017–2018 RBI days,
  while the realized range on design-period RBI days was 0.90× what v1 already forecast.
* *Scaling the terms by VIX did not help,* so the problem is not the volatility level but an
  effect that VIX already prices, plus small, non-stationary samples.
* *Gap-only FOMC/CPI terms* raised the gap forecast on FOMC nights by about 30%, but open
  bands did not get measurably better, and the range forecast cannot change.

**Decision.** Under the declared rule, **v2 is not frozen** (`work/wingspan/v2/decision.json`,
8 of 10 runs used). Running more variants would only be searching. Because nothing was
frozen, **no 2023–2026 number was computed for any v2 variant**, indicative or otherwise, and
the 2023–2026 holdout stays untouched by v2 work. v1 against the VIX baseline on the design
period, from the same runs: range QLIKE −8.4% (NIFTY) and −10.6% (SENSEX); price pinball
−0.4% and −0.7%. These are identical to the v1 report. In the v1 holdout the range advantage
shrank to about −2.5% and was not significant.

**What a future v2 must show in the forward test to replace v1** (declared now; applies to
any later frozen challenger, and the freeze tool writes it into the frozen file):
1. At least 120 forward sessions per index, after 2026-11-30.
2. On both indices, every 80% and 95% band passes Kupiec at 5%.
3. Mean range QLIKE lower than v1's, with a two-sided Diebold-Mariano p < 0.05 on the two
   indices' daily loss differences pooled.
4. Mean price pinball no more than 0.5% above v1's.
5. Range QLIKE lower than v1's on scheduled-event and expiry sessions.

Otherwise v1 stays and the challenger keeps running beside it. The code is ready:
`scripts/wingspan-v2-study.py freeze --trial N` writes
`packages/forecasting/data/wingspan_v2_frozen.json`, and from then on the nightly job issues
it automatically, pinned to its code, calendar and expiry digests.

## 4. Step 2 — GIFT Nifty pre-open (about 08:45 IST)

| Need | Finding |
| --- | --- |
| History of a timestamped ~08:45 quote, 2008–2024 (SGX Nifty to July 2023, then GIFT Nifty) | **No free or permitted source found.** Upstox's public candles for `GLOBAL_INDEX\|SGX NIFTY` have one-minute history only from late March 2025 (28 March 2025 returns data; 24 March and earlier return none) and daily candles from 30 March 2020. A daily candle cannot give the 08:45 level. NSE IX historical data is sold through NSE Data & Analytics, which lists NSE IX end-of-day files; the tariff and undertaking are on request (marketdata@nse.co.in), and no intraday GIFT Nifty history product was found. SGX Nifty intraday history would come from SGX or vendors such as ICE, priced on quote. Neither price was obtained. |
| Licence | NSE's and NSE Data & Analytics' terms forbid automated collection and redistribution without written consent, so nseindia.com and NSE IX pages are not scraped. Upstox's API terms page (upstox.com) is outside this environment's allowed hosts and was not read: **the owner should confirm that their Upstox API agreement allows keeping these candles for personal research.** |
| Live daily source | **Yes:** Upstox's candle endpoint with no credential, the same public read v1 already uses. Candles are stamped in IST; the 08:45 candle for 2 December 2026 was available and read. |

**What was built.** Per the brief, no pre-open model was built or backtested.
`packages/forecasting/gift_nifty.py` keeps each weekday's 08:45 candle (or the last one from
08:40), with the receipt time and whether it was caught in the morning or that evening. It
writes to `work/wingspan/gift_nifty/snapshots.jsonl` (private, never committed). The nightly
job tries between 08:46 and 09:10 IST and catches up in the evening if the morning was missed.
About 400 sessions of morning-captured snapshots, roughly a year and a half, would allow a
first honest pre-open study. The minute history since March 2025 exists but was seen after the
fact, so it could serve only as a design period for such a study.

## 5. Step 3 — forward test

* **What runs.** Each evening the nightly job issues frozen v1 for the next session (and v2,
  if a v2 is ever frozen) and attaches the previous session's outcome. Forecasts are
  prospective: each is stored before its session opens and is never edited.
* **Scorecard** (`scorecard()` in `wingspan_store.py`, the Home card, and the weekly private
  file `work/wingspan/forward/scorecard-<year>-W<week>.md`):
  * 80% and 95% coverage over the O/H/L/C band checks, with 95% Wilson intervals;
  * price pinball and range QLIKE against the VIX baseline issued with each forecast, with a
    Diebold-Mariano p once 20 or more sessions are scored;
  * Brier for the three probabilities against the VIX baseline and climatology.
* **Stages.** "No conclusion yet" below 60 scored sessions, "monitoring" from 60 to 119,
  "decision review due" at 120+.
* **How much the forward test can show.** With 80% bands, close coverage over 60 sessions has
  a 95% interval of roughly 68–88%; over 120 sessions, 72–86%; over 250, 75–85%. The test can
  catch broken calibration within a few months. It cannot confirm small edges: v1's 2.5% range
  edge over VIX was not significant even over 960 holdout sessions.
* **Automatic suppression.** The card shows "unavailable" with the reason if the latest
  forecast abstained (data checks failed, unconfirmed or special session, code changed), if
  rolling 60-session 80%-band coverage leaves 65–92%, if no forecast exists, or if the latest
  one is more than five days old (the nightly run is behind).
* **Runbook.** RUNBOOK.md, section "Wingspan research forecasts (owner only)": how it runs, how
  to check it, and what each unavailable reason means.

## 6. Tests and checks

New tests:
* `tests/unit/test_wingspan_daily.py`: session planning, including NSE/BSE disagreement,
  special hours and a target that has already opened; abstention paths; coherence (low ≤
  open, close ≤ high at every level); no lookahead (changing sessions after the latest one
  leaves the forecast unchanged); scoring and Wilson interval against hand-computed values;
  store idempotency; UPDATE/DELETE refused; outcomes attached only once confirmed; retriable
  abstentions held until 22:00; the 0045 migration upgrading and downgrading on SQLite.
* `tests/unit/test_wingspan_v2.py`: v2 without terms equals v1; events reach the right session
  only when known before issue; expiry listings, including moved expiries; the committed
  calendar's sources.
* `tests/unit/test_gift_nifty.py`, and `tests/integration/test_wingspan_route.py`: 401 without
  login, 403 for non-owners, label and "unavailable" shown to the owner.
* `tests/unit/test_wingspan_boundary.py`: now allows exactly the nightly job and the read-only
  route, and checks what they import.

Results on 3 December 2026: pytest 1,221 passed and 13 skipped (the full suite); ruff, mypy and
bandit clean; web lint (tsc) and `pnpm run build` passed. The Home card was type-checked and
built but not yet viewed in a browser against a live API.

## 7. Limitations

* Budget and election days, the largest known event risks, are not in the calendar (see gaps).
* SENSEX's second source is still only Yahoo, and SENSEX expiries are not available.
* There are still no point-in-time data vintages: vendors' later revisions would change
  reconstructed history. The pinned v1 digests reproduced exactly today, which bounds this for
  2008–2026.
* "When it became known" for FOMC and CPI rests on those agencies publishing yearly calendars
  in advance; the pages do not date the publication.
* The forward test starts from zero on the owner's PC. Forecasts for 1–3 December 2026 were
  not stored in the owner's database.
