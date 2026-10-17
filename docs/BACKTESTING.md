# Backtesting (M3)

How ORB v1 is evaluated historically: data access, fills and costs, quotes, lookahead rules,
walk-forward, the locked holdout, provenance and known biases. The strategy rules themselves are
in [TRADING_STRATEGY.md](TRADING_STRATEGY.md).

```powershell
cd backend
python -m uv run python -m app.backtest.run dev           # development period, default config
python -m uv run python -m app.backtest.run walkforward   # predeclared grid, 6 folds
# --offline uses cached quotes only; --allow-dirty stamps the run git_dirty
```

## Data access

- **One entry point:** `backtest/data_access.py: ResearchDataAccess`.
  - It reads bars only through `EligibleBarReader`, so integrity boundaries apply, raw
    Parquet is never touched, and gaps are never filled.
  - It refuses any range reaching the holdout.
- **Enforced by test:** an architecture test fails if experiment code imports the raw store.

## Engine

1. **Data pass:** each universe symbol's bars go one at a time through `OrbSymbolRunner`.
   - The runner raises if offered a bar before it has ended.
   - It resets all state at integrity segment changes.
   - Sessions with triggers are kept in memory.
2. **Signal ledger (counterfactual):** every symbol-session is evaluated independently, at a
   fixed $3,000 sizing basis with no portfolio limits.
   - The first trigger that passes the entry checks and fills becomes the trade.
   - Every evaluated trigger is recorded with its outcome.
   - This is the larger, capacity-free sample, and the foundation for the M8 variant
     comparison.
3. **Portfolio simulation:** one $3,000 cash account takes the same triggers in time order,
   under the portfolio rules.

The path of a position (entry, stop updates, exit bar and reason) depends only on bars and
rules. It is computed once and priced under each cost scenario.

## Fills and costs (`backtest/costs.py`, `backtest/fees.py`)

| Item | Model |
|---|---|
| Entry | Next bar open × (1 + entry slippage + m × half-spread at decision) |
| Exit | Exit reference × (1 − exit/stop slippage − m × half-spread at exit) |
| Exit reference | Stop level (or open on a gap); forced-flatten bar open; last close (fallback) |
| Half-spread | `(ask − bid) / mid / 2` from the quote snapshot (relative, so it applies to adjusted bars) |
| Missing exit quote | Scenario's conservative fallback spread, flagged `cost_fallback` |
| Missing entry quote | Entry rejected |
| Regulatory fees | **Date-versioned**: the SEC Section 31 and FINRA TAF rates in force on the trade date, rounded up to the cent per trade; commission $0 |

**Cost scenarios (all three are reported for every run):**

| Scenario | Entry / exit / stop slippage | Spread paid (m) | Exit fallback spread |
|---|---|---|---|
| optimistic | 2 / 2 / 5 bps | 0.5 × half-spread | 0.30% |
| baseline | 5 / 5 / 10 bps | 1.0 × half-spread | 0.30% |
| conservative | 10 / 10 / 25 bps | 1.5 × half-spread | 0.45% |

**Fee schedule** (sources in `fees.py`):

| Fee | Rate | In force |
|---|---|---|
| SEC Section 31 | $27.80 per $1M | 2024-05-22 → 2025-05-13 |
| SEC Section 31 | $0.00 | 2025-05-14 → 2026-04-03 |
| SEC Section 31 | $20.60 per $1M | from 2026-04-04 |
| FINRA TAF | $0.000166 per share, max $8.30 | 2024–2025 |
| FINRA TAF | $0.000195 per share, max $9.79 | from 2026-01-01 |
| FINRA TAF | $0 (fee holiday) | 2026-10-01 → 2026-12-31 |

Dates outside the verified schedule raise an error rather than guessing.

## Quotes: only where needed (`backtest/quotes.py`)

- **When:** a quote snapshot is requested only at a trigger's decision time (maximum age 15 s)
  and at a simulated exit time (maximum age 30 s).
- **Batching:** all symbols needing a quote at the same timestamp share one multi-symbol
  request over `[T − 1 s, T]`. Unresolved symbols get one widened request over
  `[T − max age, T]`.
- **What is stored:** only the resulting snapshot, including "no quote" results, in the
  insert-only `quote_snapshots` table. The raw quote stream is never stored.
- **Reruns:** offline and deterministic (`--offline`).
- **No lookahead:** a quote after T is never used, even if the provider returns one.

## Lookahead prevention

- **Bars:** a decision at T sees only bars that ended by T.
- **Volume baselines:** they use prior sessions only.
- **Fills:** at the next bar's open or later.
- **Quotes:** none after T.
- **Tested by:**
  - **future-mutation invariance:** changing bars after T changes no decision at or before T;
  - **truncation equivalence:** a run cut at day D equals the full run up to D;
  - **streaming equivalence:** feeding bars one at a time with real latency gives exactly the
    batch triggers.

