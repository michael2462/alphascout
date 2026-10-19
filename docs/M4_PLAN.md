# M4 plan: Claude research gate on top of the ORB baseline (Strategy B)

Status: **approved 2026-10-17** with the decisions in §11. Implementation in progress.
Baseline: M3 at `174258d`. The canonical reference runs are 8 (dev, `64fbc25f…`) and 9
(walk-forward, `e61be0cf…`).

## 1. Goal and non-goals

- **Goal:** add Claude as a research **filter** on top of the unchanged deterministic ORB
  baseline. Measure whether it improves out-of-sample trade quality, on exactly the same
  candidate universe and ORB signals.
- **Strategy A:** M3, unchanged. It is the reference for everything.
- **Strategy B:** ORB plus the Claude research gate.
  - B may only *remove* candidate signals.
  - It never creates, sizes, times or prices a trade.
- **Not in M4:**
  - Claude choosing the universe or the symbols.
  - Claude web search or any other tools.
  - Claude generating market data.
  - The live broker and OMS (M6/M7), and Kronos (M5).
  - Any read of the holdout (2026-04-16 → 2026-10-15, reserved for M8).

## 2. The central methodological problem: model knowledge contamination

- **The problem.** The whole development period (2024-10-16 → 2026-04-15) is earlier than the
  research model's training data probably reaches. This session runs on the same model family,
  and its stated knowledge cutoff is June 2026. So Claude may already *know* how a given stock
  behaved on a given day.
  - A point-in-time bundle stops us from **giving** Claude future information.
  - It cannot stop Claude **remembering** it.
- **Phase 0 decision.** The Phase 0 review already decided that historical Claude runs are
  flagged `contaminated`, and that clean evidence comes only from prospective runs.
- **Proposed handling:**
  1. **Blind bundles** (§4.3). The ticker, company name, aliases, absolute dates and absolute
     price levels are masked or rebased in everything Claude sees. Times are relative to the
     cutoff. This lowers recognition risk but cannot remove it.
  2. **Contamination probe.** On a stratified sample (n ≈ 300) we send the *same* blind bundle
     with a different question: "identify the company and the date, if you can". We report the
     identification rate. We also report B's effect separately on identified and
     non-identified bundles. If the effect sits mostly in identified bundles, that is evidence
     of leakage.
  3. **Self-report.** Every output carries `recognized_subject: bool`. It is recorded and
     analysed, never used by the gate.
  4. **Labelling.** Every historical Strategy B run row has `contaminated = true`, and the UI
     and every report show this. Historical B results are *development evidence about
     contaminated performance*, not proof of an edge.
  5. **Clean evidence: prospective shadow logging** (§9, optional scope). It uses the same gate
     code from the next trading day onward, which is after both the training cutoff and the
     holdout.
- **M8 note.** The M8 holdout (2026-04-16 → 2026-10-15) also lies partly inside the training
  window. M8 will need to treat Claude results the same way. To be decided in M8, not here.

## 3. Architecture

### 3.1 Gate timing: pre-market, per symbol-day (recommended)

The research gate runs at a **cutoff of 08:00 ET** (the existing `research_start` job), once
per (symbol, session). Every ORB signal for that symbol on that session inherits the verdict.

| Option | Pros | Cons |
|---|---|---|
| **Pre-market symbol-day gate (recommended)** | Matches the approved Phase 0 live flow (08:00 research, universe fixed by the scanner). Zero decision latency at signal time, so B's fills are exactly A's fills. Deterministic lookup at signal time. Same code live and in the backtest. | No intraday information for Claude. ORB already encodes the intraday technicals. |
| Signal-time gate | Claude sees the breakout itself. | A 10–60 s Opus call delays a live entry. A backtest filling at A's price would be optimistic. Needs a latency-adjusted fill model and many more calls. Could be a separate later experiment. |

### 3.2 Pipeline (invariant from Phase 0)

1. Fixed universe (`m2-dev`).
2. Deterministic ORB signals and checks (M3 code).
3. Research gate lookup → `pass` / `reject` / `insufficient_data`.
4. Strategy B takes only `pass`.

Strategy A sees the same signals and ignores the gate. A test asserts that A and B receive an
identical candidate set on every session.

### 3.3 Packages and modules

