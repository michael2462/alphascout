# features-test-v1: predeclared zero-LLM screen (frozen protocol)

Status: **frozen before any outcome-conditioned statistic was computed.** The code that
implements this protocol is `backend/app/features/` and its SHA-256 is recorded below; the
screen report (`data/research/features/features-test-v1_run9.json`) records the same hash, so
a reader can verify that the code which produced the results is the code that was frozen.

**Freeze log**
- 2026-10-18: protocol frozen. Code hash: `4cc30d75ff39bb6c86a70c17640b7c76015a35d5c8b4844879ebd266af85072f`.
- 2026-10-18 (before any feature row or outcome statistic was computed): `sectors-v1` amended
  after inspecting the SIC codes alone (NFLX 7841 → XLC; agriculture, cement, electrical
  equipment and building services → XLB/XLI). New code hash: `f7e8417183346fa7db8a35e7d42ff36dad88207ddd3e6121288778c868389c21`.
- 2026-10-18 (still before any feature row existed): the first build aborted on its own
  coverage check (news windows were required from 30 days before the bar warm-up instead of
  30 days before the first signal). The lower bound now derives from the first signal session.
  No hypothesis, feature definition or statistic changed. New code hash: `9af2ff4c52810c1197247e6739c8a2da1a08fa1c63585649357bccc4aee71ad0`.

## Question

Do deterministic, point-in-time context features separate good from bad canonical ORB
signals, after costs? This is step 2 of the Analyst Framework: a screen that costs nothing and
uses no LLM. It gives priors for the AI experiment and builds the deterministic comparators
(D1 rule, D2 model).

## Data

- **Signals:** the out-of-sample ledger of the canonical walk-forward run 9 (results hash
  `e61be0cf…`): 14,283 symbol-day entries, fold-selected configs, baseline costs. These are
  Strategy A's trades. A is unchanged; the holdout (2026-04-16 →) is never read.
- **Screening half:** folds 1–3 (2025-04-16 → 2025-10-15). **Confirmation half:** folds 4–6
  (2025-10-16 → 2026-04-15).
- **Outcomes:** net R (baseline costs; primary) and gross R (reported alongside).
- **Features (`features-v1`):** F1–F8 as defined in `backend/app/features/compute.py`. Every
  row records `max_source_ts`; writing the table fails if any row used data after its
  decision time.

## Hypotheses (direction fixed in advance)

| # | Hypothesis | Family |
|---|---|---|
| H1 | Higher opening relative volume (F1, top vs bottom tercile) → higher net R | H1–H6 |
| H2 | Lower ex-ante cost-to-risk (F3, bottom vs top tercile) → higher net R | H1–H6 |
| H3 | Among no-news signals, a top-tercile gap in ATR units (F2) → lower net R | H1–H6 |
| H4 | Fresh symbol news or a results 8-K within 24 h (F6) → higher net R | H1–H6 |
| H5 | SPY up from the prior close to the decision (F4) → higher net R | H1–H6 |
| H6 | Equal-weight sign score of H1, H3, H4, H5: score ≥ +1 vs ≤ −1 → higher net R | H1–H6 |
| H7 | Among fresh-news signals, novel news (F7) → higher net R | exploratory |

## Procedure

1. Tercile cut-points for F1, F3 and F2-among-no-news are computed on the **screening half
   only** and reused unchanged in confirmation.
2. Statistic per hypothesis: difference in mean R between the favorable and unfavorable
   groups; **session-block bootstrap** (10,000 draws, seed 20261018; sessions resampled with
   replacement using per-session sufficient statistics); one-sided p in the predeclared
   direction; 95% percentile CI.
3. **Holm correction** across H1–H6 on screening p-values. H7 is reported as exploratory.
4. **Supported** = Holm-adjusted screening p < 0.05 **and** confirmation one-sided p < 0.05
   with the same sign. Also reported: "screen only", "confirm only", "not supported".
5. Each hypothesis is also read as a filter, "drop the unfavorable group": **R per available
   signal**, retention, and a retention-matched random filter (same number kept per session,
   5,000 draws). Fewer trades is never mistaken for better trades.
6. **D2 comparator:** `HistGradientBoostingClassifier` with fixed hyper-parameters
   (`max_iter=200, learning_rate=0.05, max_depth=3, min_samples_leaf=50,
   l2_regularization=1.0`), target net R > 0, features F1–F7 plus minutes since open.
   Trained **strictly walk-forward**: for fold k, on folds < k only (rolling origin, k = 2…6);
   and separately on folds 1–3 for folds 4–6. Keep rule: predicted probability ≥ the 30th
   percentile of the model's own training-set predictions. No tuning, no refit on test data.
7. Everything is reported. No feature is added, re-binned or re-run after seeing results.

## Guards against selection bias

- Few hypotheses, each from the literature (see `ANALYST_FRAMEWORK.md` §3), Holm-corrected.
- Split-sample replication inside the data, then prospective confirmation for anything that
  survives. The run-9 window already informed Strategy A's reporting, so this screen is
  **screening evidence, not final proof**.
- Point-in-time: `max_source_ts ≤ decision_at` on every row; a future-mutation unit test
  (changing all data after T must not change any feature); the edited-after rule for news; the
  verified EDGAR acceptance rule; integrity segments and the holdout guard on every bar read.
- The features table is outcome-free by construction; outcomes are carried as columns and
  touched only by `screen.py`.

## Interpretation rules (written before results)

- If nothing is supported: deterministic context does not separate outcomes on this data.
  LLM spend gets a lower priority, but is not ruled out (a richer interpretation may still
  work); any LLM test must target what the screen cannot capture, prospectively.
- If H1/H2/H5 are supported but not H4/H7: prioritise the deterministic arm; the AI's role
  is risk annotation.
- If H4/H7 are supported: a news-interpretation analyst has a measurable target.
- D2 beating the D1 rule (R per available signal) is expected if interactions matter; D2 is
  the bar the AI arm must clear later.

## Result (2026-10-18)

Run with code hash `9af2ff4c…` on features sha256 `bdce62a4…`. Summary and interpretation are
in [ANALYST_FRAMEWORK.md](ANALYST_FRAMEWORK.md) Part III; the full report is
`data/research/features/features-test-v1_run9.json`. Verdicts (net R): H2 supported (cost
mechanics only, no gross-R effect); H1 and H6 confirm-only; H3, H4, H5, H7 not supported; D2
no separation.
