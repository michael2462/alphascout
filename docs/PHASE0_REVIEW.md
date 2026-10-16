# AlphaScout AI — Phase 0 Review, Architecture & Phase 1 Plan

> Status: approved 2026-10-16, including user corrections (Kronos cutoff unverified; no assumed edge; one shared pre-AI universe for A–D).

## Context

The user wants to build **AlphaScout AI**, a paper-trading-only research platform for US equities. Its goal is to test scientifically whether Claude research and Kronos forecasting improve a deterministic Opening Range Breakout (ORB) intraday strategy. The workspace is empty, so this is a greenfield project. The spec (§60) asks for these, in order:

- **A** — a critical review
- **B** — verification of current technology
- **C** — the architecture
- **D** — milestones
- **E** — external requirements
- **F** — Kronos validation
- **G** — the Phase 1 plan, then incremental implementation with verified test results

**Decisions confirmed with the user:**
- **Repo location:** `C:\dev\alphascout`. It moves out of OneDrive because of the non-ASCII path and sync churn on volumes and `node_modules`.
- **Market data:** the free Alpaca Basic plan first, upgrading to SIP ($99/mo) before live results count as evidence.
- **Research model:** Claude **Opus 5.5** (`claude-opus-5-5`) by default, configurable.

**Host machine** (checked read-only):

| Item | What is installed |
|---|---|
| CPU | i9-13900H, 20 threads |
| RAM | 16 GB |
| GPU | RTX 4060 Laptop, 8 GB |
| Languages | Python 3.12.10, Node 24.13 / npm 11.19 |
| Tooling | Docker 29.7 with Compose v5.5, git 2.49 |
| Not installed | `uv`, `psql` (Postgres will run in Docker) |

---

## A. Critical Review of the Spec

### A1. Financial and statistical problems (most important)

1. **Statistical power is the main threat to the project's purpose.**
   - With at most 2 positions per day, the system takes about 250–400 trades a year.
   - Telling apart a 0.1R expectancy difference when each trade has a standard deviation of about 1R needs roughly 800 or more trades per arm. Comparing variants A–D on executed trades alone would take years.
   - **Fix:** a *counterfactual signal ledger*. Every ORB signal on the scanned universe is logged with the gate decision of every variant (A/B/C/D). Each signal's outcome is then simulated nightly from real bars. Only one variant actually trades.
   - **Pipeline invariant:** Quantitative Universe (deterministic, pre-AI) → ORB signals → independent Claude gate and Kronos gate → A/B/C/D comparison.
     - A = no gate; B = Claude gate; C = Kronos gate; D = both gates.
     - Claude never selects or ranks the universe that the ORB baseline sees.
     - A test asserts that all variants receive an identical universe and an identical signal set for each session.
   - This gives *paired* comparisons on the same signals and roughly 10× the sample size. Backtests should likewise run ORB on a broad universe, not just the top-2 watchlist.
2. **Spreads and slippage dominate at $3k with $7.50 of risk per trade.**
   - Example: a 25-share position on a $20 stock with a 0.10% spread costs about $0.50 per round trip, roughly 7% of R before any slippage.
   - The edge has to clear that hurdle. Every metric is reported in **R and in dollars, net of modeled costs**.
3. **AI and infrastructure costs are tracked from day one; economics come later.**
   - Opus research is estimated at roughly $1–5 a day, to be measured in `cost_ledger`.
   - **There is currently no evidence of any trading edge**, so no edge is assumed.
   - Claude's value is measured in R per trade, which does not depend on account size.
   - Break-even economics (net of AI and infrastructure cost, and break-even account size) are derived **only after measured trading results exist**.
4. **Point-in-time leakage affects Kronos too, not just Claude.**
   - The Kronos pretraining data cutoff is **not verified** from a primary source. The paper was posted on 2025-08-02.
   - Until the cutoff is verified, **Kronos is evaluated only on data from August 2025 onward**, which is a conservative clean period. An earlier test period is allowed only after the cutoff is confirmed from the paper or the authors.
   - Claude's own knowledge cutoff contaminates historical research in the same way, so Claude is evaluated **prospectively only**. Historical Claude runs, if any, are flagged as `contaminated`.
5. **Paper fills are optimistic.**
   - Alpaca paper does not simulate slippage, market impact, queue position or fees, and it does not check order size against NBBO size. It fills against the real-time NBBO, which is IEX-only for paper-only accounts.
   - So AlphaScout keeps its own **cost-adjusted shadow P&L** next to the broker P&L, and treats the cost-adjusted figure as the result that counts.
6. **The $3,000 capital is virtual.**
   - New Alpaca paper accounts start at $100k.
   - AlphaScout enforces a **virtual capital ledger** of $3,000 (configurable from $1k to $5k). Sizing uses `min(virtual equity, broker buying power)`.
   - The paper account must be dedicated to AlphaScout. Any position the system does not recognize raises an alert and is not managed.