| Module | Purpose |
|---|---|
| `research/news.py` | `AlpacaNewsProvider` plus `NewsStore`: an insert-only Postgres cache of raw Benzinga items with `created_at`, `updated_at` and `fetched_at`. Point-in-time filter. Holdout guard. Offline mode. |
| `research/filings.py` | `EdgarFilingsProvider` plus `FilingStore`: SEC submissions index metadata (form, 8-K items, `acceptanceDateTime`). No filing text in v1. Needs `SEC_USER_AGENT`, a contact string you set. |
| `research/bundle.py` | `BundleBuilder`: point-in-time items with stable IDs, deterministic order, fixed rounding and token caps. Canonical JSON and `bundle_hash`. Uses `ResearchDataAccess`, so integrity boundaries and the holdout guard apply. |
| `research/anonymize.py` | Masks the ticker, the Alpaca asset name and its normalized aliases (suffixes like Inc/Corp/plc stripped) to `SUBJECT`. Converts dates to relative times and rebases prices. The mask map is stored but never sent. |
| `research/prompt/` | `orb_gate_v1.md` (the system prompt) and `orb_gate_v1.schema.json`. Hashed. |
| `research/schema.py` | Pydantic output model (the same schema as the JSON). |
| `research/validate.py` | Citation, number, URL and evidence validation. Fail closed. |
| `research/client.py` | `ClaudeResearchClient`, the only module that talks to Anthropic. Uses `messages.parse()` structured output with no tools, pinned model and effort, and a `max_tokens` cap. Records usage, cost, latency, served model, request id and stop reason. Sync and Message Batches modes. Budget guard. Retries with backoff. |
| `research/pricing.py` | A date-versioned price table, with source and date, like `fees.py`. Cost is computed from `usage`, including cache read/write and thinking tokens. |
| `research/gate.py` | Pure `gate_from_output(validated, cfg) -> GateDecision`, plus `ResearchGate` (the lookup by symbol and session through `GateCache`). It is the shared live and backtest logic. |
| `research/cache.py` | `GateCache`: an insert-only store keyed by `(bundle_hash, research_config_hash)`. Lazy fetch. Offline mode raises on a miss. Never pays twice for the same key. |
| `research/run.py` | CLI: `verify`, `pilot`, `probe`, `stability`, `evaluate`, `shadow`, each with `--budget-usd`, `--offline` and `--allow-dirty`. |
| `backtest/engine.py` | An **optional** `gate: SignalGate \| None = None` on `run_ledger` and `run_portfolio`. With `None` the code path is unchanged. **The DoD requires that canonical A still reproduces `64fbc25f…` and `e61be0cf…`.** |
| `backtest/service.py` | `run_gated_walkforward(ctx, research_cfg, reference_run=9)`. It recomputes the fold selections and asserts they equal run 9's. It then evaluates B on run 9's out-of-sample windows only. |
| `analytics/compare.py` | A vs B comparison, kept vs rejected, random-gate permutation test, block bootstrap. |
| API / UI | `/api/research/*`: bundles, calls, gates, cost ledger. A Research page with a bundle viewer, citations linked to items, validation result, tokens, cost and latency. An "A vs B" card on Analytics. |

### 3.4 Placement of the gate in the engine

- **Ledger:** the gate is checked after the deterministic entry checks pass and before the
  entry is recorded. A rejection is **sticky for the symbol-day**: no later trigger of that
  symbol that day is considered.
  - **Consequence:** B's ledger trades are an *exact subset* of A's, so retention and the
    kept-vs-rejected comparison are exact.
  - **New ledger outcomes:** `research_reject` and `research_insufficient`.
- **Portfolio:** the gate is checked after the daily loss limit, the one-entry-per-symbol rule
  and capacity, and before the quote, spread, stop and sizing checks.
  - A gate rejection never uses capacity, so B can take a later signal that A had to skip.
  - A new funnel stage `research_gate_pass` is added.
  - Verdicts are fetched lazily, only for candidates the portfolio actually reaches.

### 3.5 Persistence (migration `0005`; every table insert-only through triggers)

- **`news_items`:** provider, id, symbols, `created_at`, `updated_at`, headline, summary,
  source, `fetched_at`, `content_sha256` and the raw JSON.
- **`sec_filings`:** CIK, ticker as of fetch, accession, form, items and `acceptance_at`.
- **`research_bundles`:**
  - `bundle_hash` (primary key), spec version, symbol, session, `cutoff_at`;
  - the canonical payload (what Claude sees) and the mask-map hash;
  - item counts and the hashes of the source rows.
