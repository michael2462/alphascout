# sip-test-v1: Stocks in Play selection, frozen protocol

Status: **frozen before any S1 outcome was computed.** Implementation:
`backend/app/strategies/selection.py` (the rule), `backend/app/experiments/sip.py` (the study),
on the unchanged engine gate hook (`backend/app/backtest/engine.py`,
`backend/app/strategies/research_gate.py`). The hash below covers those four files and is
recorded in every output manifest.

**Freeze log**
- 2026-10-18: protocol frozen. Protocol hash: `b6484dbf3869fad18cd5eebff7f633d73726e4bb235f0a1989930ab9a978da1e`.
- 2026-10-18, commit 5fa0b32, after the first evaluation attempt aborted in the portfolio step
  (the S1 portfolio reaches signals Strategy A never quoted; the offline quote cache missed one
  snapshot) and before any S1 result was written or read: `sip.py` gained `--online-quotes`
  (free Alpaca quote reads into the insert-only cache) and writes the ledger report before
  the portfolio block. No contrast, parameter or statistic changed. Protocol hash of that
  state: `11424d96446a0b799b4ca7deafd16d1bd35625ce764fdf68046588c91a627233`.
- 2026-10-18, disclosure and correction. The build wrote all four selection variants into one
  directory (the path used only the shared config name), so the last variant written (two-bar
  opening volume, top 20) overwrote the others, and the evaluation that followed computed
  every block, including the one labelled primary, on that two-bar table. **Those numbers were
  read before the error was found.** They are kept at
  `data/research/sip/orb-sip-v1_run9_superseded_mixed_variants/` for the record and are not
  the primary result. The one-bar/top-20 primary result has not been computed or seen. Fix:
  one directory per variant (method, top_n and config hash in the path); imports re-sorted.
  No contrast, parameter or statistic changed. New protocol hash: `d02d2caced95e40b8c99c2f6126e44832103854629cb3d36b8d2a6da34a820b0`.

## Labels that apply to every result

1. **Preliminary development evidence.** The data (run 9's out-of-sample ledger, results hash
   `e61be0cf…`) was examined once before by `features-test-v1`, which included a related
   two-bar opening-volume feature. A positive result here is therefore a screen with some
   optimism built in, not a confirmation. Confirmation is prospective.
2. **Retrospective reconstruction, not an executable live signal.** On the Alpaca Basic plan
   the 09:30 SIP bar is visible at about 09:45, and IEX volume is a small fraction of
   consolidated volume. A 09:35 decision on consolidated volume is not executable live on the
   current feed; it requires real-time SIP (paid plan). Shadow logging on Basic would be
   delayed reconstruction and is labelled as such.

## The candidate (S1, `orb-sip-v1`)

Strategy A with one deterministic gate, decided at 09:35 ET from the 09:30 bar alone:

- `rvol = volume(09:30 bar) ÷ mean(volume(09:30 bar) over the prior 14 sessions)`, same
  integrity segment, at least 10 of the 14 present; otherwise ineligible that day.
- Among the 200 frozen `m2-dev` members, the **top 20** by `rvol` with `rvol > 1` are PASS;
  all others REJECT. Ties break by symbol.
- Everything else is Strategy A's, per fold as run 9 selected it: triggers, quote freshness,
  spread and stop checks, next-open fill, stop, trailing, forced flatten, cost scenarios and
  the $3,000 risk engine. Long only. No parameter of A changes.

`SelectionConfig {method: open_rvol_1bar, lookback_sessions: 14, min_present: 10, top_n: 20,
min_rvol: 1.0}`; its hash is in the manifest. The selection table stores, per symbol-day, the
09:30 volume, the lookback mean, `rvol`, rank, the selected flag, the 20-day dollar volume
(for the liquidity control) and `max_source_ts` = 09:35 ET; the build fails if any row used
later data. A unit test proves that mutating every bar after 09:35 ET changes no selection.

## Contrasts (frozen)

Signals: run 9's out-of-sample ledger entries (one per symbol-day). **Screening** folds 1–3,
**confirmation** folds 4–6. Primary outcome net R at baseline costs; gross R reported for every
contrast as the required replication; optimistic and conservative scenarios in the portfolio
block.

| # | Contrast | Statistic | Direction |
|---|---|---|---|
| C1 | S1 trades vs the rest of A's | difference in mean R, session-block bootstrap (10,000 draws, seed 20261019) | S1 higher |
| C2 | S1 vs a **session-matched random selection**: per session the same number of symbols kept, drawn at random from that day's A entries (5,000 draws) | R per available A-signal; p = share of random draws at or above S1 | S1 higher |
| C3 | S1 vs a **liquidity-matched selection**: per session the same number kept, the most liquid by 20-day dollar volume | paired per-session difference in R per available signal, session-block bootstrap | S1 higher |

Also reported: retention, kept per session (mean, p10, p50, p90, sessions with fewer than 2),
kept mean vs all, R per available signal vs the **uniform-drop** baseline
(`mean(A) × retention`), and the $3,000 portfolio for A and S1 under all three cost scenarios,
with recomputed A asserted equal to run 9.

**Verdict rule.** `supported` requires Holm-adjusted p < 0.05 for C1, C2 and C3 in screening,
p < 0.05 for all three in confirmation, and a non-negative gross-R C1 in both halves. Otherwise
`screen_only`, `confirm_only` or `not_supported`. "Fewer trades" alone cannot pass: C2 and C3
are matched on count.

**Sensitivity, reported whole and never selected:** `top_n = 10`, `top_n = 40`, and the
two-bar opening volume (`open_rvol_2bar`), each with the same contrasts. The primary result is
N = 20, one bar, whatever the table says.

## Safeguards

- No outcome is read before this document and the code are hashed; no parameter is changed
  afterwards; every number is reported.
- Strategy A is unchanged (`gate=None` reproduces `64fbc25f…` and `e61be0cf…`); canonical
  runs are immutable; the holdout (2026-04-16 onward) is refused by the data access layer.
- Point-in-time: `max_source_ts` assertion, future-mutation test, integrity segments.
- Costs: all three scenarios, date-versioned fees, decision-time spreads; the executable
  caveats (quote drift, delayed entry) from the Analyst Framework apply unchanged, since S1's
  decisions happen at A's times.
- Survivorship: the universe is as of 2026-10-15; stated in every report.
- Memory: the study runs under the heavy-job lock, one symbol in memory at a time for the
  selection pass, with bounded DuckDB connections.

## Interpretation rules (written before results)

- `supported` → S1 becomes a versioned research candidate for **prospective** evaluation
  (shadow, bars only), still labelled by the data-plan caveat; the AI analyst's next test
  would run on S1's signals.
- `screen_only` or `confirm_only` → report as inconclusive; prospective shadow may still be
  run because it is free, but no claim is made.
- `not_supported` → selection by opening volume does not improve ORB trade quality on this
  data; the paper's mechanics (S2) are not pursued on that basis alone.
