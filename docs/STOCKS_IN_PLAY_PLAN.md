# Stocks in Play: a separate, versioned ORB candidate (`orb-sip-v1`)

Status: **proposal for approval, planning only** (2026-10-18). Nothing here is implemented or
run. Strategy A, the canonical runs (8, 9), the frozen datasets and the M8 holdout are untouched.

## 1. What the existing research actually says

| Source | Rules as published or replicated | What we can take, what we cannot |
|---|---|---|
| [Zarattini, Barbon, Aziz 2024, SSRN 4729284](https://abarbon.com/papers/a-profitable-day-trading-strategy-for-the-u-s-equity-market) (working paper) | 5-minute ORB on about 7,000 US stocks, 2016–2023. "Stocks in Play" = unusually high opening activity. Top-20 portfolio: Sharpe 2.81, alpha 36%. Unfiltered ORB on all stocks: weak (about 3% a year per one review). | The *selection* effect is the claim worth testing. No out-of-sample test is reported, the authors are practitioner-affiliated, costs are disputed, and it trades long **and** short. Not peer-reviewed. |
| [QuantConnect replication](https://www.quantconnect.com/research/18444/opening-range-breakout-for-stocks-in-play/) (open code) | Universe: 1,000 most liquid US equities above $5 with 14-day ATR above $0.50. At 09:35, relative volume = first-5-minute volume ÷ its 14-day average for the same window; keep RVOL > 1, take the top 20. Long if the 09:30 bar closed above its open (stop-market buy at the range high), short if below. Stop = entry ∓ k × ATR14 (k not stated). Risk 1% per position, equal-weight cap 1/20. Exit at stop or the close. Sharpe 2.40 for 2016 only; 17 of 25 parameter combinations beat SPY's Sharpe. | A precise, reproducible ranking rule. **Zero fees and slippage, one year of data, no survivorship control.** The Sharpe figures are not evidence about net results. |
| [Zarattini, Aziz, "Can Day Trading Really Be Profitable?" (SSRN 4416622)](https://papers.ssrn.com/abstract=4416622) + an [independent CFD replication](https://www.mql5.com/en/blogs/post/776235) | 5-minute ORB on QQQ, 2016–2023; net of commissions only. The replication reproduced the gross result and found nothing distinguishable from zero after spread and slippage, four of five markets negative. | The breakout rule itself does not survive realistic costs on an index. Any value must come from selection. |
| Our own screen ([ANALYST_FRAMEWORK.md](ANALYST_FRAMEWORK.md) Part III) | On run 9's 14,283 signals, a two-bar opening RVOL (F1) was null in the screening half and +0.053R (p 0.036) in the confirmation half; gross R +0.043R. | Suggestive sign, not supported. **This data has now been looked at once with a related feature**, so a new test on it is screening evidence with some optimism built in. |

Base rates from the literature still apply: fewer than 1% of day traders earn net positive
returns persistently; intraday predictability is "rare and inconsistent" at minute horizons.

## 2. The candidate: selection as a gate on the unchanged ORB (S1)

**Goal.** Test exactly one thing: *does selecting the day's most unusually active names improve
the quality of ORB trades*, holding every other rule identical to Strategy A.

**Mechanism.** S1 is **Strategy A plus a deterministic pre-signal gate**, implemented through
the existing `SignalGate` hook (the M4 gate interface; `gate=None` is still byte-identical to
A). At **09:35 ET**, from the 09:30 bar alone:

- `rvol_open = volume(09:30 bar) ÷ mean(volume(09:30 bar) over the prior 14 sessions)`, same
  integrity segment, at least 10 of 14 present; else the symbol is ineligible that day.
- Rank the 200 members; the gate is PASS for the **top N = 20** with `rvol_open > 1`, REJECT
  otherwise. No other input.

Everything else is A's: triggers, 15-second quote freshness, spread and stop checks, next-open
fill, stop at ORL − $0.01 within 0.2–3%, breakeven and ATR trail, forced flatten, cost
scenarios, the $3,000 risk engine with 2 positions and 2 entries a day. Long only.

**Why this and not the paper's mechanics first.** The paper's entry (a stop order at the range
high at 09:35) and stop (k × ATR14) are a different strategy. Changing selection *and*
mechanics at once would make it impossible to attribute any difference. S2 (paper mechanics,
long only, then long/short) is a later, separately versioned candidate, only if S1 shows a
selection effect.

**Point-in-time.** The 09:30 bar is complete at 09:35; A's earliest signal is 09:40. The
14-session average uses completed prior sessions. The gate is computed by code, stored per
symbol-day with its inputs, and `max_source_ts ≤ 09:35 ET` is asserted. Live parity: on the
Basic plan the 09:30 SIP bar is visible at 09:45, not 09:35 (15-minute delay); IEX volume is a
small share of consolidated volume. **S1 is therefore a research candidate; live use needs
real-time SIP (paid plan).** That constraint is stated in every report.

**Versioning.** `orb-sip-v1` = A's `BacktestConfig` (per fold, as run 9 selected) + a
`SelectionConfig {method: open_rvol_1bar, lookback: 14, min_present: 10, top_n: 20, min_rvol:
1.0}`. Its hash goes into the run row (`kind = gated`, already supported) with
`reference_run_id = 9`. The run is labelled `development evidence; data reused once by
features-test-v1`.

## 3. How we test "better trades", not "fewer trades"

All arms see the **same ORB signals** (run 9's out-of-sample ledger); S1's trades are an exact
subset of A's. Predeclared contrasts, baseline costs primary, optimistic and conservative
alongside, **gross and net R both reported**:

| Arm | Definition | Role |
|---|---|---|
| A | all signals | baseline |
| **S1** | signals of the top-20 in-play names | candidate |
| R-match | per session, the same number of symbols as S1 kept, chosen at random among that day's triggering symbols (5,000 draws) | "fewer trades" control |
| L-match | per session, the same number of symbols kept, the most liquid by 20-day dollar volume | a non-random, non-informative selection |
| Flat | no trades | stand-aside |

**Metrics.**
1. **Kept vs vetoed mean R** (S1 trades vs the rest of A's), session-block bootstrap CI.
2. **R per available A-signal**, S1 vs R-match and L-match: credits nothing for dropping trades.
3. **Gross R** on the same contrasts: if the effect is only in net R, it is cost mechanics
   again, not selection.
4. **Portfolio**: S1 vs A with the identical $3,000 engine (freed capacity lets S1 take later
   signals A skipped), reported descriptively (about 2 trades a day).
5. **Trade count and days active**: S1's signals per session, and how often fewer than 2
   candidates exist.

**Statistics.** Folds 1–3 screening, folds 4–6 confirmation, one-sided in the predeclared
direction, Holm across the three primary contrasts (S1 vs vetoed, S1 vs R-match, S1 vs
L-match) on net R; the same on gross R as a required replication. "Supported" needs all three
in screening, confirmation with the same sign, and the gross-R version non-negative.

**Sensitivity, declared and not selected.** N = 10 and N = 40, and the two-bar RVOL (F1), are
reported in a sensitivity table; the primary result is N = 20 one-bar, whatever the table says.

**Effect sizes to expect.** The honest prior from our screen is a few hundredths of R. For
+0.05R to be detectable in the confirmation half at S1's trade count (estimated 1,000–2,500
signals; the dry run measures it) the design is marginal; the result will be reported with its
CI either way.

**The decisive test is prospective.** Because run 9's data has been used once, a positive
development result is a screen, not proof. The free follow-up is shadow logging of S1 and A
from the next session onward (bars only; no API spend). The holdout stays reserved for M8.

## 4. Safeguards

- **No outcome-driven optimization.** N, the lookback, the minimum RVOL and the ranking bar are
  fixed from the paper before any outcome is computed, and the sensitivity table is reported
  whole.
- **Freeze and hash** the selection code and this protocol before the run; the run row records
  the code hash, the source state, `reference_run_id`, and the reference results hash
  `e61be0cf…`; it asserts that recomputed A equals run 9 (the gated evaluation already does
  this).
- **A unchanged.** The gate hook with `gate=None` reproduces `64fbc25f…` / `e61be0cf…`
  (verified today). A's config, risk parameters and canonical data are not edited.
- **Holdout.** Every bar read goes through the holdout-guarded access; 2026-04-16 onward is
  refused.
- **Point-in-time.** Future-mutation unit test for the selection gate; `max_source_ts`
  asserted; integrity segments respected (FIG, GRML, CTVA).
- **Costs.** All three scenarios, date-versioned fees, decision-time spreads; the executable
  caveats (quote drift, delayed entry) from Part III apply unchanged because S1's decisions are
  at A's times.
- **Survivorship** is stated: the universe is as of 2026-10-15.

## 5. The AI Opportunity Analyst as the second layer

Unchanged in concept (ANALYST_FRAMEWORK.md R3), now scoped to S1's candidates:

- **Input:** the typed dossier (observed facts, computed indicators, validated forecasts only,
  cited research, optional normalized candles) for each S1 signal.
- **Cheaper and more focused:** about 20 symbols a day instead of 200 for the pre-market pass
  (about $0.40 a day), and only S1's signals at decision time.
- **Decision:** structured assessment → predeclared policy → gate; the risk engine and broker
  path never touch the AI. Model-agnostic schema for a later independent OpenAI analyst.
- **Latency rule:** shadow mode analyses with data ≤ T; for anything executable, the decision
  time is T + measured latency with a hard timeout, and performance is reported both offline
  and executable (Part III numbers).

## 6. Testing AI's incremental value on the stronger base

Prerequisite: S1 supported in §3, then running prospectively. Then, on **S1's signals only**:

| Arm | Information | Decision maker |
|---|---|---|
| S1 | — | ORB + selection |
| S1 + D2 | F1–F8, setup, costs, news indicators | walk-forward gradient boosting (fixed params) |
| S1 + N-AI | news and filings only | AI analyst |
| S1 + E | full dossier | AI analyst |
| S1 + E+C | dossier + normalized candles | AI analyst |

Controls: retention-matched random per arm, Flat. Core contrasts: E vs D2, E vs N-AI, E+C vs E,
D2 vs S1; Holm-corrected. Metrics as before (R per available signal, kept vs vetoed, calibration
by assessment category, stability, validity, cost per decision, executable vs offline).

**Power.** S1 produces far fewer signals than A (estimated 10–15 a day). From the observed
variance, detecting +0.10R kept-vs-vetoed needs about 1,500–2,000 signals, that is 4–8 months
of prospective shadow; +0.05R needs a year or more. Cost at that scale: about $0.02 per call ×
(S1 signals + pre-market symbols) ≈ $1–2 a day for the full AI arm set. The experiment is
designed to run continuously and be read at predeclared checkpoints (every 500 signals), not
once.

## 7. The memory problem, before any further large processing

**Diagnosis (measured today).** 15.6 GB RAM; committed memory 58.5 GB of a 65.2 GB commit
limit while none of our jobs ran; 0.3–0.6 GB free; 2.4 GB in memory compression. The failures
were DuckDB `ArrowBuffer` allocations of 8 MB and OpenBLAS allocations, that is, the system
could not grant small allocations. Three of today's jobs died this way and had to be resumed,
and one unit test failed once. Our processes were never the largest consumers (max about
0.5 GB), but each DuckDB connection assumes it may use 80% of RAM and we ran several processes
at once.

**Proposed fixes (approval requested; items 2–3 touch shared, non-trading code):**
1. **Serial job discipline.** One heavy job at a time, enforced by a lock file in
   `data/research/` that the CLIs acquire; a second job refuses to start instead of competing.
2. **Bounded DuckDB in the bar store.** `SET memory_limit`, `SET threads` and
   `preserve_insertion_order = false` on every connection, from settings (default 1 GB, 2
   threads). This changes resource use, not results; a byte-identical rerun of runs 8/9 proves
   it.
3. **Streaming reads for whole-universe passes.** `collect_days` and the feature engine
   already process one symbol at a time; the pre-market ingestion will write per symbol-year
   with a bounded merge instead of concatenating whole years in memory.
4. **Host-level:** the commit charge is dominated by other applications; while jobs run, the
   machine needs several GB of headroom (closing browser tabs or editors, or a larger page
   file). I can only report this, not change it.

## 8. Steps and gates

| Step | Content | Cost | Gate |
|---|---|---|---|
| 0 | Memory fixes 1–3, verified by byte-identical reruns of runs 8 and 9 | $0 | Your approval |
| 1 | `SelectionConfig`, the 09:35 selection gate, PIT tests, freeze + hash this protocol | $0 | Tests |
| 2 | Dry run: selection counts per session, S1 signal counts, no outcomes | $0 | Report |
| 3 | The §3 evaluation on run 9's windows (screening/confirmation), full report | $0 | **Your review** |
| 4 | If supported: prospective shadow of A and S1 (bars only) | $0 | Your approval |
| 5 | If S1 holds prospectively: AI second layer per §6 | about $1–2/day | Your approval |

Not in scope now: S2 (paper mechanics, long/short), Kronos, any paid call, any commit.

## Outcome (2026-10-18)

The frozen test (`sip-test-v1`) returned **`not_supported`**: a +0.06R kept-vs-vetoed effect in
the screening half that did not replicate in the confirmation half, with the liquidity-matched
control not beaten after Holm. Full table in [SIP_TEST_V1.md](SIP_TEST_V1.md). The portfolio
with selection was modestly less negative than A (baseline −0.140R vs −0.161R per trade) but
remains a losing strategy. Step 4 (prospective shadow) is therefore optional and makes no
claim; step 5 (the AI layer on S1) is not justified by S1 alone.