- **`research_calls`:**
  - the key, `research_config_hash`, `model_requested`, `model_served` and request id;
  - mode (sync/batch) and batch id;
  - tokens: input, output, cache read, cache write, and thinking where reported;
  - `cost_usd`, the pricing-table version, `latency_ms`, `stop_reason`, the raw response JSON
    and `purpose` (pilot / eval / probe / stability / shadow).
- **`research_gates`:** call id (null for deterministic short-circuits), gate, reason,
  validation errors and research metadata.
- **`cost_ledger`:** one row per paid call (from Phase 0), plus a running total per purpose and
  per run.
- **`backtest_runs`:** gains kind `gated_walkforward`, `contaminated`, `research_config_hash`,
  `reference_run_id` and `reference_results_hash`. Spend, cache hits and call counts go into
  `data_provenance`.

## 4. Research bundle (spec `orb-gate-bundle-v1`)

### 4.1 Point-in-time rules

- **Cutoff** `T = 08:00 ET` on the session date.
- **Item inclusion:** an item is included only if its availability time is at most
  `T − 2 min`.
  - **News:** availability is `created_at`.
  - **Filings:** availability is `acceptance_at`.
  - **Bars:** only *completed prior sessions*. The bar store holds the regular session only, so
    there are no pre-market bars.
- **Revised news:** a news item whose `updated_at` is later than `T` is **excluded entirely**.
  We cannot know the version that was visible at `T`. Exclusions are counted.
- **History reads:** all bar-derived metrics go through `ResearchDataAccess`, so integrity
  segments apply: FIG/GRML identity starts and the CTVA discontinuity. Insufficient history
  becomes an explicit `missing` field, never an imputed value.
- **Holdout:** a bundle, news fetch or filings fetch for a session on or after 2026-04-16 is
  refused in research mode, and there is no override. Prospective shadow sessions come after
  2026-10-15 and are allowed.

### 4.2 Items (IDs are stable and deterministic; order is by kind, then availability time, then provider id)

| ID | Kind | Contents (all computed by code; Claude never writes these values) |
|---|---|---|
| `P1` | subject profile | Security type (common/ADR), listing exchange, price bucket, ADV bucket, universe rank decile. Buckets, not exact values, to limit identification. |
| `D1` | prior sessions | D-1 return %, range %, volume ratio against a 20-session average, close location in range; D-2…D-5 returns; 20-session return, realized volatility, distance to the 20-session high and low. `missing` where the segment is too short. |
| `X1` | market context | Universe breadth for D-1 (share of members up) and the median member return for D-1, both from data we already hold. SPY and QQQ D-1 returns and 20-session returns (approved; small historical backfill). |
| `N1…N12` | news | Hours before cutoff, source, masked headline, masked summary (truncated to 600 characters), the number of tickers tagged (roundups are flagged), and whether other tickers are mentioned. Lookback is 72 h, at most 12 items, newest first. |
| `F1…F6` | filings | Form, 8-K item codes and hours before cutoff (lookback 30 days), plus "days since the last 8-K Item 2.02" (results). |

- **Token cap:** the bundle is capped at about 3,000 tokens by deterministic truncation
  (oldest news first).
- **No URLs:** the bundle contains no URLs at all.

### 4.3 Deterministic short-circuit

If a bundle has **no symbol-specific news and no filings**, Claude is not called, and the gate is
`insufficient_data` with reason `no_research_items`. This is cheaper, fully deterministic and
fail-closed.

As a free secondary arm, we also report **B-passthrough**, where these become `pass`. That
separates "trade only names with news" from Claude's judgement.

## 5. Claude prompt and output schema (v1, predeclared and hashed)

### 5.1 System prompt (summary of `orb_gate_v1.md`)

1. **Role.**
   - You are a research filter for a long-only intraday opening-range-breakout strategy.
   - A deterministic system will **only** consider a long breakout on SUBJECT today. You decide
     whether it may.
   - You never propose trades, prices, sizes, stops or timing.
2. **Evidence.**
   - Use **only** the items in the bundle. Every claim cites item IDs from the bundle.
   - Do not use outside knowledge of companies, people, events, dates or market outcomes.
   - If you think you recognize the company or period, ignore that knowledge and set
     `recognized_subject` to true.
3. **No numbers in prose.**
   - Text fields must not contain digits or URLs.
   - To refer to a metric, add a pointer `{item_id, field}` under `metrics`. The code fills in
     the value.
