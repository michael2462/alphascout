# kronos-test-v1: standalone evaluation of Kronos as a research model

> Status: **complete. Verdict `not_supported` (section 10, 2026-10-21).** Protocol `71230615…`,
> code `9516131b…` amended once to `24b2594c…` before any outcome, runner `8b7167b2…`
> (section 4.6). The outcome step ran once; no rule or model setting was changed afterwards.
> No bar after
> 2026-04-15 is read by any step below; the M8 holdout (2026-04-16 → 2026-10-15) stays locked.
> Prepared 2026-10-20 after the user made Kronos the active research track.

This document answers the five questions asked before implementation: feasibility on this
machine, the recommended model and timeframe, a controlled evaluation protocol, runtime and
resource estimates, and the continue/stop criteria. Section 7 sketches how a validated forecast
would reach the AI Opportunity Analyst. Everything that is an estimate is labelled as one; the
Tier 0 probe exists to replace the estimates with measurements before the main run.

---

## 1. What Kronos is, verified from primary sources (2026-10-20)

| Fact | Value | Source |
|---|---|---|
| Model | Decoder-only transformer over tokenized OHLCV K-lines; a two-level tokenizer (s1 10 bits + s2 10 bits, 2^20 vocabulary) and autoregressive decoding, one bar per step with two forward passes (s1 then s2). | [kronos.py](https://raw.githubusercontent.com/shiyu-coder/Kronos/master/model/kronos.py), [Tokenizer-base config](https://huggingface.co/NeoQuasar/Kronos-Tokenizer-base/blob/main/config.json) |
| Public checkpoints | mini 4.1M (ctx 2048, Tokenizer-2k); **small 24.7M (ctx 512, 99 MB)**; base 102.3M (ctx 512, 409 MB). large 499.2M is not released. | [HF small](https://huggingface.co/NeoQuasar/Kronos-small), [HF base](https://huggingface.co/NeoQuasar/Kronos-base/tree/main) |
| Sizes (paper Table 1) | small: 8 layers, d_model 512, 8 heads; base: 12 layers, d_model 832, 16 heads. | [arXiv 2508.02739](https://arxiv.org/html/2508.02739) |
| Weights revision | small latest commit `901c26c` (model files added 2025-06-30, `ac5c409`); base latest `2b55474` (model added 2025-06-30, `31afc02`). Only README commits since. | HF commit pages |
| Code revision | master `67b630e` (2026-04-13). Changes since 2025-09 include an `auto_regressive_inference` refactor (2025-10-29), SDPA attention, a `top_k` sampling fix (2026-04-09; irrelevant at the default `top_k=0`). | [GitHub commits](https://github.com/shiyu-coder/Kronos/commits/master) |
| Pretraining corpus | "over 12 billion K-line records from 45 global exchanges", 96,569 assets, 1-minute to weekly. **Nasdaq (8,725 assets) and NYSE (7,073 assets) are in the corpus**, so US equities are in-distribution. | paper Appendix, Table 13 |
| **Pretraining cutoff** | Paper: "The pre-training data for Kronos extends up to **June 2024**" and "our test period for all tasks begins in **July 2024**". | paper, Section on experimental setup |
| Cutoff confirmation for the released weights | **Not confirmed by the maintainers.** GitHub issue #265 (opened 2026-04-15) asks exactly this; it has no maintainer reply as of today. The weights were uploaded 2025-06-30, a year after the stated cutoff, and the training data is not public. | [issue #265](https://github.com/shiyu-coder/Kronos/issues/265) |
| Paper settings | Forecasting lookback/horizon (Table 8): 5-min 480/96, daily 40/12. Sampling (Table 6): price and return forecasting T 0.6, top-p 0.90, N 10; realized volatility T 0.9, N 1. Investment simulation on CSI 300/800: 90-day lookback, 10-day horizon, Top-k, 0.15% cost per trade. | paper Tables 6, 8 |
| Headline claims | Zero-shot RankIC +93% vs the best TSFM, volatility MAE −9%. Kronos-small ablation: IC 0.0431, RankIC 0.0254; RV MAE 0.0384, R² 0.249. IC "consistently improves" with more samples N. | paper Table 2, abstract |
| Dependencies | Not a pip package; `requirements.txt` pins `pandas==2.2.2`, `huggingface_hub==0.33.1`, `einops==0.8.1`, `safetensors==0.6.2`, `torch>=2.0.0`; Python ≥ 3.10. MIT licence. | repo |
| Inference mechanics | Per-series z-score over the **whole DataFrame passed in**, clipped to ±5; time features minute/hour/weekday/day/month from the timestamps we pass; `sample_count` paths are averaged **inside** the library; no KV cache, each step re-runs the full window. | kronos.py |

### Independent evidence (none peer-reviewed)

| Study | Setup | Result | Reading |
|---|---|---|---|
| [GitHub issue #375](https://github.com/shiyu-coder/Kronos/issues/375) (2026) | Kronos-small, CPU, 182 US equities (64 added decliners to reduce survivorship), daily, lookback 40, horizon 12, T 0.6 / top-p 0.9 / N 10, 85 rebalance dates every 6 sessions, 2024-07-01 → 2026-07-07. | Mean cross-sectional IC **+0.022, Newey-West t 1.39**, CI [−0.009, +0.053], 54% of dates positive, all four half-years positive. Residual IC after 21d/12-1 momentum, 5d reversal and 90d vol: +0.013 (t 1.33; R² of Kronos on those factors 0.32). Decile long-short gross +15.6%/yr (Sharpe 0.77), **net of 10 bp per side +7.2% (Sharpe 0.35, t 0.69)**; the best 5 of 85 dates carry 91% of gross P&L, deciles non-monotonic. Sampled bands badly under-dispersed: nominal 90% band covered 58%, 50% band covered 22%. | The closest existing test to what we need, and under-powered (the author computes that about 166 dates would be needed for t 2 at this effect size). Positive point estimate, not demonstrated, not tradeable after costs; the uncertainty bands are not usable as risk measures. |
| Substack test (2025) | Kronos-small, 13 large US stocks, 390 forecasts Jan–May 2025, 30-minute horizon. | "Almost no advantage" over always-up. | Small, informal. |
| [Kinlay 2026](https://jonathankinlay.com/2026/02/time-series-foundation-models-for-financial-markets-kronos-and-the-rise-of-pre-trained-market-models/) | Commentary, no Kronos run. | Notes the paper never addresses economic exploitability after costs. | Context only. |
| Our own PHASE0 review (2026-10-16) | API and dependency audit. | Confirms the mechanics listed above. | [PHASE0_REVIEW.md §F](PHASE0_REVIEW.md) |

**Contamination position.** The only primary statement is the paper's June 2024 cutoff; it is not
confirmed for the released weights and cannot be checked against the data. Our evaluation window
starts 2024-10-16, 3.5 months after the stated cutoff and 8 months before the weights were
uploaded. Any data before July 2024 is treated as contaminated for Kronos (US equities are in the
corpus), which rules out the 2016–2024 SPY/QQQ minute history for this purpose. As a safeguard the
results are also reported for sessions from 2025-08-04 onward (after the paper was posted), where
the risk of undisclosed later training is smallest; if the full-window and post-paper estimates
disagree materially, the post-paper estimate governs.

---

## 2. Feasibility on this machine (measured 2026-10-20)

| Resource | Measured | Implication |
|---|---|---|
| CPU | i9-13900H, 14 cores / 20 threads | CPU inference works for a probe; the full run on CPU is one to several days (section 5). |
| GPU | **NVIDIA RTX 4060 Laptop, 8 GB VRAM, 6.8 GB free**, driver 566.36 (CUDA ≤ 12.7, so the `cu126` torch wheel, not `cu128`) | Kronos-small (99 MB of fp32 weights, under 1 GB at batch 512 × 100 tokens) and Kronos-base (409 MB) both fit with room to spare. |
| RAM | **16 GB total, 0.5 GB free at measurement**, commit charge 50 of 65 GB (WSL VM 0.9 GB, ChatGPT 0.6 GB, Chrome and VS Code several GB) | This is the real constraint. Torch plus the CUDA runtime needs about 2–3 GB of system RAM. Before any run, memory has to be freed (close the ChatGPT desktop app and spare Chrome tabs, or stop WSL); otherwise the run pages and timings are meaningless. |
| Disk | 926 GB free | No issue. |
| Python | 3.12.10 in the backend venv; **no torch, transformers, einops, safetensors or huggingface_hub installed**; pandas 3.0.6 (Kronos pins 2.2.2) | Kronos must live in **its own environment** (as PHASE0 planned for the worker). The backend writes inputs and reads outputs as Parquet; nothing in `app/` imports torch. |

**Downloads this requires (none started, all need your approval):**

| Item | Size (approx.) | Note |
|---|---|---|
| `torch` CUDA 12.6 wheel for Windows | about 2.5–3 GB | Required for the GPU path. The CPU-only wheel is about 200 MB but makes the full run 10–30× slower. |
| `einops`, `safetensors`, `huggingface_hub`, `pandas 2.2.x`, `numpy` in the Kronos venv | about 100 MB | |
| Kronos repository at commit `67b630e` | tens of MB | Vendored by commit, not installed. |
| `NeoQuasar/Kronos-small` + `NeoQuasar/Kronos-Tokenizer-base` | 99 MB + a few MB | Pinned by HF revision; recorded in the protocol. |
| `NeoQuasar/Kronos-base` | 409 MB | Only if Tier 1 passes and a size sensitivity is wanted. |
| Alpaca daily bars, 214 symbols, 2024-04-01 → 2026-04-15 | under 5 MB | Free (existing SIP subscription); gives the 90-session lookback before 2024-10-16 from post-cutoff data only. |

---

## 3. Recommended model and timeframe

**Model: Kronos-small** as the primary model, Kronos-base as an optional sensitivity on a subset.
Small is the only size with an independent US-equity test, it fits CPU and GPU, and the paper's
own ablations are reported for it. Mini (context 2048) is only interesting for long intraday
windows; large is unavailable.

**Timeframe: daily first, intraday second.**

- The paper's strongest and most reproducible setting is daily cross-sectional ranking (its
  investment simulation and the only independent US test are both daily).
- Daily horizons are the only ones where a small information coefficient can survive costs: a
  5-day return has a cross-sectional dispersion of several percent against a round trip of 2–11 bps,
  whereas a 30-minute horizon has dispersion of a few tenths of a percent against the same costs.
  shock-test-v1 and mim-test-v1 both failed on exactly this ratio.
- Daily is 8–10× cheaper to compute than a two-decision-per-day 5-minute design, so the whole
  universe and the whole development window can be covered with the paper's N 10 sampling.
- Our 5-minute store supports an intraday Tier 2 later (lookback 400 bars, horizon 6 bars at
  10:00 and 14:00 ET), but only if the daily tier shows something to carry forward.

**Data.** Universe `m2-dev` (214 members, eligibility boundaries from the integrity registry
applied: FIG, GRML, CTVA). Daily OHLCV from Alpaca split-adjusted daily bars; `amount` = vwap ×
volume; realized variance from our 5-minute SIP bars (78 regular-session returns per day).
Sessions 2024-10-16 → 2026-04-15 = **374 sessions**; chronological halves: screening 2024-10-16 →
2025-07-17 (187), confirmation 2025-07-18 → 2026-04-15 (187). Post-paper sub-window 2025-08-04 →
2026-04-15 (176). Lookback bars come from 2024-07-01 onward (75 post-cutoff sessions before the
first forecast) so no lookback window ever contains pre-cutoff data.

---

## 4. Controlled evaluation protocol (to be frozen and hashed before any forecast is read)

### 4.1 Tiers

| Tier | What | Purpose | Gate |
|---|---|---|---|
| **0 Probe** | Install the Kronos venv; load small; run 50 forecasts on **synthetic random-walk series** (no market data) on CPU and GPU; record latency per batch, peak RAM and VRAM, determinism across two runs with the same seed; smoke-test the Parquet hand-off. | Replace runtime estimates with measurements; confirm the environment. | Needs the downloads in section 2. No outcome is inspected. |
| **1 Daily** | Full protocol below. | The actual test. | Protocol frozen and hashed; Tier 0 numbers within budget. |
| **2 Intraday** | 5-minute, two decision times per day, horizon 30 minutes, same universe. | Only if Tier 1 is at least feature-grade. | Separate proposal. |

### 4.2 Forecast generation (Tier 1)

- At every session close t in the window, for every eligible member: input the last **90
  sessions** of OHLCV + amount (paper's investment-simulation lookback; the Table 8 value 40 is a
  declared sensitivity on a 20-symbol subset), `x_timestamp` = the session dates, `y_timestamp` =
  the next **10 actual sessions** from the XNYS calendar (never naive +1 day).
- Sampling: **T 0.6, top-p 0.90, N 10**, Kronos-small, fp32, pinned code and weight revisions. The
  10 paths are obtained as 10 duplicated entries in `predict_batch` with `sample_count 1`, so each
  path is stored (the library's internal averaging is not used). Seed = hash(protocol, symbol, t)
  logged per forecast. GPU non-determinism is accepted and measured in Tier 0.
- Derived per symbol-session: expected return r̂_h = mean over paths of (close_h / close_t − 1)
  for h ∈ {1, 5, 10}; direction sign; path dispersion σ̂_h = std over paths of the h-day return;
  volatility forecast RV̂_5 = mean over paths of Σ(log-return²) over the next 5 bars; quantiles q05,
  q25, q75, q95 of the 5-day return from the 10 paths.
- Everything is stored before any realized outcome is joined (`forecasts/*.parquet`, manifest
  hashed). Outcomes are joined by a separate step that refuses to run unless the freeze record
  matches, as in shock-test-v1 and mim-test-v1.

### 4.3 Comparators (all computed from the same bars, strictly chronological, no refit on the future)

| Family | Comparator | Role |
|---|---|---|
| Naive | zero return (random walk); last-day return persistence | floor |
| Momentum / reversal | 21-day momentum, 12-1 momentum, 5-day reversal (cross-sectional ranks) | the factors a daily Kronos signal is most likely to replicate (issue #375 found R² 0.32) |
| Statistical | expanding-window ridge regression of the h-day return on lagged returns (1, 5, 21 days), 20-day RV and log dollar volume, refit monthly; AR(1) on daily returns per symbol | a fair "simple model" baseline |
| Volatility | HAR-RV (daily / weekly / monthly RV from 5-minute bars) and EWMA (λ 0.94); GARCH(1,1) as secondary | the standard that a vol forecast must beat |
| Existing numeric model | `HistGradientBoostingClassifier` with the features-test-v1 hyper-parameters, trained on the same lagged features for sign(r_5), expanding monthly refits | "where appropriate": it is the project's only existing learner; included as a secondary comparator, not as a primary |

### 4.4 Metrics (frozen; primary family marked)

| Area | Metric | Test |
|---|---|---|
| **Return ranking (primary)** | Cross-sectional Spearman RankIC per session between r̂_h and realized h-day return, h = 1 and h = 5; mean RankIC with Newey-West t (lag h) | **Primary family: 2 tests (h 1, h 5) on the full window, Holm.** Reported per half and for the post-paper sub-window. |
| Incremental information | RankIC of Kronos residual after cross-sectional regression on momentum/reversal/vol ranks each session; RankIC of the ridge baseline; Kronos-minus-ridge paired difference with session-block bootstrap | secondary |
| Direction | hit rate of sign(r̂_h) vs realized, against 50% and against momentum sign; Brier of the path-based probability P(r_h > 0) | secondary |
| Volatility | QLIKE and MAE of log RV̂_5 vs realized 5-day RV, against HAR and EWMA, paired by symbol-session, block bootstrap | **secondary-primary: 1 test (Kronos vs HAR, QLIKE)**, Holm with the two above (3 tests total) |
| Calibration | coverage of the 50% and 90% path bands for the 5-day return; dispersion ratio σ̂_5 / realized abs return; rank correlation of σ̂_5 with realized RV | diagnostic; determines whether dispersion may ever be shown to the analyst as uncertainty |
| Stability | session-to-session rank autocorrelation of r̂_5 (turnover); forecast correlation between two seeds on 20 sessions; lookback 40 vs 90 on the subset; by-half and by-quarter RankIC | diagnostic |
| Trading utility | daily rebalanced, equal-weight **long-only top decile** (executable arm) and **long-short deciles** (research arm) by r̂_5, held 5 sessions with 5 overlapping tranches; identical mechanics for the momentum and ridge rankings; costs from the mim framework (touch 0.5 bps + 1 bp; baseline 0.5 + 5 bps per side) plus dated SEC/FINRA fees; gross and net, Sharpe, block-bootstrap CI; concentration of P&L in the best 5% of sessions; $3,000 sizing note (a 21-name decile is not executable in one account; reported as the realistic cap: top 3 names) | secondary |
| Cost | wall-clock per 1,000 forecasts, peak VRAM/RAM, forecasts per second CPU vs GPU, latency of one symbol's forecast (relevant for live use at signal time) | reported |

### 4.5 Safeguards

- Protocol JSON and the hashes of `backend/app/kronos/*.py`, the Kronos runner script in the
  Kronos venv, the vendored Kronos commit and the HF weight revisions are frozen together
  (`protocol/freeze.json`); the outcome step refuses on any mismatch.
- All reads go through the research read path with `assert_development`; the daily pull stops at
  2026-04-15; no file in the store may hold a bar after that date.
- Survivorship: `m2-dev` was frozen on 2024-10-16 metrics; members that later fell are kept (the
  integrity registry only removes pre-identity bars). The by-half results expose drift.
- Multiple testing: Holm across the three primary tests; all secondary metrics are descriptive.
- No paid API calls, no trades, no production change; the result is written to this document.

### 4.6 As frozen (2026-10-21, before any forecast was produced)

The implementation is `backend/app/kronos/` (protocol, costs, data, baselines, outcomes, run,
store) plus the GPU runner `tools/kronos/run_forecasts.py`; the protocol dictionary is
`protocol.protocol()`. Where the text above and the code differ, the code is the frozen rule and
the differences were decided before the freeze:

- **Inputs.** 200 `m2-dev` members (symbols hash `56c64528…`), daily split-adjusted SIP bars
  2024-07-01 → 2026-04-15: 86,636 rows; 190 members have all 449 sessions, the other ten are
  2025–2026 listings whose bars start on their first trading day (BMNR, CRCL, CRWV, FIG from its
  eligibility date 2025-07-31, FPS, MDLN, MMED, PURR, SKYD, SUNB). Daily closes agree with the
  5-minute bars (median 2.3 bps, p99 36 bps). All nine hard integrity checks pass
  (`inputs/integrity.json`). Realised variance comes from 72,226 symbol-sessions of 5-minute
  bars through the eligible research read path.
- **Forecast jobs.** 68,768 symbol-sessions over **360 sessions, 2024-11-05 → 2026-04-15**
  (189–196 symbols per session). The 90-bar window counted from 2024-07-01 moves the first
  forecast session from 2024-10-16 to 2024-11-05; the power statement in section 6 changes
  only marginally (standard error ≈ 0.0074 at h 1). Halves: screening 2024-11-05 → 2025-07-28
  (180 sessions), confirmation 2025-07-29 → 2026-04-15 (180); post-paper window 176 sessions.
- **Comparators as coded.** Controls: `mom21`, `mom63_5` (63-session return skipping the last
  5; 12-1 momentum needs 252 bars, which the history cannot provide in the first year), `rev5`,
  `vol21`, `dvol21`. Ridge: features `r1, rev5, mom21, mom63_5, vol21, dvol21`, α 10, pooled
  expanding, refit every 21 sessions after 60; AR(1) per symbol after 60 observations; HGB with
  the features-test-v1 parameters on sign(r5), same refits; HAR-RV pooled expanding on logs;
  EWMA λ 0.94; GARCH(1,1) per symbol, refit every 63 sessions after 120.
- **Seed.** `sha256(protocol_sha256, session, first symbol of the batch) mod 2^31`, one seed per
  batch of 10 symbols × 10 paths, logged per file; the runner regenerates a file bit-identically.
- **Stability.** The seed-to-seed check is the Tier 0 measurement (0.977, synthetic series);
  the lookback-40 sensitivity is **dropped** (a second model configuration invites selection).
- **Trading utility.** One tranche per formation session (ranked at close t, entry open t+1,
  exit close t+5); the mean tranche return is the statistic, annualised ×252/5; $3,000 split
  equally across the names; costs per side as declared plus dated SEC/FINRA sell-side fees;
  long top decile, long-short deciles, long top 3; same mechanics for `mom21`, `ridge_5` and
  the equal-weight universe.
- **Statistics.** Newey-West t with lag h on per-session series; moving-block bootstrap
  (block 10 sessions, 10,000 draws, seed 20261021); placebo: 1,000 permutations pairing each
  forecast cross-section with the realised cross-section of another session; Holm over the
  three primary tests.
- **Hashes.** Protocol `71230615040a5476117baebb5a59a618fe8c4500e59070938b61aecbc58cced8`;
  code (`app/kronos/*.py` + runner) `9516131b8ba534d0074e75bf9d95da22ee4dde2dc97e64cee5017d660add9d23`;
  runner `8b7167b2db7f28a345cb646ae2055610e3d07d548fc219cd436a81996a3c899d`; Kronos commit
  `67b630e6`; weights `model.safetensors` sha256 `b082dfcb…` (revision `901c26c1…`), tokenizer
  `59d85f6a…` (revision `0e011738…`). The freeze record is `data/research/kronos/protocol/freeze.json`.
- **Tests.** Ten unit tests (`backend/tests/unit/test_kronos.py`) including an end-to-end run on
  a synthetic store (freeze → runner-format forecasts → register → analyse → render, with an
  injected signal recovered). The runner itself was dry-run on a synthetic store: 3,000 rows per
  session, ~75 sequences/s, 0.43 GB VRAM, resumable, deterministic. Expected Tier 1 runtime:
  687,680 sequences ≈ 2.5 h on the GPU.
- **Run (2026-10-21).** All 360 sessions completed in one pass: 6,876,800 path rows, 2.53 h of
  compute, 75.7 sequences/s on average (minimum 63.5), peak process RSS 1.45 GB, peak VRAM
  0.43 GB; system available RAM dipped to 0.86 GB once because of other applications, the
  runner's own footprint was flat. `forecasts/run_log.jsonl` has one record per session.
- **Amendment 1 (2026-10-21, after the forecasts, before any outcome).** The first outcome
  attempt aborted inside the DuckDB aggregation: 10 of the 6,876,800 forecast rows (8 of the
  687,680 paths, in 8 symbol-sessions: six ASST sessions in May–June 2025 and two RGTI
  sessions in January 2025) carry a **negative close**. The library de-normalises its z-scored
  output linearly (`preds * std + mean`), so a path can cross zero after an extreme window; the
  inputs themselves are all positive (integrity check). No realised value had been joined and
  no statistic had been computed. The rule added: a path with any non-positive close is invalid
  and is excluded from that symbol-session's aggregates; `n_paths` counts the valid paths and
  `n_paths_invalid` is stored. The outcome code gained an explicit amendment mechanism:
  `protocol/amendment_<n>.json` records reason, code hash before and after, and the number of
  forecast files present; it is refused once a results file or forecast summary exists, and the
  protocol hash and runner hash must still equal the freeze. Code hash `9516131b…` →
  `24b2594c8aa10bad6dae2255c9e0578c5f5a09e3b5bd32aa39d1f75568ca4c9b`; protocol and runner
  unchanged. No evaluation rule other than this exclusion changed.

---

## 5. Runtime and resource estimates (superseded by the Tier 0 measurements in section 9)

Workload for Tier 1 with Kronos-small: 214 symbols × 374 sessions ≈ 80,000 symbol-sessions,
× N 10 = **800,000 decode sequences** of about 100 tokens, each decoded for 10 steps with two
forward passes per step, no KV cache.

| Path | Estimate | Basis |
|---|---|---|
| GPU, RTX 4060 Laptop, batch 512 | **about 2–5 hours** | about 31,000 forward passes of 512 × 100 tokens; 25M parameters → roughly 2.6 TFLOP per pass; 20–40% of the card's fp32 peak |
| CPU, i9-13900H | **about 1–4 days** | 10–30× slower than the GPU at this batch size |
| Kronos-base | about 4× the above | 102M parameters |
| Tier 2 intraday (if ever) | about 8–10× Tier 1 | 400-token context, two decisions per day, 6 steps |
| RAM | 2–3 GB free system RAM needed; VRAM under 2 GB | |
| Storage | forecasts about 80,000 × 10 paths × 10 steps ≈ 8M rows, about 150 MB Parquet | under `data/research/kronos` |

If Tier 0 shows that the GPU path is unavailable and the CPU estimate exceeds 48 hours, the fall
back is N 5 and every second session (same protocol, declared before the freeze), not a smaller
universe.

---

## 6. Criteria for continuing or stopping (to be frozen with the protocol)

Two grades are declared in advance:

- **Feature-grade** (Kronos may be considered as an input to the AI analyst, section 7): all of
  (a) at least one primary return test or the volatility test passes Holm at α 0.05 on the full
  window; (b) the same metric has the same sign in both halves and in the post-paper sub-window
  with t ≥ 1.0 in the confirmation half; (c) for the return tests, the residual RankIC after the
  momentum/reversal/vol controls keeps at least half of the raw magnitude; for the volatility test,
  Kronos beats HAR, not only EWMA; (d) seed-to-seed forecast rank correlation ≥ 0.8.
- **Trade-grade** (a standalone daily strategy is worth a paper test): feature-grade, plus the
  long-only top-decile arm is net positive under the baseline cost set in both halves with a
  bootstrap p < 0.05, and the best 5% of sessions carry less than half of gross P&L.

**Continue to Tier 2 and to the integration design** if feature-grade is reached. **Stop and park
Kronos** (keep the code, record the result) if none of the three primary tests passes Holm, or if
the confirmation half has the opposite sign, or if the Kronos signal is explained by the momentum
and reversal controls. **Stop before Tier 1** if Tier 0 shows the run cannot complete within the
48-hour CPU fallback budget or the environment is not deterministic enough to reproduce forecasts
(seed correlation under 0.5 on the probe).

Power, stated honestly: with a per-session RankIC standard deviation of about 0.14 (issue #375),
374 sessions give a standard error of about 0.007 at h 1, so an effect of 0.02 would show t ≈ 2.7
on the full window and about 1.9 per half. At h 5 the overlapping horizon cuts the effective
sample by up to five, so only an effect of about 0.03 or more is detectable. This is why the
continue rule asks for Holm on the full window plus same-sign replication, not for significance
in each half separately.

---

## 7. How a validated forecast would reach the AI Opportunity Analyst (design only, not built)

- **Object:** a `ForecastCard` per symbol and decision time: model id and revisions, as-of
  timestamp, horizon, expected return r̂_h, calibrated band (the raw path band is known to be
  under-dispersed; a calibration map fitted on the screening half is applied and its coverage on
  the confirmation half is printed on the card), volatility forecast vs HAR, and the
  validation statistics of kronos-test-v1 with the protocol hash. The card is deterministic,
  logged, and produced before any analyst call.
- **Delivery:** the card enters the dossier's `forecasts` slot only when the validation status in
  a code-defined registry is feature-grade; otherwise the slot is absent (no "unvalidated" hints,
  to avoid anchoring). Claude and GPT receive the identical dossier independently; the cross-review
  stage sees both analyses and the same card. The card never acts as a gate on its own.
- **Measuring value-add:** the existing paired, blinded design (same anonymised cases with and
  without the card) decides whether the card changes analyst accuracy. No improvement is assumed
  from adding a model, from combining two analysts, or from Kronos itself.
- **Live latency:** one symbol's forecast at signal time is one decode of 10 steps for 10 paths,
  measured in Tier 0; a universe refresh at the open is the Tier 1 throughput divided by 374.

---

## 8. What has been done and what is next

2026-10-20: push of the two mim commits (origin/main `2715369`), primary-source verification of
the Kronos facts above, hardware and environment measurement, this proposal.
2026-10-21: isolated environment, pinned checkout and weights, Tier 0 probe (section 9).

2026-10-21 (Tier 1 approved): daily bars pulled and checked, realised variance built, jobs
built; `backend/app/kronos` implemented and tested; protocol, code, runner and weights frozen
(section 4.6) and committed together with this document before any forecast existed.

2026-10-21 later: GPU forecasts complete (360 sessions, 2.53 h); registered; amendment 1
(section 4.6) recorded and committed before the outcome step.

2026-10-21 evening: outcome step run once (7 min); store verified (373 files, no mismatch);
results in section 10. Verdict `not_supported` by the section 6 rules. Kronos is parked; the code,
the forecasts and the results stay in `data/research/kronos` (gitignored) and in this document.

---

## 9. Tier 0 results (2026-10-21, synthetic data only)

Environment: `tools/kronos` (own uv venv, torch 2.14.1+cu126, pandas 2.2.2; the backend venv is
untouched), Kronos checkout `67b630e` (vendored, scanned: no network, subprocess or pickle calls in
`model/`), weights `NeoQuasar/Kronos-small` rev `901c26c` (model.safetensors sha256 `b082dfcb…`,
98,980,656 bytes) and `NeoQuasar/Kronos-Tokenizer-base` rev `0e01173` (sha256 `59d85f6a…`).
Probe script `tools/kronos/probe_tier0.py`; raw record
`data/research/kronos/tier0/probe_20261021T135718.json`. Inputs were 60 synthetic random-walk
series (90-bar lookback, 10-step horizon, T 0.6, top-p 0.9); no market bar was read.

**Reliability and memory.** Load time 0.85 s; 24.74M model + 3.96M tokenizer parameters. Process
RSS 1.4 GB on GPU and 1.66 GB on CPU, so the 3 GB pre-start guard is conservative (about 2× the
measured need) and stays. A first attempt without a GPU memory cap let CUDA spill into system RAM
(9.3 GB "reserved" on an 8 GB card, RSS 3.6 GB, throughput one third of the capped run); the probe
now caps the process at 85% of VRAM so a spill raises instead of hiding. Kronos caches rotary
tensors on the first device, so a model moved with `.to()` crashes; fresh objects per device.

**Throughput (sequences = series × paths).**

| Setting | Sequences / s | Peak VRAM allocated | Peak VRAM reserved |
|---|---|---|---|
| GPU, batch 10, lookback 90 | 75.6 | 0.15 GB | 0.18 GB |
| GPU, batch 100, lookback 90 | **81.0** | 0.43 GB | 0.92 GB |
| GPU, batch 500, lookback 90 | 78.4 | 1.67 GB | 6.95 GB |
| GPU, batch 100, lookback 400 (intraday-like) | 20.0 | 1.41 GB | 2.99 GB |
| CPU, batch 10 / 50, lookback 90 | 7.6 / 6.0 | | |

Tier 1 as specified (214 symbols × 374 sessions × 10 paths = 800,360 sequences) at 81 sequences/s:
**about 2.7 hours on the GPU at batch 100** (about 32 hours on CPU). Batch 100 is the right size:
batch 500 gains nothing and fragments the allocator to 7 GB reserved. A Tier 2 intraday run with a
400-bar context would be about 4× slower per sequence (about 22 hours for two decisions a day).

**Interpretation checks (all passed).** Output is a 10 × 6 frame (open, high, low, close, volume,
amount) indexed exactly by the future stamps we pass; prices positive; no high/low ordering
violations in the sample; perturbing every row after the decision index and re-cutting the window
gives bit-identical output, and the window's last stamp is the decision stamp (no future data can
enter through the input path); shifting the future stamps changes the output, confirming that the
time features are used and that `y_timestamp` must be real session dates.

**Stability.** Same seed, same chunking: bit-identical forecasts on the GPU (max difference 0).
Different seeds with 10 averaged paths: Spearman 0.977 across 60 series for the 10-step forecast,
mean absolute change 0.125 cross-sectional standard deviations. The library's internal averaging
(`sample_count=10`) and our 10 duplicated entries with `sample_count=1` agree (correlation 0.985),
so storing individual paths is a faithful substitute. The 10-path dispersion is 2.0% against a
cross-sectional forecast spread of 5.9%.

**One observation for the protocol.** On pure random walks (1.5% daily volatility, true expected
return zero) the mean 10-step forecast has a typical magnitude of 4.6%, about the size of the
10-day standard deviation. Kronos extrapolates confidently from noise. This is not a defect of the
probe, but it means the evaluation must judge rank information and calibration, never raw forecast
size, and it reinforces the calibration diagnostics in section 4.4.

**Recommendation.** Kronos-small runs reliably on this machine on the GPU within the memory the
machine can spare when about 3 GB is free. Tier 1 is feasible as a single 3-hour run and should
use batch 100, 10 stored paths, the capped allocator, and a checkpointed forecast store so an
interruption resumes rather than restarts. Nothing in the probe argues for Kronos-base before
Kronos-small has been evaluated (4× the cost, no independent evidence).

---

## 10. Tier 1 results (2026-10-21): verdict `not_supported`

Source: `data/research/kronos/outcomes/results_1.json` and `RESULTS_1.md`, produced by one run of
the frozen outcome step (protocol `71230615…`; the results header prints the freeze-time code hash
`9516131b…`, the code that ran is amendment 1, `24b2594c…`, recorded in
`protocol/amendment_1.json`). 68,768 symbol-sessions, 360 sessions, 196 symbols (four 2026
listings never reach a 90-bar window); 8 symbol-sessions have 9 valid paths instead of 10
(section 4.6, amendment 1). Realised values exist for 67,791 symbol-sessions at h 5.

### 10.1 Plain-language summary

- **No predictive value in the return ranking.** Kronos's cross-sectional ranking of next-day
  returns is right slightly more often than wrong (mean RankIC +0.008, t 1.2) and the 5- and
  10-day rankings are slightly *inverted* (−0.017 and −0.015, t ≈ −1.3). None of the primary
  tests passes; the placebo (pairing each forecast with another session's realised returns)
  produces the same numbers (p 0.18 at h 1, 0.36 at h 5). The h 5 placebo null is itself
  negative (−0.014 ± 0.007): the Kronos ranking is largely a *persistent characteristic* of each
  stock, not a day-specific forecast.
- **The signal is a contrarian factor in disguise.** The 5-day forecast rank correlates −0.50
  with 21-day momentum and −0.38 with the 5-day return: Kronos systematically predicts that
  recent winners fall back. After the momentum/reversal/volatility controls the residual RankIC
  is ≈ 0 (−0.005 at h 5). The stop rule "signal explained by the controls" applies.
- **False confidence is severe.** The path-based probability P(r₅ > 0) has a Brier score of
  0.406 against 0.250 for a constant 0.5: the 10 paths usually agree with each other and are
  wrong about as often as right (hit rate 50.2% at h 1 and h 5; always-up 51–52%). The 50%
  path band covers 14% of outcomes and the 90% band 31%; the path dispersion is 0.18 of the
  realised root-mean-square error. The dispersion is nevertheless *ranked* sensibly (Spearman
  0.66 with HAR volatility, 0.32 with |r₅|): it is a volatility proxy, not a confidence measure.
- **The volatility forecast is far worse than the standard models.** Kronos's 5-day variance
  underestimates realised variance by a factor of about 1.7 (log bias −0.54); QLIKE is worse
  than HAR by 2.05 (t 8.0; worse in 98% of sessions) and worse than EWMA and GARCH by the same
  margin, in both halves. The Holm-adjusted p of this test is < 0.001 but in the *wrong*
  direction, so the verdict rule correctly does not count it.
- **Trading utility, assessed separately, is absent.** Long top decile by Kronos: 68 bps gross
  per 5-session tranche, 56 bps net at baseline costs, confidence interval −47 to +141 bps,
  p 0.30, and 84% of the gross P&L comes from the best 5% of sessions. It is 16 bps per tranche
  better than holding the whole universe equal-weighted (p 0.65) and 77 bps worse than the
  21-day momentum top decile (p 0.14). The long-short arm loses 68 bps net per tranche
  (p 0.011): the stocks Kronos ranks lowest, the recent winners, kept rising. The top-3 arm is
  noise (p 0.31; the best 5% of sessions exceed the total P&L). For reference, the six-feature
  ridge baseline's top decile made 249 bps net (p 0.003) in this bull-market window; it is a
  comparator, not a strategy, and it was not predeclared for trading.
- **Compute is cheap.** 2.53 h for 687,680 sequences (76 per second), 0.43 GB VRAM, 1.45 GB
  RSS; the full outcome step 7 minutes. Cost is not the obstacle; information content is.
- **Verdict by the section 6 rules: `not_supported`.** No primary return test passes Holm
  (adjusted p 0.40 for both horizons), the confirmation half has the opposite sign at h 5 and
  h 10, and the signal is explained by the momentum and reversal controls. Kronos is parked.
  Tier 2 (intraday) and the analyst integration (section 7) are not pursued.

### 10.2 Primary tests (full window, 360 sessions)

| Test | Kronos | Comparators | Holm p | Result |
|---|---|---|---|---|
| RankIC h 1 | +0.0079, NW t 1.22, p 0.22, placebo p 0.18 | persistence −0.008, −rev5 +0.011, ridge +0.002, AR(1) −0.009 | 0.40 | fails |
| RankIC h 5 | −0.0167, NW t −1.28, p 0.20, placebo p 0.36 | mom21 +0.004, ridge +0.012, HGB −0.010, AR(1) −0.004 | 0.40 | fails |
| 5-day variance QLIKE vs HAR | Kronos −2.53 vs HAR −4.58; diff +2.05, t 8.0 | vs EWMA +1.94, vs GARCH +2.01 | < 0.001 | Kronos worse |

Halves and post-paper window: h 1 +0.013 (t 1.4) screening, +0.003 (t 0.3) confirmation,
+0.005 post-paper; h 5 −0.010, −0.024, −0.024; h 10 +0.005, −0.037, −0.039. Kronos minus ridge
at h 10 in the confirmation half: −0.107 (t −2.3). By quarter the h 1 RankIC ranges from −0.004
to +0.031 with no trend; 2026Q2 (10 sessions) is −0.11.

### 10.3 Diagnostics

| Diagnostic | Value |
|---|---|
| Direction hit rate h 1 / h 5 | 50.2% / 50.2% (always-up 50.9% / 51.7%) |
| Brier P(r₅ > 0): Kronos / constant 0.5 / HGB | 0.406 / 0.250 / 0.256 |
| Coverage of 50% / 90% path band (h 5) | 14.4% / 31.2% (normal bands 16.8% / 38.1%) |
| Path dispersion ÷ realised RMSE | 0.18 (mean σ̂₅ 2.7%, RMSE 15.0%) |
| Spearman σ̂₅ vs √HAR, vs vol21, vs \|r₅\| | 0.66, 0.64, 0.32 |
| Log bias of 5-day variance: Kronos / HAR / EWMA | −0.54 / +0.55 / +0.38 |
| Mean \|r̂₁\| / \|r̂₅\| / \|r̂₁₀\| | 1.2% / 4.5% / 8.8% (random-walk input in Tier 0: 4.6% at h 10) |
| Adjacent-session rank autocorrelation of r̂₅ | 0.79 |
| Spearman r̂₅ vs mom21 / mom63_5 / rev5 / vol21 / dvol21 | −0.50 / −0.22 / −0.38 / −0.07 / +0.02 |
| Residual RankIC after controls h 1 / h 5 / h 10 | +0.006 / −0.005 / −0.001 |

### 10.4 Trading utility (secondary; 5-session tranches, bps per tranche, 355 tranches)

| Arm, baseline costs (0.5 + 5 bps per side + fees) | Gross | Net | Net CI95 | p | Sharpe | Top-5% share |
|---|---|---|---|---|---|---|
| Kronos long top decile | 67.7 | 56.4 | −47 … +141 | 0.30 | 0.82 | 0.84 |
| Kronos long-short deciles | −56.4 | −67.6 | −126 … −13 | 0.011 | −1.61 | — |
| Kronos long top 3 | 91.7 | 80.4 | −75 … +223 | 0.31 | 0.67 | 1.18 |
| mom21 long top decile | 145.1 | 133.7 | +10 … +250 | 0.033 | 1.44 | 0.58 |
| ridge₅ long top decile | 260.0 | 248.5 | +78 … +427 | 0.003 | 1.91 | 0.51 |
| Equal-weight universe | 51.8 | 40.6 | −24 … +95 | 0.22 | 1.00 | 0.68 |
| Kronos − equal-weight (net) | | +15.8 | | 0.65 | | |
| Kronos − mom21 top decile (net) | | −77.3 | | 0.14 | | |

Touch costs (0.5 + 1 bps) move every net figure by about 8 bps and change no conclusion. By half,
the Kronos top decile is +62 / +51 bps net (p 0.36 / 0.54); the long-short arm is −63 / −73.

### 10.5 Limitations and what the result does not say

- **Training cutoff unverified.** The paper's pretraining ends June 2024; the released weights'
  cutoff is unconfirmed. Every forecast session here is after June 2024, but if the weights saw
  later data the bias would favour Kronos, and nothing was found anyway.
- **One configuration.** Kronos-small, lookback 90, T 0.6, top-p 0.9, 10 paths, daily bars,
  196 liquid US names, 17 months of a rising market. Kronos-base, other lookbacks, intraday bars
  or fine-tuning were not tested, by design; the protocol forbids tuning after the result.
- **Ten paths** make P(up) coarse, but the Brier failure comes from paths agreeing with each
  other while being wrong, not from coarseness; the band coverage says the same.
- **The ridge and momentum comparators' trading rows** are descriptive in a strong bull market
  (the equal-weight universe itself made 41 bps net per tranche); they show that a simple
  chronological model extracted more cross-sectional ordering than Kronos in this window, not
  that either is a strategy.
- Runtime and memory were measured on the RTX 4060 laptop GPU (section 9, section 4.6).