7. **Cash-account settlement realism.**
   - The spec mentions "settled cash". In a real cash account, re-using unsettled same-day sale proceeds and then selling again creates good-faith violations.
   - Add a configurable `account_model: cash_t1 | margin_nolev`. The default is `cash_t1`: daily buying capacity equals settled cash at the open.
8. **The PDT rule changed.**
   - The SEC approved FINRA's amendments to Rule 4210 on 2026-04-14, effective 2026-06-04. They replace the $25k pattern-day-trader rule with an intraday margin standard. Brokers may phase this in until 2027-10-20.
   - This does not matter for paper trading. It does matter for any future live discussion, so it is documented, not implemented.
9. **Volume confirmation on the free plan is noisy.**
   - IEX carries a small share of consolidated volume, so live IEX relative volume is not comparable to backtests on SIP data.
   - Live signals on IEX are tagged `feed=iex`, and their results stay separate from SIP-era evidence.
10. **Risks not modeled in the spec.**
    - LULD trading halts: a stop cannot fill during a halt.
    - Gaps through stops.
    - Stale quotes at 09:30.
    - Split-adjusted history.
    - Delisted symbols, causing survivorship bias, because Alpaca's asset list is current-only.
    - All of these must be modeled or documented as known biases.

### A2. Technical weaknesses and incorrect assumptions

- **Kronos context.**
  - The spec says inputs longer than 512 are "truncated" by the predictor. That is only partly true: the tokenizer encodes the full input, and **normalization statistics come from the full DataFrame passed in**, while only the last 512 tokens are used in generation.
  - We must pass **exactly** the intended lookback, at most 512 bars. See F.
- **"512 × 5 min ≈ 42.7 h"** is about 6.6 regular sessions of 78 bars each. At the 09:35 decision, the context has one bar of the current day and about 6.5 prior days, joined across overnight gaps.
- **Kronos sampling is stochastic** (`T=1.0`, `top_p=0.9`, `torch.multinomial`). Reproducibility requires a fixed seed per request, logged with the output. GPU kernels may still be non-deterministic, so we store outputs rather than relying on reruns.
- **Kronos is not a pip package.** It is imported as the repo's `model` module. Its `requirements.txt` pins `pandas==2.2.2`, `huggingface_hub==0.33.1` and others. It runs in its **own container and environment** (see C), which is the one justified split from the monolith.
- **"Protective stops established immediately"** needs Alpaca's **OTO** order class: an entry plus a `stop_loss` leg. Bracket orders *require* a take-profit leg, which the spec doesn't want. Trailing via `replace` of the stop leg must be verified on paper in M6.
- **Alpaca `trailing_stop` orders** don't trigger outside regular hours. That is fine, but V1 trails in our own code on completed bars by replacing the stop leg, so the logic stays identical to the backtest.
- **Using Claude's web search makes research non-reproducible.** Results aren't point-in-time and can't be replayed.
  - **V1 gives Claude a frozen input bundle with no tools.** The bundle holds Alpaca/Benzinga news with `created_at` before the run time, SEC EDGAR filings, and computed market metrics.
  - The bundle is stored and hashed. Claude must cite bundle item IDs, and a validator rejects any URL or number that isn't in the bundle.
  - Claude **never outputs market-data fields**: price, RVOL and spread are merged in by code. Web search can be a later experiment.
- **Opus 5.5 API specifics.**
  - Forced `tool_choice` returns 400, so we use `messages.parse()` with structured output.
  - Thinking can't be disabled, so effort is set explicitly (`medium`).
  - We must handle `stop_reason="refusal"`, with server-side `fallbacks` enabled and the *actually served model* recorded per run.
- **Single-writer safety.** The spec doesn't stop two engine instances from trading at once. Add a Postgres advisory-lock leader lease.
- **Laptop as the trading host.** Sleep, Windows Update reboots and Wi-Fi drops are real failure modes. Restart recovery (§23) mitigates them, but unattended operation eventually needs an always-on host (see E).
- **Market-data timing.** Alpaca bar timestamps are bar *start*. A bar becomes "available" at its end plus measured latency. Missing IEX minutes are *not* zero volume.

### A3. Unnecessary complexity for V1

