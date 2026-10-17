# M3 plan: deterministic ORB baseline and historical backtesting

Status: **approved 2026-10-16** with the changes recorded in "Approved decisions" at the end.
Those decisions override anything earlier in this file.

## Goal and non-goals

**Goal:** variant A (ORB, no gates) backtested on the frozen `m2-dev` universe with:

- realistic fills and costs;
- strict point-in-time discipline;
- walk-forward evaluation on development data;
- a locked final holdout, reserved for the M8 integrated evaluation, that M3 never reads;
- results in dollars and R, every run fully traceable.

**Non-goals:** Claude research (M4), Kronos (M5), the paper broker and live runtime (M6/M7),
and variant B–D comparisons (M8). M3 does build the pieces M7/M8 reuse: the pure strategy, the
risk sizing, and the per-signal outcome ledger.

## Inputs M3 builds on

| From M1/M2 | Used for |
|---|---|
| `universes` row `m2-dev` (`content_hash ecde41af…`) | The only symbol set. Loaded via `app.universe.store.load`. |
| `market_data.integrity.EligibleBarReader`, `lookback_window`, `check_window`, `registry_hash` | The only bar read path and the only way to take lookbacks. |
| `ParquetBarStore` (5-minute SIP, split-adjusted, regular session) | Read only through `EligibleBarReader`. |
| `AlpacaMarketData.get_quotes` (capped, half-open, truncation flag) | Quote fetches around signal and exit timestamps. |
| `core.calendar.MarketCalendar`, `engine.scheduler.DEFAULT_JOBS` | Session times, early closes, the `no_new_entries` (close − 30m) and `eod_liquidation` (close − 15m) anchors. |
| `db.repositories.ConfigSnapshotRepository` / `canonical_hash` | Content-addressed strategy, risk, cost and backtest config. |
| `core.ids.trade_intent_id` | Deterministic IDs for signals and trades. |
| ORB v1 definition in `docs/PHASE0_REVIEW.md` §A5 | Strategy rules, made definitive in `docs/TRADING_STRATEGY.md`. |

## Architecture (new packages under `backend/app/`)

```
strategies/  orb.py        pure ORB: OrbConfig, OrbDayState, on_bar() -> Decision, manage() -> StopUpdate | Exit
             indicators.py pure ATR14 and same-slot volume median, computed only on lookback_window() output
risk/        sizing.py     pure sizing: risk %, stop-distance bounds, slot cash, settled cash, liquidity cap
             limits.py     daily loss limit, max positions, one entry per symbol per day
backtest/    view.py       PointInTimeView: the bars a decision at time T may see (end <= T); raises on future access
             fill_model.py next-open entry with limit check, stop/gap fills, forced flatten, stop-first rule
             costs.py      half-spread, slippage bps, SEC fee and FINRA TAF on sells (dated, configurable)
             quotes.py     QuoteCache: fetch and cache SIP quotes only in windows before signal and exit times
             engine.py     per-symbol replay -> signal ledger; portfolio simulation -> trades and equity
             runner.py     StrategyRunner: the single driver shared by backtest and the future live runtime
             data_access.py ResearchDataAccess: EligibleBarReader + holdout guard (the only data entry point)
experiments/ walkforward.py fold generation, predeclared grid, train-only selection
             holdout.py    locked holdout definition and the one-time evaluation path
analytics/   metrics.py    $ and R metrics, drawdowns, cost breakdown, deterministic bootstrap CIs
```

**Pure core:** `strategies/` and `risk/` are synchronous and do no I/O. `StrategyRunner` feeds
them completed bars and quotes through an injected `Clock`. The backtester uses it now; M7's
live engine will use the same runner, so one implementation serves both.

### Strategy (ORB v1; every parameter is in `OrbConfig`)

**Opening range and signal**

- **Opening range:** the 09:30 bar (high = ORH, low = ORL). If that bar is missing, the symbol
  does not trade that day (reason `no_opening_range`).
- **Signal bars:** completed bars whose close falls between 09:40 and `no_new_entries`
  (15:30, or 12:30 on early-close days).
- **Trigger:** all of the following.
  - `close > ORH × (1 + 0.0005)` and `close > open`.
  - `volume ≥ 1.5 × median(volume)` of the same time slot over the prior 20 sessions.
    - The median comes from `lookback_window` within the current integrity segment.
    - At least 15 of the 20 slots must be present, or there is no signal (`insufficient_slot_history`).
    - Missing slots are never filled.
  - Quoted spread at decision ≤ 0.30%.
  - No earlier entry in this symbol today.