4. **Verdicts.**
   - `pass`: there is recent, specific information consistent with a long continuation, and no
     material adverse or binary risk for today.
   - `reject`: the bundle shows a material risk or a contradiction, such as dilution or an
     offering, a pending binary event today, M&A-pinned pricing, negative guidance, legal or
     regulatory action, or a halt.
   - `insufficient_data`: the evidence is absent, stale or ambiguous.
5. **Default.** When in doubt, answer `insufficient_data`.

### 5.2 Output schema (`orb_gate_v1.schema.json`)

```json
{
  "verdict": "pass | reject | insufficient_data",
  "catalyst": {
    "type": "earnings_results | guidance | analyst_action | product_or_contract | mna_target | mna_acquirer | offering_or_dilution | legal_regulatory | management_change | macro_or_sector | other | none",
    "evidence_ids": ["N1"]
  },
  "risk_flags": [{"flag": "offering_or_dilution | binary_event_today | mna_pinned | trading_halt | negative_guidance | legal_regulatory | going_concern | other", "evidence_ids": ["N2"]}],
  "claims": [
    {"statement": "text without digits or URLs, at most 240 chars",
     "stance": "supports_long | against_long | neutral",
     "evidence_ids": ["N1", "F1"],
     "metrics": [{"item_id": "D1", "field": "ret_d1_pct"}]}
  ],
  "confidence": "low | medium | high",
  "recognized_subject": false,
  "summary": "text without digits or URLs, at most 400 chars"
}
```

### 5.3 Validation (fail closed: any failure gives `insufficient_data` with a reason code, so no trade)

- `schema_invalid`: parse or Pydantic failure, unknown enum, or a length limit exceeded.
- `refused_or_truncated`: `stop_reason` is not `end_turn`, a refusal, or `max_tokens` reached.
- `invalid_citation`: an evidence id or `metrics.item_id` that is not in the bundle.
- `invalid_metric_field`: a field that does not exist on the cited item, or that is `missing`
  there.
- `unsupported_number`: any digit in `statement` or `summary`.
- `url_in_output`: any URL anywhere in the output.
- `missing_evidence`: a `pass` or `reject` with no claim citing at least one item; a catalyst
  other than `none` without evidence; a risk flag without evidence.
- `api_error` and `budget_exhausted` are recorded. The run **aborts** rather than silently
  degrading, so the evaluation sample is never biased by spending limits.

### 5.4 Deterministic gate (`gate_from_output`, `GateConfig` hashed)

1. Validation failure → `insufficient_data` with the validation reason.
2. `verdict = insufficient_data` → `insufficient_data` (`model_insufficient`).
3. `verdict = reject` → `reject` (`model_reject`).
4. `verdict = pass` with a blocking risk flag (`offering_or_dilution`, `trading_halt`,
   `mna_pinned`, `going_concern`) → `reject` (`blocking_flag`).
5. Otherwise → `pass`.

**Research metadata kept per signal:**
- gate and reason, verdict, catalyst type, risk flags, confidence, `recognized_subject`;
- bundle hash and call id;
- model requested and served, tokens, cost and latency.

## 6. Model settings and cost controls

- **Settings.** Model `claude-opus-5-5`, configurable and pinned in `ResearchConfig`.
  - Calls use `messages.parse()` structured output with no tools. Forced `tool_choice` returns
    400 on Opus 5.5 (Phase 0).
  - Effort is set explicitly: **`medium`** (approved). Output and thinking tokens dominate
    cost, so the pilot measures them before any larger spend.
  - `max_tokens` is capped at about 4,000.
  - A test asserts that the request contains no `tools` key and no `web_search` anywhere.
- **Token estimate per call:**
  - about 2,500 tokens of system prompt and schema (prompt-cached);
  - about 1,500–3,000 tokens of bundle;
  - about 600 output tokens plus thinking, which is not known yet and is measured in the
    pilot.
- **Call count, historical:**
  - out-of-sample ledger symbol-days with an A entry: 14,283 at most, minus the no-research
    short-circuits;
  - plus about 1–2k portfolio-path lookups, about 300 probes, about 200 stability re-asks and
    about 300 pilot calls;
  - so roughly 15–17k calls at most.