- **Eight dashboard screens, WebSockets everywhere, and shadcn polish** before any strategy has proven anything.
  - Build Overview plus a status shell in Phase 1.
  - Build each screen only when its backend exists (the spec's "never fake functionality" rule supports this).
  - Use polling (2–5 s) until live trading; then add one WebSocket channel.
- **APScheduler plus a separate web process.** One `engine` process owns the scheduler, trading loop and broker stream. The `api` process is read-mostly and sends commands through a DB-backed command table.
- **Storing all bars in Postgres.** Historical bars go in **Parquet + DuckDB**; Postgres holds operational and audit data only.

### A4. Missing requirements (to add)

- Counterfactual signal ledger and paired variant evaluation (A1.1).
- Virtual capital ledger and settlement model (A1.6, A1.7).
- Config versioning:
  - every run, signal and trade references an immutable `config_snapshot` hash;
  - strategy code is versioned by git SHA;
  - the Kronos model is pinned by HF revision and repo commit.
- A single append-only `events` table as the audit spine, keyed by `trade_intent_id`, `order_id`, `symbol` and `experiment_id`.
- Decimal arithmetic for money and quantities; integer shares only in V1. All timestamps are UTC `timestamptz`, with ET only at the edges.
- Precise definitions of the daily loss threshold (realized + unrealized ≤ −1% of start-of-day equity) and of "stale data" (a configurable maximum age per feed).
- A data-retention and backup plan for Postgres and Parquet.

### A5. Precise ORB v1 definition (to be finalized in TRADING_STRATEGY.md; all parameters configurable)

**Bars and opening range**
- Bars are 5-minute regular-session bars. Bar `[t, t+5m)` is usable only at `t+5m + latency`.
- The opening range is the 09:30 bar: ORH is its high and ORL its low.

**Signal**
- **Signal bar:** any completed bar whose close falls between 09:40 and 15:30.
- **Trigger:** all of the following must hold:
  - `close > ORH × (1 + 0.0005)`
  - `close > open`
  - `volume ≥ 1.5 × median(volume of the same time slot over the prior 20 sessions)`
  - quoted spread at decision ≤ 0.30%
  - no prior entry in this symbol today

**Entry and stop**
- **Entry:** a marketable limit order at `ask × 1.001`.
  - In backtests it fills at the next bar's open plus half the spread plus slippage in basis points.
  - If that next open is above the limit, there is no fill.
- **Stop model v1:** `ORL − $0.01`.
  - Reject the trade if `(entry − stop)/entry` is below 0.2% or above 3.0%.
  - The stop is **never moved closer to increase size.**
  - An ATR-based stop is an experiment variant.

**Size**
- Shares = `floor(0.0025 × equity / (entry − stop))`, then capped by:
  - per-slot cash (equity ÷ max positions)
  - settled cash
  - liquidity (≤ 1% of the signal bar's volume)
- If the result is below 1 share, the trade is rejected.

**Trailing stop and exit**
- **Trailing:** once a completed bar's high is at least entry + 1R, the stop moves to breakeven. After that it is `max(stop, highest close − 1.0 × ATR14(5m))` on completed bars only, and it never moves down.
- **Exit:** whichever comes first:
  - the stop is hit
  - 15:45 forced flattening: a marketable limit order, escalating to a market order at 15:50
  - an emergency action

**Backtest fill rules**
- A gap through the stop fills at `min(open, stop) − slippage`.
- If one bar touches both the stop and a new trailing level, the stop is evaluated first, which is the conservative choice.

---

## B. Technology Verification (checked 2026-10-16)

| Item | Status | Changes or notes |
|---|---|---|
| **Anthropic API** | Current default model `claude-opus-5-5` ($4/$20 per MTok, 1M context). Also `claude-sonnet-5-5` ($2/$10) and `claude-haiku-5-5` ($0.10/$0.50). | Opus 5.5 rejects `budget_tokens` and disabled thinking (400); effort defaults to `medium`. Forced `tool_choice` returns 400. Structured output uses `output_config.format` / `messages.parse()`. Handle the `refusal` stop reason. Web search tool is `web_search_20260209`. Prefill removed. |
| **Alpaca Paper** | Endpoint `https://paper-api.alpaca.markets`; separate keys from live; new accounts start at $100k; paper accounts are created and deleted from the dashboard. | Not simulated: slippage, market impact, queue position, price improvement, regulatory fees, dividends. Partial fills **are** simulated (~10% random). Order size is not checked against NBBO. Paper-only accounts get IEX data only. |
| **Alpaca orders** | Order types: market, limit, stop, stop_limit, trailing_stop. Order classes: simple, bracket, OCO, OTO. | Bracket requires both legs, so we use **OTO + stop_loss**. Trailing stops are regular-hours only. Statuses include `new`, `accepted`, `pending_new`, `partially_filled`, `filled`, `canceled`, `expired`, `rejected`, `replaced`, `pending_cancel` / `pending_replace`, `done_for_day` — so our lifecycle state machine must map **more states than the spec lists**. `client_order_id` length and idempotency rules are not stated in the docs; verify empirically in M6. |
| **Alpaca market data** (docs updated 2026-10-06) | Basic (free): real-time IEX only, SIP history since 2016 except the **latest 15 minutes**, 30 WebSocket symbols, 200 calls/min. Algo Trader Plus ($99/mo): full SIP, unlimited symbols, 10k calls/min. | The free plan is fine for backtests (SIP history plus historical quotes for spread at signal time). Live paper on IEX is a documented limitation. |
| **Alpaca News** | Benzinga news back to 2015, with REST and a WebSocket stream. | Gives timestamped news for point-in-time research bundles. Plan entitlement and field list must be verified in M3 (the docs page didn't state them). |
| **Kronos repo** | Active, MIT license. Accepted at AAAI 2026 (2025-11-10). Fine-tuning scripts added 2025-08-17. Paper arXiv 2508.02739. | Requires Python ≥ 3.10. Fine-tuning example uses Qlib on Chinese A-shares; the repo itself calls that pipeline a non-production demo. |
| **Kronos HF models** | mini, small and base are public. **large (499.2M) is still not public.** | Matches the spec. Details in F. |
| **Independent Kronos evidence** | No direct replication on US intraday equities was found. One secondary study of a *simplified Kronos-like* pipeline on a single futures instrument found no statistically significant out-of-sample accuracy. | The spec mentions "reports of weak US equity results"; I could not confirm them. Treat Kronos as unproven either way, so the baseline comparisons (§41) are mandatory. |

---

## C. Proposed Architecture

### C1. Processes (Docker Compose)

```
frontend (Vite/React, dev server or nginx)
   │ HTTP (REST, polling → later 1 WebSocket)
api  (FastAPI, read-mostly, writes only to `commands` + settings)
   │ Postgres
engine (single leader via pg advisory lock): scheduler, scanner, research orchestrator,
        strategy runtime, risk engine, OMS, broker stream, reconciliation, reports
   │ HTTP (internal only)
kronos-worker (separate image: torch + pinned Kronos commit + HF cache volume; GPU optional)
postgres (operational + audit)        data/ volume: Parquet bars (DuckDB reads)
```

**Why the engine is separate from the api:** a UI or API crash or redeploy must never interrupt position management. Commands (pause, stop-new-trades, liquidate) flow from the api into a `commands` table, which the engine polls every second.

**Why the Kronos worker is separate:** conflicting pinned dependencies, the size of torch, and AlphaScout must keep running when Kronos is down (fail-closed only for variants that require Kronos).

### C2. Backend package layout (`backend/app/`)

```
core/        clock.py (injectable Clock), calendar.py (sessions/holidays/early close),
             money.py (Decimal helpers), ids.py (deterministic intent/client_order ids), errors.py
config/      settings.py (pydantic-settings; PAPER-ONLY validator), strategy/risk config models,
             snapshot.py (immutable hashed config snapshots)
domain/      pure Pydantic models: Bar, Quote, Signal, TradeIntent, Order, Fill, Position,
             RiskDecision, ResearchCandidate, Prediction
market_data/ provider.py (Protocol), alpaca.py, parquet_store.py, freshness.py
broker/      provider.py (Protocol), alpaca_paper.py, guard.py (endpoint allowlist + account check)
research/    bundle.py (point-in-time input bundle), claude_agent.py, validators.py, schemas.py
predictions/ provider.py (Protocol), kronos_client.py (HTTP to worker), baselines.py
strategies/  base.py (pure: state + completed bar → signals), orb.py, stops.py, trailing.py
risk/        engine.py (pure checks → RiskDecision with reasons), limits.py
execution/   oms.py (intent→order state machine, outbox), reconciliation.py, emergency.py
backtest/    engine.py (event replay with the SAME strategies/risk), fill_model.py, costs.py
experiments/ variants.py (A–D gates), counterfactual.py (signal ledger outcomes), walkforward.py
analytics/   metrics.py, prediction_metrics.py, reports.py
scheduler/   jobs.py (calendar-aware job registry)
db/          base.py, models/, repositories/, migrations/ (Alembic)
api/         routers: health, status, config, research, predictions, trading, analytics,
             experiments, journal, commands
obs/         logging.py (structlog JSON + secret redaction), events.py (audit event writer)
```

**Key rule:** `strategies/`, `risk/`, `backtest/fill_model` and `experiments/variants` are **pure and synchronous**, with no I/O. The live engine and the backtester drive the *same* functions through a `Clock` and an event stream. That is how one strategy implementation is shared between backtest and live.

### C3. Core interfaces (Python `Protocol`s)

- **`MarketDataProvider`**
  - `get_bars(symbols, timeframe, start, end, feed)`
  - `get_latest_quote(symbol)`
  - `stream_bars(symbols)`
  - `get_clock()`, `get_calendar(start, end)`, `get_assets()`
  - Every payload carries `provider`, `feed`, `as_of` and `received_at`.
- **`BrokerProvider`**
  - `get_account()`, `get_positions()`, `get_orders(status)`
  - `submit_order(OrderRequest)`, `cancel_order(id)`, `replace_order(id, ...)`
  - `get_order_by_client_id(cid)`, `stream_trade_updates()`
- **`ResearchProvider`**: `run(bundle: ResearchBundle) -> ResearchRun`. The status is `ok`, `insufficient_data` or `failed`, and the run stores tokens, cost and served model.
- **`PredictionProvider`**: `predict(PredictionRequest) -> Prediction`. Implementations: `KronosPredictionProvider`, `PersistenceBaseline`, `MomentumBaseline`, `MABaseline`.
- **`Strategy`**: `on_bar(state, bar, ctx) -> list[Signal]`; `manage(position, bar) -> list[StopUpdate | Exit]`.
- **`RiskEngine`**: `evaluate(intent, RiskContext) -> RiskDecision(approved, reasons[], sized_qty)`. This is the only path to `OMS.submit`.

### C4. Live data flow

| Time (ET) | Step |
|---|---|
| 08:00 | The **deterministic quantitative scanner** builds the **candidate universe** from Alpaca data: price $5–$100, ADV ≥ 1M, gap and premarket activity, and the configured ranking and size cap. It is persisted with its config hash. **Claude has no influence on the universe.** For each universe symbol, a **ResearchBundle** is assembled (news before the cutoff time, EDGAR filings, metrics) and persisted with its hash. Claude scores **every symbol in the universe** as a pass/reject gate with its reasons. Validators drop uncited claims; an `insufficient_data` result counts as a gate rejection for variants B and D. |
| 09:00 | The universe is frozen. **The same universe is used by all of A/B/C/D.** Claude gate results are recorded per symbol. |
| Each completed 5-min bar | **(1)** Bars and quotes arrive and are checked for freshness. **(2)** The Kronos worker runs a batch prediction for the symbols in the universe; results are stored even when unused. The Kronos gate is computed independently of Claude. **(3)** The strategy emits signals, which are logged to the **counterfactual signal ledger** for every variant. **(4)** For the active variant: TradeIntent (deterministic id) → RiskEngine → OMS writes the intent and outbox row → broker OTO entry with stop leg → trade-update stream → fills → stop verification. |
| 15:30 | No new entries. |
| 15:45 | Forced liquidation. |
| 16:15 | Reconciliation, then the daily report. The report includes "what would A/B/C/D have done", using the counterfactual ledger and the backtest fill model. |

### C5. Reliability rules

- **Idempotency**
  - `trade_intent_id = sha256(strategy_version, variant, symbol, session_date, signal_bar_ts)`, with a unique constraint.
  - `client_order_id` is derived from it.
  - On a timeout, the order is looked up by `client_order_id` *before* any retry. Orders are never replayed blindly.
- **Stop fail-safe**
  - The entry is OTO with a stop leg.
  - If, after a fill, the stop leg isn't confirmed active within N seconds (default 5), retry once. If it still isn't active, send a market sell to flatten, emit a CRITICAL risk event, and block new entries for the rest of the day.
- **Restart**
  - Acquire the leader lock.
  - Fetch the account, positions and open orders.
  - Reconcile against the local intents and orders.
  - Rebuild position state.
  - Verify that every position has a live stop; if not, apply the fail-safe.
  - Only then resume.
- **Fail closed:** any missing input yields a risk rejection with a reason code. There is no default-to-buy path anywhere.
- **Paper-only guard**
  - The settings validator accepts exactly the paper base URL.
  - The broker guard rechecks the URL and verifies the account is paper at startup (the exact field or prefix to use will be confirmed in M6).
  - The codebase contains no live URL constant. A CI test greps for one.

### C6. Database strategy

**Postgres 16** with SQLAlchemy 2 and Alembic. Money uses `NUMERIC(18,6)`, timestamps `timestamptz` in UTC.

| Area | Tables |
|---|---|
| Config | `config_snapshots` (hash, json, git_sha), `experiments`, `experiment_variants` |
| Research | `research_runs` (bundle_hash, model, served_model, tokens, cost, status), `research_bundle_items`, `research_candidates` |
| Prediction | `prediction_runs` (model, hf_revision, repo_commit, seed, input_start/end, latency) |
| Trading | `strategy_signals` (the counterfactual ledger: one row per signal × variant gate result), `trade_intents`, `risk_decisions`, `orders`, `order_events`, `fills`, `positions`, `stop_changes` |
| Ops | `commands`, `bot_state`, `portfolio_snapshots`, `daily_reports`, `cost_ledger` |
| Audit spine | `events` (append-only: type, severity, ts, symbol, trade_intent_id, order_id, experiment_id, payload jsonb) |
| Backtest | `backtest_runs`, `backtest_trades`, `experiment_results` |

**Bars:** `data/bars/{feed}/{timeframe}/symbol=X/year=YYYY/*.parquet`, read through DuckDB, with only a manifest table in Postgres.

---

## D. Development Milestones

Each milestone ends with tests run and the actual output shown. The order changes from the spec in one place: **Claude research shadow-logging (M4) starts before the full experiment platform**, so prospective evidence starts accumulating early while the backtester matures.

| # | Milestone | Implements | Depends on | Tests | Definition of done |
|---|---|---|---|---|---|
| M1 | Core setup (Phase 1) | Repo, Docker Compose, settings with paper guard, calendar and clock, logging with redaction, DB with Alembic and the `events` table, api `/health` and `/status`, engine heartbeat with leader lock, frontend shell with PAPER banner and data-source badges | — | pytest unit + integration (Postgres), Playwright smoke | `docker compose up` gives healthy services; the UI shows PAPER TRADING and honest "unavailable" states; all tests green |
| M2 | Market data | `MarketDataProvider`, Alpaca adapter (IEX live, SIP history), Parquet store, backfill CLI, freshness tracking, gap handling, historical quotes for spread | M1, Alpaca keys | Unit (validation, gaps, timestamps); integration (real Alpaca, marked `@integration`) | 2 years of 5-min SIP bars stored for a universe; freshness visible in the UI |
| M3 | Backtester and ORB baseline (variant A) | Pure strategy, risk and fill model, cost model, metrics, walk-forward splits, locked holdout | M2 | Golden-file deterministic replay, lookahead tests (future-bar mutation must not change signals), sizing and stop unit tests | Same input gives byte-identical results; ORB-A report on development data |
| M4 | Claude research gate (shadow) | Bundle builder (Alpaca News, EDGAR); Opus 5.5 structured output scoring **every symbol of the fixed quantitative universe** as a gate, never selecting the universe; citation validator; cost ledger; research UI | M2, Anthropic key | Schema and validator unit tests (fabricated URL or number rejected), recorded-response tests, one live integration test | Daily run persisted with bundle hash and cost; `insufficient_data` path works |
| M5 | Kronos | Worker container (pinned commit and HF revision), exact-lookback windowing, seeded batch inference, baselines, prediction metrics, Predictions UI | M2 | Input validation (no NaN, exactly N rows, Series timestamps), determinism with a fixed seed on CPU, latency benchmark | Kronos vs. baselines report on post-2025-08 data; "Kronos unavailable" path verified |
| M6 | Paper broker and OMS | Alpaca paper adapter, order state machine (all Alpaca statuses), OTO stop, replace-based trailing, trade-update stream, reconciliation, idempotency | M1 | State-machine unit tests; failure tests with a fake broker (timeout, reject, partial fill, stop reject, disconnect); paper integration tests | Order round trip on paper with the stop verified; duplicate-intent test passes |
| M7 | Autonomous trading | Scheduler jobs, live strategy runtime, risk engine wiring, emergency controls, restart recovery, daily report | M3, M6 | E2E with simulated clock (research → signal → risk → order → fill → stop → exit → analytics); crash-and-restart test; database-outage test | Runs a full simulated day plus one supervised real paper day |
| M8 | Experiment platform | Counterfactual ledger outcomes, A/B/C/D paired comparison, walk-forward, Kronos promotion gate | M3–M7 | Metric correctness against hand-computed fixtures | Experiments screen backed by real runs |
| M9 | Stabilization | Remaining dashboard screens, documentation, performance, backup, operations runbook | all | Full suite, Playwright flows | Every doc matches the implementation |

---

## E. External Requirements

**Free**
- **Alpaca account** with a **dedicated paper account** and its paper API key and secret. No funding is needed. Check whether a new paper account can start with a chosen balance; the virtual ledger enforces $3k either way.
- **Alpaca Basic market data:** IEX real-time and SIP history, included. Alpaca/Benzinga news entitlement on Basic is to be confirmed in M4.
- **SEC EDGAR API:** free; requires a User-Agent string containing a contact email.
- **Hugging Face:** the public Kronos weights need no token. An optional token helps with rate limits. Download is about 100 MB.
- **Docker Desktop** (free for personal use; already installed), Git, and a **private GitHub repo**, used for backup since the repo is leaving OneDrive.
- **NVIDIA driver with WSL2 GPU support:** optional; Kronos-small runs on CPU too.
- **`uv`** (Python package manager), installed with `pip install uv` during M1.

**Potentially paid**
- **Anthropic API credits** (pay-as-you-go). Opus 5.5 daily research estimate is about $1–5 a day, roughly $20–100 a month; actual cost will be tracked in `cost_ledger`. Set a monthly spend limit in the Console.
- **Alpaca Algo Trader Plus**, $99/mo, before live paper results are treated as evidence.
- **Optional later:** an always-on host (a small VPS or mini-PC, about $5–20/mo) so trading doesn't depend on the laptop staying awake; alternative data providers if Alpaca proves insufficient.

**Hardware:** the i9-13900H, 16 GB RAM and RTX 4060 8 GB are sufficient. 16 GB is the tight resource with Docker, Postgres, Node and torch running together. Disk: about 5–20 GB for Parquet bars, depending on universe size and timeframe.

---

## F. Kronos Validation (repo `master` and HF, checked 2026-10-16)

| Assumption in spec | Verdict | Detail |
|---|---|---|
| Code and weights licensed MIT | ✅ Confirmed | Repo and HF model cards are MIT. |
| mini 4.1M / ctx 2048 / Tokenizer-2k | ✅ | `NeoQuasar/Kronos-mini`, `NeoQuasar/Kronos-Tokenizer-2k` |
| small 24.7M / ctx 512 / Tokenizer-base | ✅ | `NeoQuasar/Kronos-small`, `NeoQuasar/Kronos-Tokenizer-base` |
| base 102.3M / ctx 512 | ✅ | `NeoQuasar/Kronos-base` |
| large about 499M, not public | ✅ Still not public | 499.2M |
| Prediction API | ✅ Refined | `KronosPredictor(model, tokenizer, device=None, max_context=512, clip=5)`. `predict(df, x_timestamp, y_timestamp, pred_len, T=1.0, top_k=0, top_p=0.9, sample_count=1, verbose=True)`. `predict_batch(df_list, x_timestamp_list, y_timestamp_list, pred_len, ...)` requires equal lookback and equal `pred_len` across series. Returns a DataFrame of open, high, low, close, volume and amount indexed by `y_timestamp`. Device is auto-selected (CUDA, then MPS, then CPU). |
| Context truncation | ⚠️ Correction | The tokenizer encodes the **full** input. Truncation to the last `max_context` tokens happens only in the generation buffer. **Normalization uses mean and std over the whole DataFrame passed in**, so AlphaScout must pass exactly the intended lookback (at most 512 rows) itself. |
| Required columns | ✅ | `open`, `high`, `low`, `close` required; `volume` and `amount` optional. |
| Missing amount | ✅ Verified | If `volume` is present and `amount` missing: `amount = volume × mean(OHLC)` per row. If `volume` is missing, both are set to 0. Plan: pass `volume`; let `amount` be derived, or compute the same formula ourselves explicitly, logged. Alpaca VWAP × volume is a closer `amount`; record it as an M5 experiment. |
| Normalization | ✅ Detail | Per series and per feature z-score over the input window, `(x − mean)/(std + 1e-5)`, clipped to ±`clip` (5), then de-normalized after prediction. |
| Timestamps | ⚠️ Gotcha | `x_timestamp` and `y_timestamp` must be **pandas Series** (the code uses `.dt`), not a `DatetimeIndex`. Derived features: minute, hour, weekday, day, month. `y_timestamp` must hold future *session* timestamps that we generate with the market calendar, never by naive +5 min across closes. Timezone: pass ET-naive or consistent timestamps, decided and documented in M5. |
| NaN | ✅ | Raises `ValueError` on NaN in price or volume columns. Timestamps are not checked, so we validate them. |
| `sample_count > 1` averaged | ✅ Confirmed | Input is replicated, sampled stochastically, then `np.mean` is taken over the sample axis. Independent paths come from `predict_batch` with the same series duplicated N times (each entry is sampled independently) at `sample_count=1`. The library is not modified. |
| Dependencies | ⚠️ Pins | `numpy`, `pandas` (listed twice, one pinned at 2.2.2), `torch>=2.0.0`, `einops==0.8.1`, `huggingface_hub==0.33.1`, `matplotlib==3.9.3`, `tqdm==4.67.1`, `safetensors==0.6.2`. Python ≥ 3.10. No PyPI package, so we vendor it by **git commit pin** in the worker image. |
| Fine-tuning | Deferred | Released 2025-08-17 (Qlib, A-share demo). Out of scope for V1, as the spec says. |
| Training-data leakage | ⚠️ New | Pretraining uses data from 45+ exchanges; **the cutoff date is not verified**. Conservative clean evaluation period: **August 2025 onward**, until the cutoff is confirmed from a primary source. |

**Kronos inputs for V1**
- **Bars:** 5-minute regular-session SIP bars (IEX live is flagged), with extended hours excluded.
- **Lookback:** 400 bars (configurable, at most 512), the last completed bars up to the decision bar. Session boundaries are documented.
- **Horizon:** 6 bars (30 minutes).
- **Direction score:** `(pred_close[h] − last_close) / last_close`.
- **Uncertainty:** the spread across N=8 duplicated-batch samples, with seeds logged.

---

## G. Phase 1 (M1) Implementation Plan

Location: **`C:\dev\alphascout`**. The OneDrive folder is left untouched. Steps run in order; after each one I run its tests, show the real output, and list open issues.

**Step 1 — Repository skeleton**
- `git init`; a `.gitignore` covering `.env`, `data/`, `.venv`, `node_modules`, the HF cache and Playwright artifacts.
- `.env.example` with no secrets; `README.md`.
- `docs/` holding this review as `docs/PHASE0_REVIEW.md`, plus `ARCHITECTURE.md` (only what exists) and `docs/adr/0001-modular-monolith.md`.
- Install `uv`. Create `backend/pyproject.toml` (Python 3.12) with FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2, Alembic, psycopg 3, structlog, exchange_calendars, httpx, pytest, pytest-asyncio, ruff and mypy (strict). Versions are resolved and locked by `uv lock`; nothing is assumed.

**Step 2 — Configuration and paper guard (TDD)**
- `app/config/settings.py`: `ALPACA_BASE_URL` must equal `https://paper-api.alpaca.markets`, and anything else raises an error at startup. There is no live toggle. `TRADING_MODE` is a constant `"paper"`. Initial capital is validated to be within $1k–$5k.
- Tests cover: the live URL is rejected; look-alike URLs (`paper-api.alpaca.markets.evil.com`, http, trailing path tricks) are rejected; missing keys give the "broker unavailable" state, not a crash; secrets never appear in `repr` (`SecretStr`).

**Step 3 — Clock, calendar and IDs (TDD)**
- `core/clock.py`: a Protocol with `SystemClock` and `FixedClock`.
- `core/calendar.py`: wraps `exchange_calendars` XNYS. It provides `is_trading_day`, `session_open_close` (ET-aware, early closes) and `next_session`.
- `core/ids.py`: deterministic intent and client order ids.
- Tests cover:
  - 2026 holidays (for example Thanksgiving 2026-11-26)
  - early close (2026-11-27 at 13:00 ET)
  - DST transitions (2026-03-08 and 2026-11-01): the open is 13:30 UTC in summer and 14:30 UTC in winter
  - a weekend is not a trading day
  - id determinism

**Step 4 — Observability**
- `obs/logging.py`: structlog JSON output with a redaction processor for keys matching `key|secret|token|authorization` and any Alpaca or Anthropic key-shaped string.
- `obs/events.py`: the audit event writer.
- Test: logging a dict that contains secrets yields redacted output.

**Step 5 — Database**
- SQLAlchemy base with UTC `timestamptz` and NUMERIC conventions.
- Alembic baseline tables: `events`, `bot_state`, `commands`, `config_snapshots`.
- Repository layer.
- Integration tests run against Postgres in Docker: migration up and down, and an append-only check on `events` (`UPDATE`/`DELETE` blocked by a trigger).

**Step 6 — API and engine processes**
- **api:**
  - `GET /health` reports liveness and DB status.
  - `GET /api/status` returns `mode: PAPER`, the market session from the calendar, and the broker and market-data status (honestly `not_configured` or `unavailable` in M1), engine heartbeat age and bot state.
  - `GET /api/config` returns non-secret config only.
  - `POST /api/commands` accepts pause, resume and stop-new-trades; each is written as a command row plus an event.
- **engine:**
  - Acquires the Postgres advisory-lock leader lease.
  - Writes a heartbeat every 5 seconds.
  - Consumes commands and runs a calendar-aware scheduler registry, with no trading jobs yet. It logs the next scheduled process.
- Tests: API tests with httpx (a secret-leak test asserts that no key value appears in any response); a test that two engine instances cannot both hold the lock.

**Step 7 — Frontend shell**
- Vite + React + TypeScript + Tailwind + shadcn/ui, dark theme.
- A persistent, non-dismissable **PAPER TRADING** banner.
- A `DataSourceBadge` component showing LIVE, DELAYED, HISTORICAL, MOCK or UNAVAILABLE.
- An Overview page that polls `/api/status` and shows bot state, market session, next scheduled process, and explicit "Market data unavailable" and "Broker not connected" states, with no placeholder numbers.
- Emergency control buttons (pause, stop new trades) wired to `/api/commands`, with in-page confirmation and no browser dialogs.
- Nav stubs for the other screens say "Not implemented yet".

**Step 8 — Docker Compose**
- Services: `postgres:16` (named volume, healthcheck), `api`, `engine`, `frontend`.
- `kronos-worker` is defined later in M5.
- `.env` is loaded server-side only; the frontend gets no secrets.

**Step 9 — End-to-end smoke**
- Playwright tests: the banner is visible on every route; the status card renders an "unavailable" broker state; the pause command round-trips (UI → api → engine consumes → state shown in UI).

**Verification for M1**
- `uv run pytest -q`, with unit and integration tests both green.
- `uv run ruff check` and `uv run mypy --strict app` pass.
- `docker compose up -d`, then `curl localhost:8000/health` returns ok.
- `npx playwright test` passes.
- A `scripts/check.ps1` runs all of the above. The actual results are reported after each step, with any failures shown verbatim.

**Known open items after M1**, carried forward:
- Alpaca keys, the news entitlement, the paper account-type field and `client_order_id` rules, verified in M2, M4 and M6.
- The Kronos worker image (M5).
- An always-on host decision.

---

## Sources

- [Kronos GitHub](https://github.com/shiyu-coder/Kronos) · [kronos.py](https://raw.githubusercontent.com/shiyu-coder/Kronos/master/model/kronos.py) · [requirements.txt](https://raw.githubusercontent.com/shiyu-coder/Kronos/master/requirements.txt) · [HF Kronos-small](https://huggingface.co/NeoQuasar/Kronos-small) · [AAAI paper page](https://ojs.aaai.org/index.php/AAAI/article/view/39730) · [EmergentMind summary](https://www.emergentmind.com/topics/kronos)
- [Alpaca market data plans](https://docs.alpaca.markets/docs/about-market-data-api) · [Alpaca paper trading](https://docs.alpaca.markets/docs/paper-trading) · [Alpaca orders](https://docs.alpaca.markets/docs/orders-at-alpaca) · [Alpaca news](https://docs.alpaca.markets/docs/historical-news-data)
- [FINRA Regulatory Notice 26-10](https://www.finra.org/sites/default/files/2026-04/Regulatory-Notice-26-10.pdf) · [WilmerHale on Rule 4210 amendments](https://www.wilmerhale.com/en/insights/client-alerts/20260423-sec-approves-amendments-to-finra-rule-4210-replacing-day-trading-margin-requirements-with-a-modernized-intraday-margin-standard) · [Schwab summary](https://www.schwab.com/learn/story/sec-approves-scrapping-25000-day-trader-minimum)
- Anthropic API: bundled claude-api skill reference (model table cached 2026-10-06)