**Entry, stop and size**

- **Entry:** a marketable limit at `ask × 1.001`.
  - The fill is the next bar's open plus half the spread plus slippage.
  - There is no fill if that open is above the limit, or if the next bar is missing.
- **Stop:** `ORL − $0.01`.
  - The trade is rejected if the stop distance is below 0.2% or above 3.0% of entry.
  - The stop is never moved closer to increase size.
- **Size:** `floor(0.0025 × equity / (entry − stop))`, capped by slot cash (equity ÷ max
  positions), settled cash (`cash_t1`) and 1% of the signal bar's volume. Fewer than 1 share
  means rejected.

**Trailing stop and exit**

- **Trailing:** once a completed bar's high is at least entry + 1R, the stop moves to
  breakeven. After that it is `max(stop, highest close − 1.0 × ATR14(5m))`.
  - Updates use completed bars only, apply from the next bar, and never lower the stop.
  - ATR uses `lookback_window` and so never spans an integrity boundary.
- **Exit:**
  - **Stop hit:** fills at `min(open, stop) − slippage` on a gap.
  - **Stop first:** if one bar touches both the stop and a new trailing level, the stop is evaluated first.
  - **Forced flatten** at the `eod_liquidation` bar open (15:45, or 12:45 on early-close days).
    If that bar is missing, the exit is the next available bar's open. If none is left, it is
    the last bar's close, flagged `forced_exit_fallback`.
- **Portfolio limits:**
  - At most 2 concurrent positions.
  - A daily loss limit of 1% of start-of-day equity (realized plus marked) blocks new entries.
  - Simultaneous signals are ordered by universe rank, then symbol, so the order is deterministic.

### Costs (`CostConfig`, hashed into every run; three scenarios are mandatory)

- **Spread:** half the spread, taken from the last SIP quote at or before the decision or exit
  time.
- **Slippage:** default 5 bps on entry, 5 bps on normal exits and 10 bps on stop fills.
- **Regulatory fees:** a **date-versioned schedule**. Each sell uses the SEC Section 31 rate
  and the FINRA TAF (per share, with its cap) in force on that trade's date, never one current
  value for the whole dataset. Commission is $0.
- **Scenarios:** every run reports **optimistic, baseline and conservative** costs. Baseline
  slippage is 5 / 5 / 10 bps (entry, normal exit, stop exit) with the full half-spread.
  Walk-forward selection uses baseline only.
- **Missing exit quote:** the exit spread falls back to the 0.30% maximum and is flagged
  `cost_fallback`. The trade is never left cost-free.
- **Missing entry quote:** the signal is rejected (fail closed).

### Quotes: fetched and cached only around relevant timestamps

- **What is fetched:** for each candidate signal (trigger met before the spread check) and each
  simulated exit, `QuoteCache` looks for the last valid two-sided SIP quote at or before T.
  - It tries `[T − 1 s, T]` first, then the full allowed window.
  - **Entry: at most 15 s old,** otherwise the entry is rejected.
  - **Exit: at most 30 s old,** otherwise the conservative fallback spread is used.
- **Batching:** symbols sharing a timestamp go in one multi-symbol request.
- **Cache:** only the resulting quote snapshot, never the raw quote stream. It is one
  insert-only row per (symbol, T, maximum age), including negative results, in Postgres
  `quote_snapshots`. Reruns are offline and deterministic. The quote actually used (`ts`, bid, ask) is stored on each
  signal and trade row.
- **Never bulk-downloaded:** no quote is fetched outside these windows. A test counts the
  requests.

### Lookahead prevention

- **Event-ordered replay:** a decision at time T sees only bars with `end ≤ T` (enforced by
  `PointInTimeView`) and quotes with `ts < T`.
- **Fills happen after the decision:** at the next bar's open or later.
- **Cross-day features exclude the current day:** the slot volume median comes from prior
  sessions only.
- **Dedicated tests:** future-mutation invariance, truncation equivalence and input-order
  invariance (listed below).
- **Universe selection is a documented exception.** `m2-dev` was selected with 2026-10-15
  information. That is lookahead in *selection* (survivorship), and every report carries the
  DEVELOPMENT warning.

### Walk-forward and locked holdout (recommended geometry: see decisions)

- **Holdout:** sessions **2026-04-16 → 2026-10-15** (about 6 months), reserved for the M8
  integrated evaluation.
  - Defined in code (`experiments/holdout.py`) and reviewed in git.
  - `ResearchDataAccess` refuses any read that touches it, and M3 has no override.
