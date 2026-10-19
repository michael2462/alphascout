# Research gate (M4, Strategy B)

Claude acts as a pre-market research **filter** on top of the unchanged ORB baseline (Strategy
A, M3). It never generates, sizes, times or prices a trade. The decisions behind this design
are in [M4_PLAN.md](M4_PLAN.md).

```powershell
cd backend
python -m uv run python -m app.research.run verify   --budget-usd 2
python -m uv run python -m app.research.run pilot    --budget-usd 40 --n 200
python -m uv run python -m app.research.run report   --scope m4-pilot
python -m uv run python -m app.research.run evaluate --budget-usd N --sample 4000 --batch   # step 5, after approval
python -m uv run python -m app.research.run shadow   --session YYYY-MM-DD --budget-usd N   # each trading day
```

Every paid command needs `--budget-usd` and a budget scope. A run that would exceed its budget
aborts; it never degrades.

## Contamination

The research model's training data probably covers the whole development period. A
point-in-time bundle stops us *giving* Claude the future, but it cannot stop Claude
*remembering* it. So:

- **Historical gates and gated runs** are always labelled `contaminated`. A database constraint
  ties `mode = 'historical'` to `contaminated = true`. These results are development evidence
  only.
- **Mitigations.**
  - The bundle is blind: ticker, company name and dates are masked, and price levels are
    replaced by buckets.
  - A probe asks Claude to identify the company and date from the same blind bundle.
  - Claude self-reports `recognized_subject`.
- **Prospective shadow gates** use the exact frozen gate, for sessions after the holdout. They
  are the clean evidence and are reported separately.

## Gate timing and engine hook

- **When:** the gate runs once per symbol and session at a cutoff of **08:00 ET**. Every ORB
  signal that day inherits the verdict, and B's fills are exactly A's fills.
- **Where:** the engine consults the gate (`strategies/research_gate.py`) only after a signal
  has passed every deterministic check and sizing.
  - **Ledger:** B's trades are an exact subset of A's. A rejection is sticky for the
    symbol-day.
  - **Portfolio:** a rejection never uses capacity.
- **Strategy A:** with `gate=None` the code path is M3's. Strategy A still reproduces the
  canonical results hashes.

## Bundle (`orb-gate-bundle-v1`)

Items appear in this order. Every value is computed by code from data available before the
cutoff.

| Item | Content |
|---|---|
| `P1` | Exchange; D-1 price bucket and 20-session dollar-volume bucket, from point-in-time bars. The universe's as-of-2026-10-15 rank, price and ADV are **not** used: they would be lookahead. |
| `D1` | Prior-session metrics from eligible 5-minute bars, only within D-1's integrity segment: D-1 return, gap, range, close location, volume ratio; D-2…D-5 returns; 5- and 20-session returns; volatility; distance to the 20-session high and low. Unavailable values are `null`, never imputed. |
| `X1` | Universe breadth for D-1, plus SPY and QQQ D-1, 5- and 20-session returns. |
| `E1` | Days since the last 8-K Item 2.02 (results) and since the last periodic report, from EDGAR metadata. |
| `N1…N12` | Alpaca/Benzinga news tagged with the symbol from the 72 hours before the cutoff, newest first: masked headline and summary, source, hours before cutoff, tickers tagged, roundup flag. |
| `F1…F6` | *Material* SEC filings from the last 30 days (8-K, periodic reports, offering, M&A and tender forms; not Forms 3/4/5, 144 or 13F): form, 8-K item codes, hours before cutoff. |

**Point-in-time rules:**
- **News:** an item is used only if `created_at` is at most `T − 2 min`. An item edited after
  the cutoff is dropped entirely, because the version visible at `T` is unknown; drops are
  counted.
- **Filings:** a filing is used only if its acceptance time is at most `T − 2 min`. The
  submissions JSON `acceptanceDateTime` is not the acceptance instant. Checked on 2026-10-18
  against EDGAR's filing index headers:
  - Apple's earnings 8-K was accepted at 16:30:28 ET, yet the JSON says `00:30:28Z` the next
    day.
  - The JSON value is the true UTC shifted once more by the Eastern offset. So true UTC =
    JSON + `utcoffset(ET)`.
  - Tests pin real pairs.
- **Bars:** only completed prior sessions are used.

**Holdout:**
- Historical bundles refuse sessions on or after 2026-04-16.
- Prospective bundles read only data from after 2026-10-15, so their 20-session metrics fill in
  over the first weeks.

**No URLs:** no URL is ever placed in a bundle.