- **Price.** Not assumed. Step 0 reads the current Opus 5.5 rates from Anthropic's pricing page
  into `pricing.py`, with source and date. For scale only: at Opus 4.5 list prices
  ($5 / $25 per MTok) the full run would be about $1.2–1.5k synchronous or about $0.6–0.75k
  through the Batch API (50% off).
- **Controls:**
  1. **Hard budgets:** every CLI command needs `--budget-usd`. A pre-flight estimate uses
     `count_tokens` on a sample plus the pilot's measured output. The run refuses to start
     above the budget, and **aborts** (it does not degrade) when actual spend reaches it.
  2. **Pilot first:** a small capped pilot. You then approve a budget for the full run.
  3. **Cheap paths:** the deterministic short-circuit for no-research bundles, prompt caching,
     and Batch mode for the bulk historical run.
  4. **No repeat spend:** `GateCache` never pays twice for a key. Reruns are offline and free.
  5. **Optional sampling:** evaluate on a stratified random sample of out-of-sample symbol-days
     (for example 4,000) instead of all 14,283. The precision is still about ±0.02R on
     expectancy.
- **Latency.** The pilot, probes and shadow use **sync** mode, so latency is measured per call.
  Batch items record batch turnaround, with `latency_ms` null and `mode = batch`.

## 7. Evaluation methodology (predeclared before any out-of-sample call)

- **Same signals.**
  - B is evaluated on run 9's out-of-sample windows (2025-04-16 → 2026-04-15) with run 9's
    fold-selected configs.
  - The selections are recomputed and asserted equal to run 9's.
  - A is the canonical run 9 itself.
  - A test asserts that A and B receive an identical candidate set per session.
- **Prompt development (no outcome tuning):**
  - Only on a sample of at most 300 symbol-days from fold 1's *training* window (2024-10-16 →
    2025-04-15).
  - Prompt iterations are judged only on validation pass rate and the readability of cited
    reasoning, **never on P&L**.
  - Then prompt v1, the schema, the bundle spec, `GateConfig` and the model are frozen, and the
    hash is recorded in this document before the first out-of-sample call.
- **Stand-aside paths:**
  1. Per signal: `reject` or `insufficient_data` means no trade.
  2. Per session: if nothing passes, the portfolio stays flat that day.
  3. Strategy level: **Flat** (0R, $0) is a reported comparator. B must beat Flat as well as A
     to count as tradeable.
  4. The documented future "stand aside unless the training confidence interval is above 0"
     rule stays separate and is not applied.
- **Comparators.** All of them use the same signals; the controls cost nothing.
  - A: no gate.
  - B: the Claude gate.
  - B-passthrough: no-research becomes pass.
  - N: a deterministic news-presence filter, with no Claude.
  - R: a random gate matched to B's retention per session (10,000 seeded draws).
  - Flat.
- **Metrics,** for each of the three cost scenarios, for ledger and portfolio:
  - trades and **retention rate** (B/A);
  - expectancy R with a confidence interval, win rate, profit factor;
  - max drawdown in R and $, costs in $ and R, net $;
  - $3,000 equity path;
  - breakdown by fold, gate reason, catalyst type, risk flag, confidence, and recognized vs
    not recognized.
- **Statistics:**
  - **Primary hypothesis:** at baseline costs, the out-of-sample ledger expectancy of B is
    above A's.
  - **Primary test:** kept vs rejected mean R, with a session-block bootstrap CI and a
    permutation p-value against R (matched retention).
  - **Success gate** (approved, predeclared). Every condition must hold on the out-of-sample
    ledger at baseline costs:
    1. **Effect size:** B's expectancy minus A's is at least **+0.05R per trade**.
    2. **Paired uncertainty:** a session-block bootstrap of B − A (10,000 seeded resamples)
       has a 95% CI lower bound above 0. A point estimate alone never passes.
    3. **Beats the random gate:** one-sided permutation p < 0.05 against R at matched
       per-session retention.
    4. **Beats the news filter:** a session-block bootstrap of B − N has a 95% CI lower bound
       above 0.
    5. **Sample size:** at least 300 retained trades, and retention of at least 5% of A's
       trades. Below either, the result is reported as **insufficient evidence**, never as a
       pass or a fail.

    Optimistic and conservative costs, and B against Flat, are reported next to the gate but
    are not part of it.
  - **Portfolio** results (about 500 trades) are reported descriptively; they have low power.
  - **Spend:** AI cost per kept trade and per session is reported. Break-even economics are
    left to later milestones, as Phase 0 decided.