- **Development period:** 2024-10-16 → 2026-04-15 (about 375 sessions).
- **Walk-forward:** rolling, 6 months train / 2 months test, stepping 2 months. That gives 6
  out-of-sample folds covering about 12 months.
  - Each window gets 20 sessions of warm-up from the data before it. Warm-up never reaches into
    the holdout.
- **Predeclared grid** in a committed file, about 8 configs: breakout buffer {5, 10 bps} ×
  volume multiplier {1.5, 2.0} × trailing ATR multiple {1.0, 1.5}.
  - Selection on train: highest net expectancy in R, with at least a minimum number of trades.
  - Every config tried is recorded and reported, so the multiple-testing burden stays visible.
- **No holdout evaluation path in M3.** The one-time evaluation (with its append-only record)
  is built in M8. Until then, the walk-forward out-of-sample folds are the evidence.

### Persistence and provenance

- **Migration `0004`:**
  - `backtest_runs`: id, kind (`dev` | `walkforward_fold` | `holdout`), status, range, universe
    `content_hash`, boundary `registry_hash`, config hash (a row in `config_snapshots`), git
    SHA, data provenance (bar ingestion id, quote-cache manifest hash), metrics JSON, artifact
    sha256s, `results_hash`. The row is immutable once finished (trigger).
  - `walkforward_runs` and folds: grid hash, per-fold selection and out-of-sample metrics.
  - `quote_snapshots`: insert-only quote cache (see Quotes).
- **Run guards:** a run refuses to start without the four hashes. It also refuses if the git
  tree is dirty, unless `--allow-dirty` is passed, which stamps the run `non_reproducible`.
- **Artifacts:** trades and the per-signal ledger are written as Parquet under
  `data/backtests/<run_id>/` (git-ignored), with their sha256 recorded in the run row.

### Reporting ($ and R) and UI

- **Metrics:**
  - trades, win rate;
  - expectancy, total and standard deviation in R;
  - net and gross P&L in dollars, with costs split into spread, slippage and fees, and costs as a
    share of R;
  - profit factor;
  - maximum drawdown in dollars and in R;
  - exposure;
  - per-fold, per-year and per-symbol breakdowns;
  - deterministic bootstrap confidence intervals.
- **Two views:**
  - **Signal ledger:** every signal, each with a fixed 1R risk unit and no capacity limits.
    This gives a larger sample and is the M8 foundation.
  - **Portfolio simulation:** the $3,000 virtual capital with real capacity limits.
- **API:** `GET /api/backtests`, `/api/backtests/{id}`, `/api/walkforward/{id}`.
- **UI:** an Analytics page (the "M3" nav entry) with:
  - runs, provenance hashes and fold results;
  - $ and R metrics and an equity curve;
  - holdout status shown as "locked, not evaluated";
  - the DEVELOPMENT and survivorship warning on every result.

## Tests

| Area | Tests |
|---|---|
| Strategy rules (unit) | OR from the 09:30 bar. Missing OR bar → no trades. Each trigger condition on its own: buffer, `close > open`, volume against slot median, fewer than 15 slots → no signal, spread too wide or no quote → reject, one entry per symbol per day. Signal window on regular and early-close days. Stop at ORL − 0.01 and the distance bounds. |
| Sizing and limits (unit) | Floor rounding, slot-cash, settled-cash (`cash_t1`) and 1%-of-volume caps; fewer than 1 share rejected. Max 2 positions. Daily loss limit. Deterministic ordering of simultaneous signals. |
| Fills and costs (unit) | No fill when the next open is above `ask × 1.001`; no fill when the next bar is missing. Half-spread and slippage applied. Gap-through stop fill. Stop-first when a bar touches both levels. Forced flatten at 15:45 and 12:45, with the missing-bar fallback. SEC/TAF fees, the TAF cap and the fee dates. `cost_fallback` flagged. |
| Trailing (unit) | Breakeven at +1R high. ATR trail on completed bars only; never lowered; effective from the next bar. |
| Integrity boundaries | FIG and GRML bars before their boundary never reach the strategy. CTVA: no slot median, ATR or other window includes bars from both 2026-09-30 and 2026-10-01, and CTVA cannot signal until 20 post-boundary sessions exist. An architecture test (AST import scan) asserts that `backtest/`, `strategies/` and `experiments/` never import `ParquetBarStore` or call the raw `read`. |
| Missing bars | Synthetic gaps: outputs contain no synthesized bars, and gap counts are unchanged. Indicators skip gaps without filling them. |
| Lookahead | Future-mutation invariance: changing any bar or quote after T leaves every decision at or before T unchanged. Truncation equivalence: a run cut at T matches the full run up to T. Input-order invariance. `PointInTimeView` raises on future access. Quote lookups never return `ts ≥ T`. |
| Shared logic | A streaming harness (bars one at a time through `StrategyRunner` with a stepped `Clock`) produces exactly the same decisions as the batch backtest. |
| Determinism | Golden-file test on a fixed synthetic dataset: two runs give byte-identical artifacts and the same `results_hash`. |
| Quote cache | A fake provider counts requests: only signal and exit windows are fetched, simultaneous timestamps are batched, and a rerun makes zero requests. |
| Walk-forward / holdout | Folds are contiguous and train precedes test. No fold, warm-up or grid evaluation touches the holdout (the guard raises, with no override). Selection uses train metrics only. Changing test-fold data cannot change that fold's selected config. |
| Provenance | Every persisted run has the universe hash, registry hash, config hash and git SHA. A dirty tree is refused or stamped. A finished run is immutable. |
| Metrics | Hand-computed fixtures for expectancy, profit factor, drawdown in dollars and R, and the cost breakdown. |
| Integration / e2e | Run persistence and API payloads. The Analytics page shows the DEVELOPMENT warning, the provenance hashes, $ and R metrics, and "holdout locked". |
| Live (`-m alpaca`) | A quote-window fetch at a real past signal time returns quotes with `ts < T` and a valid spread. |