**No-evidence path:** *qualifying evidence* means symbol-specific news (tagged with fewer than
five tickers) or a material filing. Without any, Claude is not called, and the gate is
`insufficient_data` (`no_research_items`), so there is no B trade. Roundups stay in the bundle
as context. Alpaca/Benzinga coverage is sparse for many names (for example about one item a day
for BAC in March 2025), so this path is common.

**Known limitations:**
- The SEC ticker→CIK map is current, not point-in-time. It is snapshotted, and its sha256 is
  recorded in each bundle.
- Masking is name-based. Brands and products can still identify a company; the probe measures
  how often.

## Prompt, schema, validation and gate

- **Request.**
  - Prompt and schema files: `research/prompt/orb_gate_v1.md` and `.schema.json`. Both are
    hashed into `ResearchConfig.config_hash`, together with the model, effort, token cap,
    bundle spec and gate rules.
  - Claude Opus 5.5, effort `medium`, adaptive thinking.
  - JSON-schema structured output. The system prompt is prompt-cached.
  - **No tools**: a test asserts there is no `tools` key and no `web_search` anywhere in the
    research package.
- **Validation fails closed.** Any of these gives `insufficient_data` with a reason code, so no
  trade:
  - `schema_invalid` (including length limits);
  - `refused_or_truncated`;
  - `invalid_citation` (an id not in the bundle);
  - `invalid_metric_field` (a missing field, or a null value);
  - `unsupported_number` (any digit in prose: Claude refers to metrics only by
    `{item_id, field}` pointers);
  - `url_in_output`;
  - `missing_evidence`.
- **Gate rules.** `insufficient_data` → no trade. `reject` → no trade. A `pass` with a blocking
  flag (`offering_or_dilution`, `trading_halt`, `mna_pinned`, `going_concern`) → `reject`.
  Otherwise `pass`.
- **Errors.** An API error aborts the run. No verdict is invented.

## Persistence (migration `0005`; every table insert-only)

| Table | Content |
|---|---|
| `news_items` | Each news version as fetched. |
| `news_windows` | The windows actually fetched, including empty ones. |
| `sec_ticker_maps` | Ticker→CIK map snapshots. |
| `sec_filings` | Filing metadata. |
| `sec_fetches` | Per-CIK fetch records (coverage and freshness). |
| `research_bundles` | The exact masked payload, its hash, source ids and the mask hash. |
| `research_calls` | Every request with purpose, model requested and served, request id, sync or batch, tokens (input, output including thinking, cache read and write), cost from the dated price table, latency, stop reason, budget scope and raw response. |
| `research_gates` | Gate, reason, mode, `contaminated`, bundle hash, call id and metadata. |

**Gated runs** are `backtest_runs` rows of kind `gated`, with `contaminated = true`,
`research_config_hash`, `reference_run_id` and full source-state provenance. Reruns read stored
verdicts offline and reproduce `results_hash` with zero API calls.

## Evaluation (`research/evaluate.py`)

1. **Reproduce A.** The canonical walk-forward run (9) fixes the folds and each fold's selected
   config. A's out-of-sample ledger and portfolio are recomputed and must equal run 9's stored
   metrics, otherwise the run stops (`ReferenceMismatch`).
2. **Sample.** A seeded sample of A-ledger symbol-days, stratified by fold, is gated.
3. **Arms** (all on the same signals):
   - A: no gate.
   - B: the Claude gate.
   - B-passthrough: no evidence counts as pass.
   - N: news or filing evidence present, with no Claude judgement.
   - R: a random gate matched to B's retention per session.
   - Flat: stand aside.
4. **Success gate**, all at baseline costs:
   - B − A of at least +0.05R per trade;
   - a session-block bootstrap 95% CI of B − A above 0;
   - a permutation p < 0.05 against R;
   - a bootstrap CI of B − N above 0;
   - at least 300 retained trades and retention of at least 5%. Otherwise the result is
     "insufficient evidence".
5. **Portfolio (optional).** The $3,000 portfolio is re-simulated with the gate. Missing
   verdicts are fetched until a deterministic fixed point is reached.

## Shadow logging (prospective)

- **What the command does.** `research shadow --session D` runs after 08:02 ET on a trading day
  after 2026-10-15:
  1. backfills D-1 bars for the universe, SPY and QQQ;
  2. builds bundles for every universe symbol (prospective mode);
  3. gates them with the frozen configuration within a daily budget.

  Re-running is idempotent.
- **Scheduling.** Use the OS scheduler (for example, Windows Task Scheduler on weekdays at
  08:05 ET). The engine's job runner arrives in M7.
- **Outcomes.** ORB outcomes for shadow sessions come from SIP bars after the session. Because
  the holdout is never read, ORB volume warm-up (15 sessions) completes about 2026-11-06.