- **Stability.** 100 bundles are re-asked twice more, and the verdict agreement rate is
  reported. The gate always uses the first stored answer.
- **Reproducibility.**
  - All Claude outputs are stored. Evaluation reruns read the cache offline, with zero API
    calls, and must reproduce `results_hash`.
  - Provenance covers the source state, `research_config_hash`, the prompt, schema and bundle
    spec hashes, the pricing version and spend.

## 8. Tests

- **Bundle and point-in-time:**
  - news with `created_at` at or after the cutoff is excluded;
  - news with `updated_at` after the cutoff is excluded;
  - only completed prior sessions are used;
  - integrity boundaries hold (FIG, GRML, CTVA fixtures), with no imputation;
  - the holdout is refused;
  - item IDs and the hash are stable;
  - truncation is deterministic;
  - masking covers the ticker, name, aliases and mixed case, and leaves no URLs.
- **Schema and validator** (recorded-response fixtures):
  - one test per failure code (§5.3);
  - a valid pass, reject and insufficient case;
  - fabricated ID, digit in prose, URL, metric on a missing field, and missing evidence each
    fail closed.
- **Gate:** deterministic mapping, blocking flags, and a config-hash change when a rule
  changes.
- **Client** (no network):
  - the payload has no tools and no web search;
  - the model, effort and `max_tokens` are pinned;
  - usage is converted to cost by trade date and price version;
  - the served model, latency, request id and stop reason are recorded;
  - retries happen;
  - the budget guard refuses and aborts;
  - batch result mapping is correct.
- **Cache:** insert-only (trigger), offline miss raises, no duplicate spend.
- **Engine:**
  - `gate=None` gives results byte-identical to M3 (fixtures, plus a DoD rerun of runs 8 and
    9);
  - B's ledger is a subset of A's;
  - A and B see identical candidate sets;
  - sticky symbol-day rejection;
  - a gate rejection never uses capacity;
  - the funnel reconciles with the new stages.
- **Statistics:** permutation and block bootstrap against hand-computed fixtures, with a fixed
  seed.
- **Architecture (AST):**
  - only `research/client.py` imports `anthropic`;
  - `research` never imports broker or OMS code;
  - the gate logic is pure and shared;
  - there is no `web_search` anywhere.
- **Live (`@live`):**
  - Alpaca news entitlement, fields and history depth;
  - one Opus 5.5 call on a tiny blind bundle: validated, served model and usage recorded;
  - one EDGAR submissions fetch.
- **e2e:** the Research page shows a bundle with its citations; the A vs B card renders.

## 9. Phases and approval gates

| Step | Content | Spend | Gate |
|---|---|---|---|
| 0 | Verify: Alpaca news entitlement, fields and depth; Opus 5.5 structured output, effort, batch support, usage fields and served model; current prices into `pricing.py`; EDGAR access | about $1 | Report |
| 1 | Stores, migration `0005`, news and filings ingestion, bundle builder, anonymizer | none | Tests |
| 2 | Schema, validator, gate, client, cache, pricing, budget guard, cost ledger | none | Tests |
| 3 | Engine hook, gated evaluation service, comparison analytics, API and UI; prove A's hashes unchanged | none | Tests, hash check |
| 4 | Pilot on the fold-1 training sample (sync): validity, tokens, cost, latency, probe sample; freeze prompt v1. Then report results plus the projected cost of step 5 | steps 0 + 4 together about $40 | **Report before any larger spend** |
| 5 | Stratified sample experiment: about 4,000 out-of-sample A-ledger symbol-days, stratified by fold and seeded. Calls only for bundles with research items; lazy portfolio-path lookups within the approved budget. Offline rerun, report against the success gate | approved after step 4's report | **Review before anything larger** |
| 5b | Full out-of-sample run (all about 14.3k symbol-days) | only if you approve after step 5 | Your call |
| 6 | Prospective shadow logging with the **exact frozen gate** (same prompt, schema, bundle spec and `GateConfig` hashes) for each session from the first trading day after the freeze. Daily budget cap. Outcomes come from next-day SIP bars. Results are clean, not contaminated, and are reported separately | daily cap, proposed after step 4 | In scope (approved) |

## 10. Definition of done