## Definition of done

1. All tests above are green and `scripts/check.ps1` passes, including the live tests.
2. **A full ORB-A development run on `m2-dev`** (development period only) is persisted with all
   provenance hashes. A rerun gives the same `results_hash`.
3. **Walk-forward over the development period** with the predeclared grid is completed. The
   report gives per-fold out-of-sample results in dollars and R, net of modeled costs, with the
   cost breakdown and the number of configs tried.
4. **The holdout was never read:** no read range reaches 2026-04-16, and the guard has no
   override.
5. **Docs:** `docs/TRADING_STRATEGY.md` (definitive ORB v1) and `docs/BACKTESTING.md` (fill and
   cost model, quote policy, lookahead rules, walk-forward and holdout protocol, known biases).
6. **A results report to you,** then a commit only after your approval.

## Known biases to state in every report

- **Survivorship and selection:** the universe was chosen on liquidity as of 2026-10-15. This
  is the largest bias; results are development evidence only.
- **Split-adjusted bars:** pre-split share counts are in post-split units. Dollar P&L and R are
  unaffected, but per-share fees and integer rounding are slightly misstated before splits.
- **Paper-style fills:** next-open fills plus modeled costs. No queue position or market impact
  beyond slippage. LULD halts are not modeled beyond gaps.
- **Fee schedule:** SEC and TAF rates are the configured historical values, not exact
  per-trade fees.

## Approved decisions (2026-10-16)

1. **Holdout:** 2026-04-16 → 2026-10-15, **reserved for the final integrated evaluation in
   M8.** M3 and M5 must not read or evaluate it. M3 builds only the read guard (no override);
   the evaluation path comes in M8. Until then, walk-forward out-of-sample folds are the
   evidence.
2. **Walk-forward:** rolling 6-month train / 2-month test, stepping 2 months. Parameter
   selection uses only the training portion of each fold. Test-fold results never influence
   that fold's configuration: only the selected config is evaluated on the test window.
3. **Costs:** baseline slippage of 5 bps entry, 5 bps normal exit and 10 bps stop exit.
   **Cost sensitivity is mandatory:** every run reports optimistic, baseline and conservative
   scenarios.
4. **Regulatory fees:** a date-versioned SEC Section 31 and FINRA TAF schedule, applied by trade
   date.
5. **Entry quote freshness:** at most **15 s**. With no valid two-sided quote at or before the
   decision time within that threshold, the entry is rejected. The conservative fallback for a
   missing exit quote stays.

## Post-results decisions (2026-10-17)

1. **Selection rule unchanged.** The predeclared rule stays: highest training expectancy, at
   least 50 trades, always selects. M3 is preserved exactly as the original baseline, even
   though all 8 configs were negative in every training window.
2. **Stand-aside option deferred.** "Stand aside unless the training confidence interval is
   above zero" is documented as a separate future experiment
   ([BACKTESTING.md](BACKTESTING.md)). It is not applied retroactively to M3 results.
3. **Funnel label correction is reporting only.**
   - The API and Analytics page show the portfolio funnel in evaluation order. Capacity runs
     before entry checks, so the stored `passed_entry_checks` is not a stage count.
   - Stored metrics and results hashes are unchanged.