## Walk-forward and the locked holdout

- **Development period:** 2024-10-16 → 2026-04-15.
- **Holdout:** 2026-04-16 → 2026-10-15, **locked and reserved for the M8 integrated
  evaluation.** M3 and M5 must not read or evaluate it, and the read guard has no override.
- **Folds:** rolling 6-month train / 2-month test, stepping 2 months, which gives 6 folds with
  12 months of contiguous out-of-sample tests.
- **Grid** (`backtest/grids/orb_v1.json`): 8 configs, declared before any results. Breakout
  buffer {5, 10 bps} × volume multiplier {1.5, 2.0} × trailing ATR multiple {1.0, 1.5}.
- **Selection:** the highest baseline-cost ledger expectancy (R) on the **training window
  only**, with at least 50 training trades. Ties break by total R, then config hash.
  - Only the selected config is evaluated on the test window.
  - A test proves that changing test-window data cannot change the selection.
- **Evidence:** the out-of-sample test windows, concatenated. The portfolio carries its equity
  across folds.
- **Always selects.** The rule picks a config in every fold, even when every config loses on
  training data. That is the predeclared M3 baseline and it stays unchanged: in M3 all 8
  configs were negative in every training window, and the least negative was selected.

### Future experimental option (not part of M3)

**Stand aside unless the training confidence interval is above zero.**

- **Rule:** select a config only if the lower bound of its baseline-cost ledger expectancy
  95% confidence interval on the training window is above 0R. Otherwise the fold trades
  nothing in its test window.
- **Status:** a separate, future experiment that has to be predeclared before it runs. It
  will be reported next to the unchanged M3 baseline. It is **not** applied retroactively to
  M3 results, and M3 runs are never re-selected with it.

## Signal funnel

- **Ledger:** `metrics.funnel.ledger.stages`, in evaluation order: ORB triggers → evaluated
  (not after a same-day entry) → valid entry quote → spread → stop and split checks → filled at
  the next open → sizing.
- **Portfolio:** `metrics.funnel.portfolio` stores *buckets*: `candidates`,
  `rejected_by_entry_checks`, `rejected_by_risk_or_cash` and `executed`.
  - **Order of checks:** the simulation applies the daily loss limit, the one-entry-per-symbol
    rule and capacity (2 positions, 2 entries a day) **before** any entry check. Then come
    quote, spread, stop and split, fill, sizing and settled cash.
  - **`passed_entry_checks` is not a stage.** It is only candidates minus entry-check
    rejections, and most of those candidates were never checked. It stays in stored metrics
    because those are covered by `results_hash`.
  - **For display:** the API derives the evaluation-order stages (`portfolio_funnel` in
    `/api/backtests/{id}`) from the stored counts; the Analytics page shows them.

## Provenance

Each `backtest_runs` row stores:

- **Identity:** universe content hash, boundary registry hash, config hash (with the config in
  `config_snapshots`), git SHA plus a dirty flag, and a hash of the `backend/app` sources
  actually executed.
- **Inputs:** data provenance (bar ingestion id, quote requests and cache hits, last session
  read).
- **Results:** metrics, artifact sha256s and `results_hash`, which covers the metrics and every
  result row.

A dirty tree is refused unless `--allow-dirty` is given. A finished row is immutable (database
trigger). Artifacts are Parquet under `data/backtests/run_<id>/`.

### Source-state snapshot

Every run also stores `data_provenance.source_state`:

- the git SHA, the dirty flag and `diff_sha256`;
- `source_state.patch` (`git diff HEAD --binary`) and a deterministic `source_untracked.zip`,
  both next to the artifacts.

To rebuild the exact code, check out the SHA, apply the patch and unzip.

The snapshot contains only tracked modifications and untracked files that are not ignored.
Every path that `.gitignore` matches is left out. A denylist is applied on top of that and
excludes:

- `.env*`, `data/` and `hf_cache/`;
- caches and `__pycache__`, `.venv`/`venv` and `node_modules`;
- model weights (`*.safetensors`, `*.pt` and similar);
- logs, key and credential files, Parquet, archives and patches.

Excluded paths are listed by name in `excluded_paths`; ignored files are not named at all. A run
refuses to start if a credential value configured in the root `.env`, or a private key, appears
in the snapshot.

## Known biases (stated on every result)

1. **Survivorship and selection:** `m2-dev` was chosen on liquidity as of 2026-10-15. Names
   that were small earlier, or that later delisted, are mis-represented. Results are
   **development evidence only**.
2. **Next-open fills:** no queue position and no market impact beyond modelled slippage. LULD
   halts are not modelled beyond gaps.
3. **Exit quote timing:** stop exits are costed with the quote at the start of the exit bar.
4. **Floating point:** prices and P&L are float64, and stored results are rounded to 6
   decimals. Fees use Decimal.