1. `scripts/check.ps1` is green, including the new tests.
2. Canonical A reproduces `64fbc25f…` and `e61be0cf…` offline with the gate hook present.
3. A pilot report, an approved frozen prompt v1, and the hashes recorded here.
4. A full out-of-sample B evaluation with:
   - every metric in §7 for A, B, B-passthrough, N, R and Flat under three cost scenarios;
   - the contamination probe and stability results;
   - spend, tokens and latency.

   The run row is labelled `contaminated`, and an offline rerun reproduces its `results_hash`
   with zero API calls.
5. Every research input, bundle, call and gate is persisted and hashed. The credential scan is
   clean.
6. No read of the holdout.
7. Docs: this plan plus decisions, `docs/RESEARCH.md` (bundle spec, prompt, schema, validation,
   contamination), and ARCHITECTURE and README updates.

## 11. Approved decisions (2026-10-17)

1. **Gate timing:** a pre-market gate at an 08:00 ET cutoff, once per symbol and session.
2. **Contamination:** the mitigations in §2 are accepted. **Every historical Claude result is
   labelled `contaminated` and is development evidence only.** Prospective shadow logging
   starts in M4 with the exact frozen gate implementation.
3. **Budget sequence:**
   1. Verification and pilot, up to about $40.
   2. Report the pilot results and the projected cost.
   3. Run the stratified sample of about 4,000 symbol-days only after that report.
   4. Never launch the full 15–17k-call historical run without first reviewing the sample
      results.
4. **Bundle sources:** Alpaca/Benzinga news, EDGAR filing metadata, and SPY/QQQ market
   context, with a small historical SPY/QQQ backfill. You provide `SEC_USER_AGENT` through
   the root `.env`.
5. **No research evidence:** no qualifying news or filing evidence means `insufficient_data`,
   so no Strategy B trade. B-passthrough is reported only as a secondary, cost-free arm.
6. **Model:** Claude Opus 5.5 (`claude-opus-5-5`), effort `medium`.
7. **Success criterion:** the combined economic, comparative and statistical gate in §7.

## Implementation notes (2026-10-17)

- **Verified sources:**
  - **Alpaca news** on the Basic plan: history to 2015; `content` is empty; about 70% of items
    have `updated_at` about one second after `created_at`.
  - **Opus 5.5 pricing,** recorded in `research/pricing.py`: $4 input, $5 / $8 cache write,
    $0.20 cache hit, $20 output per MTok, and 50% off through Batch.
  - **SDK:** `anthropic` 1.15.0 takes `output_config.effort` and `output_config.format`.
- **Point-in-time decisions taken while building:**
  - Bundle buckets come from point-in-time bars, never from the universe's as-of-2026-10-15
    metadata.
  - A news item edited after the cutoff is dropped.
  - EDGAR acceptance times: the submissions JSON value is true UTC + |ET offset|. This was
    verified on 2026-10-18 against the index headers and is corrected in `parse_acceptance`.
  - The ticker→CIK map is current, snapshotted and hashed (a documented limitation).
- **Holdout in prospective mode:** shadow bundles read nothing at or before 2026-10-15,
  including bars, news and filings. Their 20-session metrics fill in over the first weeks, and
  ORB volume warm-up for shadow outcomes completes about 2026-11-06.
- **Shadow scheduling:** a CLI run by the OS scheduler. The engine's job runner is M7.
- **Details:** see [RESEARCH.md](RESEARCH.md).

## Prompt versions (frozen 2026-10-18, before any v2 call)

| Version | Mode | Config hash | Prompt sha256 | Bundle / mask |
|---|---|---|---|---|
| v1 (pilot 1) | approve: pass only on a specific supportive catalyst | stored gates use the pre-fix hash (bundle spec v1, `mask-v1`) | `77a09ab7…` | `orb-gate-bundle-v1` |
| v1 (control) | the same prompt, on fixed masking | `2c3c3eed…` | `77a09ab7…` | `orb-gate-bundle-v2`, `mask-v2` |
| **v2** | **veto**: pass unless a meaningful, cited research reason to reject | `dade519d…` | `eed06937…` | `orb-gate-bundle-v2`, `mask-v2` |

**v2 rules:**
- `pass`, `reject` and `insufficient_data` stay distinct.
- With no qualifying evidence, Claude is still not called and the gate is `insufficient_data`.
- A `pass` or `reject` must cite at least one news or filing item. Otherwise the gate is
  `insufficient_data` (`no_research_citation`).
- The prompt was written from the pilot's validity and verdict findings only. No historical
  P&L was looked at.

v1 pilot results stay in the database under their own config hash.
