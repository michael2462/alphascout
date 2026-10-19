# Information-shock continuation: feasibility assessment and the smallest valid experiment

Status: **planning and feasibility only**, 2026-10-19. Decisions recorded from the owner:
information-shock continuation is a **separate research strategy**, not a replacement for ORB;
long-only first; 1-, 3- and 5-session horizons are predeclared comparisons; the M8 holdout
stays untouched; a separate intraday track (market intraday momentum) is kept for comparison;
AI stays central but is measured against deterministic classification and numeric models.

Everything below comes from free, read-only API reads made today (Alpaca data and paper
trading API, SEC EDGAR). No outcome was computed, no bar beyond single-symbol probes was
stored, nothing was committed.

## 1. What the data actually supports

| Question | Finding | Consequence |
|---|---|---|
| Daily SIP history depth | Every probed symbol starts 2016-01-04 (AAPL, F, PLUG, GME, SPY, QQQ) | 2016-01 is the floor for any daily test |
| Do delisted names have bars? | **Yes.** BBBY, SIVB, FRC, TWTR, ATVI, WORK return full daily series ending at delisting. Random sample of 60 delisted exchange-listed common stocks: 57 have bars through their last session (the 3 misses never traded) | The forum claim that Alpaca lacks delisted history is wrong for daily bars. A point-in-time universe is buildable for free |
| Can the delisted names be **enumerated**? | Only partly. The `inactive` asset master holds 19,167 records, 16,287 of them OTC. Among 1,402 exchange-listed plain symbols, last-bar years are 2018: 92, 2019: 246, 2020: 245, 2021: 449, 2022: 255, **2023: 12, 2024: 10**. BBBY, SIVB, FRC, ATVI appear in neither list, yet their bars are served when asked by symbol | Delistings before 2018 are absent (2016–2017 is survivors-only). 2023–2024 delistings must be enumerated from another source: corporate-action records (mergers, worthless removals, name changes; present from 2019, full from 2023) and symbols tagged in news. Residual bias must be measured and labelled, never called clean |
| Ticker reuse | 234 inactive symbols are active again today under a different company; Alpaca has also **retroactively removed** FIG's pre-IPO bars that our M2 store captured | Series must be keyed by symbol × integrity segment, as in M2; the phase-1 raw pull is stored once and hashed because the provider's history is not immutable |
| News (Benzinga via Alpaca) | Items back to **2015-01** with `created_at` and `updated_at`; 586 items/day in 2016 rising to 1,648 in 2024; 30–68% carry a later `updated_at`; `source` is empty before ~2021; delisted small caps are covered (RAVN, BOCH, MLNT) | Point-in-time visibility uses the M4 rule (created ≤ T, not edited after T). Content is the latest version, so edited items are dropped, not trusted. A universe-wide pull for 2018–2024 is about 1.7M items, roughly 35k free requests |
| 8-K metadata | SEC's current ticker map lacks delisted names (SIVB, ATVI, TWTR, FRC, BBBY all absent). The historical company list (`cik-lookup-data.txt`, 1.06M names) contains them by name | CIK mapping for delisted names goes by company name, with the mapping rate measured and reported; unmapped names fall back to news-only classification and are labelled |
| Corporate actions | Free endpoint; splits from 2016, mergers from 2019, name changes and worthless removals from 2023 | Usable for delisting reasons and symbol changes in the later years only |
| LLM on history | Unchanged: contaminated | The AI arm is prospective only; history uses the deterministic classifier |

**Bottom line.** A free, largely survivorship-controlled daily test is feasible for
**2018-01 → 2024-09**, with the 2023–2024 delisting enumeration and the 8-K name mapping as the
two measured gaps. Results must be labelled "point-in-time universe with measured residual
survivorship", not "clean out-of-sample".

## 2. Shorting feasibility for a $3,000 portfolio

- **Paper account:** `shorting_enabled` is true, multiplier 4, simulated equity $100,000. Short
  results from the paper account would therefore not represent a $3,000 account.
- **Margin:** a real $3,000 account qualifies for margin (FINRA minimum $2,000) but barely.
  Reg T initial requirement on a short is 150% of proceeds, so at most about $6,000 of short
  exposure on paper, far less in practice. Alpaca's per-asset maintenance requirement is 30%
  for 8,668 listed names and 100% for 115 volatile ones (GME, RIVN among them); FINRA minimums
  add $5 per share for stocks at or above $5 and 100% or $2.50 per share below $5, which bites
  in exactly the low-priced names where shocks are largest. A 2-ATR adverse move against a
  short on a $3,000 account risks a maintenance call, and equity under $2,000 blocks new shorts.
- **Borrow:** Alpaca allows shorts only in easy-to-borrow names: 4,241 of 8,799 listed tradable
  assets today; 4,557 are hard-to-borrow and not shortable at all. The flag is current-only, so
  a historical short test cannot know what was shortable on the day. Small caps after bad news
  are disproportionately hard-to-borrow, which biases any short arm toward the names that
  moved least.
- **Fees and rules:** borrow fees accrue daily on overnight shorts at a per-security rate the
  paper account does not simulate; SEC Section 31 and FINRA TAF apply to the opening sale;
  Rule 201 (alternative uptick) restricts short sales after a 10% intraday decline for the rest
  of that day and the next, which covers most negative 2-ATR shocks.
- **Day-trading rules (corrected 2026-10-19):** the pattern-day-trader provisions of FINRA
  Rule 4210 were retired on 2026-06-04 (Regulatory Notice 26-10). Alpaca's intraday margin
  framework has no day-trade count and no $25,000 minimum; accounts with at least $2,000
  equity get dynamic intraday buying power (4x for leverage-enabled accounts), Regulation T
  applies overnight, and all Alpaca accounts are limited-purpose margin accounts. A $3,000
  account can therefore day-trade and hold an intraday short of an easy-to-borrow ETF; the
  $2,000 minimum and the per-security borrow rules above still apply. The earlier statement
  about a three-day-trade limit and a cash-account workaround was outdated.

**Conclusion:** shorting is simulate-able in paper but not representative of the $3,000
mandate. The experiment is long-only; negative shocks are tabulated as signed returns without
costs, labelled "not executable in the mandate", to inform a later decision.

## 3. The smallest valid experiment: `shock-test-v1`

Frozen and hashed before any outcome, same discipline as `features-test-v1` and `sip-test-v1`.

**Phase 1a: data and coverage only (approved category: feasibility; no returns computed).**
1. Enumerate candidate symbols: active ∪ inactive asset master ∪ symbols in corporate actions
   (2019+) ∪ symbols tagged in news (2018–2024-09), filtered to exchange-listed plain symbols
   whose names do not mark warrants, units, preferreds, funds, ETNs or SPAC shells.
2. Pull daily SIP bars 2017-07 → 2024-09 once, store under `data/research/daily/`, hash.
3. Point-in-time universe per session: prior close ≥ $5, 20-session median dollar volume ≥ $2M,
   at least 60 prior bars in the segment.
4. Pull news for the universe and 8-K metadata for mapped CIKs; build the shock table with no
   forward returns.
5. **Coverage report:** universe size by year, share of names later delisted, CIK mapping
   rate, INFO share of shocks, event counts by half. This report is reviewed before 1b.

**Phase 1b: the outcome test (needs separate approval after the coverage review).**

| Element | Definition |
|---|---|
| Shock | Session d with close-to-close return ≥ +2 × ATR(14, as of d−1) for a universe member. Negative shocks (≤ −2 ATR) are tabulated only |
| INFO | At least one of, visible by 16:00 ET on d: an 8-K with Item 1.01, 1.03, 2.02, 5.02, 7.01 or 8.01 accepted in [d−1 16:00, d 16:00]; or a Benzinga item created in that window tagging ≤ 3 symbols including this one, with TF-IDF novelty against the symbol's trailing 30 sessions above the `features-v1` threshold. Earnings (2.02) flagged as a subgroup |
| NO-INFO | Otherwise |
| Entry | Open of d+1, long, fill = open plus half the spread proxy plus 5 bps |
| Exits | Close of d+1 (H1), d+3 (H3), d+5 (H5); no stops; all three reported, Holm across horizons |
| Costs | Spread proxy by liquidity tier, predeclared: 5 bps (≥ $50M ADV), 10 bps ($10–50M), 25 bps (< $10M); 5 bps slippage each way; dated SEC and FINRA fees on the sell |
| Primary contrast | INFO vs NO-INFO mean net return per trade, session-block bootstrap (10,000 draws, seeded), matched on shock-size decile and liquidity tier |
| Secondary | INFO vs zero; earnings vs non-earnings INFO; `features-v1` cost-to-risk as a covariate |
| Split | Screening 2018-01 → 2021-06; confirmation 2021-07 → 2024-09 |
| Verdict | `supported` only if INFO − NO-INFO > 0 with Holm p < 0.05 in **both** halves at the same horizon and INFO net return > 0 in both; otherwise `screen_only`, `confirm_only`, `not_supported` |
| Labels | Point-in-time universe with measured residual survivorship (pre-2018 delistings absent, 2023–2024 enumeration incomplete); deterministic classifier only; no LLM |

Rough power: about 1,500 members × 250 sessions × 2–3% shock rate gives several thousand
positive shocks a year; with next-day volatility near 5%, 10,000 trades detect roughly 0.15%
per trade, well below the multi-day gaps Savor and Jiang–Li–Wang report and near the cost
floor, which is the question that matters.

**Phase 2 (prospective, after 1b):** daily rule-built universe from the live asset list; the
deterministic classifier and the AI analyst (Opus 5.5, structured output, same bundle
discipline as M4) score every INFO event on identical dossiers; a numeric model
(gradient-boosted on `features-v1` plus event features, walk-forward) is the third arm.
Checkpoints every 500 events. About $1–2 a day.

## 4. The intraday track, kept for comparison

`mim-test-v1`: SPY and QQQ 5-minute bars 2016-01 → 2024-09 (free, no universe, no
survivorship). Gao (first half-hour → last half-hour) and Baltussen (close-to-15:30 → last
half-hour) variants, long and short, net of 1 bp spread and 5 bps slippage; screening 2016–2020,
confirmation 2021–2024-09; sign test and bootstrap CI on net return per trade. Same approval
gate as 1b. Its purpose is the comparison of strategic directions the owner asked for and a
pipeline test on a replicated effect.

## 5. Commit plan for the uncommitted work

Three commits, each passing the suite on its own, oldest dependency first (`features` imports
`app.research.news` and `app.db`, so it cannot precede the research commit):

1. **`feat(research): Claude research gate (M4)`**: `backend/app/research/`,
   `backend/app/api/research.py`, `backend/app/analytics/compare.py`, migration `0005`,
   `backend/app/db/models.py`, `backend/app/api/main.py`, `backend/app/api/status.py`,
   `backend/app/config/settings.py`, `backend/app/experiments/holdout.py`,
   `backend/pyproject.toml` and `backend/uv.lock` (anthropic, scikit-learn, markers; the lock
   is kept whole rather than split), `.env.example`, tests `test_research_core.py`,
   `test_research_compare.py`, `test_research.py`, `test_research_evaluate.py`,
   `test_research_live.py`, `research_fixtures.py`, frontend `Research.tsx`, `App.tsx`,
   `Layout.tsx`, `client.ts`, `Analytics.tsx`, `smoke.spec.ts`, docs `RESEARCH.md`,
   `M4_PLAN.md`, and the research hunks of `README.md` and `ARCHITECTURE.md` (staged with
   `git add -p`).
2. **`feat(features): deterministic feature layer and features-test-v1`**:
   `backend/app/features/`, `test_features.py`, `test_features_db.py`,
   `docs/FEATURES_TEST_V1.md`, `docs/ANALYST_FRAMEWORK.md`, and the features hunks of
   `ARCHITECTURE.md`.
3. **`docs: strategy reassessment and information-shock feasibility`**:
   `docs/STRATEGY_REASSESSMENT.md`, `docs/INFO_SHOCK_FEASIBILITY.md`.

Before each commit: the pre-push audit script (denylist, credential scan, `.env` and `data/`
ignored), lint, mypy and the full suite at that commit's tree. Nothing is pushed until the
three commits are reviewed. The `data/research/` outputs stay uncommitted artifacts, as before.

## 6. Phase 1a implementation (approved 2026-10-19; completed the same day)

Code: `backend/app/shock/` (config, store, symbols, bars, news, filings, universe, events,
coverage, run) with `backend/tests/unit/test_shock.py`. Protocol constants are frozen in
`config.py`; protocol sha256 `bb694eaf2ac05003675c1d82705135ca044a9fc2c5512a45448875108f88c2b4`
is recorded in the store manifest. Data: `data/research/shock/` (uncommitted artifacts).

- **Write-once store.** Every file is written once, zstd parquet or raw JSON/text, and its
  sha256, size and row count go into `manifest.json`; a second write to a path is an error and
  `python -m app.shock.run verify` re-hashes everything. DuckDB connections are bounded (1 GB,
  two threads, spill directory inside the store). The whole pipeline runs under the heavy-job
  lock, one step at a time.
- **Window.** Bars from 2017-07-03 (warm-up) and the study 2018-01-02 → 2024-09-30, asserted to
  end before the first development session (2024-10-16); the M8 holdout is never reachable.
- **Enumeration.** Active and inactive asset masters plus every symbol named in a
  corporate-action record (by type) and, after the news pull, every plain symbol tagged in
  news. Eligible: plain `^[A-Z]{1,5}$`, not known OTC, name not matching the non-common pattern
  (warrants, units, ETFs, ETNs, preferreds, notes, trusts, funds, SPAC shells, rights, CVRs),
  and for symbols with no master record and no name, four letters or a class-share fifth letter
  (A, B, K): the Nasdaq fifth-letter conventions mark funds (X), foreign OTC (F), ADRs (Y),
  bankruptcies (Q), warrants (W), units (U), rights (R), preferreds (P) and when-issued (V).
  Result of the first pass: 45,414 candidates, **10,208 eligible** (5,772 with a name, 4,116
  known only from corporate actions). Correction logged in the manifest: the first candidate
  table (built without the fifth-letter rule, 17,195 eligible, dominated by mutual-fund
  dividend records) was removed before any bar was pulled; the raw responses were kept.
- **Universe rule** (previous close ≥ $5, 20-session median dollar volume ≥ $2M, ≥ 60 prior
  bars in the integrity segment, segments split at holes > 30 calendar days) and **shock rule**
  (|close-to-close return| ≥ 2 × trailing 14-session ATR in return units, split-adjusted) are
  computed in SQL from the session's own and earlier bars only. The event tables carry no
  forward-looking column; a test mutates every bar after a shock session and asserts that
  membership and the shock row are unchanged, and the writer refuses column names that look
  forward.
- **Classification in 1a:** 8-K items 1.01, 1.03, 2.02, 5.02, 7.01, 8.01 accepted in
  (previous session 16:00 ET, session 16:00 ET], or a Benzinga item created in that window
  tagging at most three symbols and not edited after the cutoff. The novelty score from
  `features-v1` is **not** applied in 1a; it is listed for 1b.
- **Steps and order:** enumerate → bars (raw and split-adjusted, 100 symbols a request) → news
  (universe-wide, UTC day by day, month files) → finalize (news-tagged symbols, their bars,
  merge) → filings (current ticker map, EDGAR historical name list, submissions index for every
  mapped CIK) → universe → events and classification → coverage report. The report is counts
  only and states so.

## 7. Phase 1a result (2026-10-19)

Pipeline run time 3 h 15 min, sequential under the heavy-job lock, bounded memory. Store:
341 write-once files, 1.55 GB, every sha256 re-verified at the end (`manifest_mismatches: []`).
Full report: `data/research/shock/coverage/COVERAGE_1.md`, `coverage_1.json`, `extra_1.json`,
`stability_1.json`. No outcome was computed; every event-table column is same-session.

### 7.1 What was built

| Layer | Result |
|---|---|
| Candidates | 48,053 symbols from the asset masters, 13 corporate-action types and news tags; 11,886 eligible; 10,078 have daily bars |
| Bars | 11.32M symbol-sessions × 2 adjustments, 2017-07-03 → 2024-09-30 (1,823 sessions); raw and split-adjusted row counts equal; no chunk request rejected |
| Universe | 2,730–3,350 members per session (about a third each in the large ≥ $50M, mid ≥ $10M and small ADV tiers); 10,080 integrity segments for 10,078 symbols (only two symbols show a hole) |
| Shocks | 84,582 member-sessions at ≥ 2 ATR: 39,233 positive (screening 20,280, confirmation 18,953) and 45,349 negative; median move 8.0%, 2.5 ATR |
| News | 1,341,950 Benzinga items 2017-11 → 2024-09; 90–96% of each year's members have at least one symbol-specific item |
| Filings | 5,673 CIKs, all found on EDGAR; 3.35M filings indexed; 36–46k 8-Ks a year in the window, 11–14k with Item 2.02 |
| Classification | INFO share of positive shocks 49% (screening) and 55% (confirmation); 8-K-based 25–27% among shocks with a CIK; earnings 8-Ks about 3,000 per half |

### 7.2 Reliability measurements

- **Survivorship, measured.** A survivors-only universe (symbols active today) would miss
  **33% of 2018 member-sessions**, 29% in 2019, 27% in 2020, 26% in 2021, 21% in 2022, 16% in
  2023, 13% in 2024, and 34% → 13% of the shocks. The point-in-time universe contains them.
  Members whose series ends within the window: 25% of 2018 member-sessions down to 1.5% in 2024.
- **Enumeration of late delistings held up.** The share of members whose series ends in a given
  year is steady: 5.4% (2018), 5.1%, 3.9%, 7.7% (2021, de-SPAC era), 5.9%, **5.7% (2023)**, 3.1%
  for the nine months of 2024. No cliff appears in 2023–2024, where the asset master is nearly
  empty, so the news-tag and corporate-action enumeration recovered those names. Completeness
  cannot be proven against an external list, so the label stays "measured residual
  survivorship", not "clean".
- **Nameless symbols are operating companies, not funds.** 2,041 symbols with no master record
  and no name supply 19% of member-sessions and 19% of shocks. Their largest members are DFS,
  ENV, GTLS, BGNE, ITCI, K, EXAS, BPMC, JWN, LBRDA: companies delisted after the window (2025
  mergers), confirming the master's gap. 1,887 of the 2,041 have symbol-specific news.
- **Point-in-time news.** Edit rates are 35–67% of items, but the median and 90th-percentile
  edit lag is **one second** (16 s at p90 in 2022); edits later than one day are 0.0% in every
  year. Only 97 of 84,582 shocks had any item edited after the 16:00 cutoff. The latest-version
  text is therefore a faithful record of what was visible at the cutoff for practical purposes.
- **Point-in-time filings.** Acceptance instants use the M4-verified rule; 59–71% of 8-Ks are
  accepted outside regular hours, so the (previous 16:00, 16:00] window is the right unit.
- **Immutability.** A re-pull of 26,035 raw bar rows for 20 random member symbols after the
  build was identical row for row. The stored copy remains the reference, because Alpaca has
  revised series before (FIG).

### 7.3 Limitations that remain

1. **8-K coverage is 72% (2018) → 88% (2024) of member-sessions.** The gap is the nameless
   symbols: SEC's ticker map is current-only and a name is needed for the historical list.
   Their shocks are classified from news only (INFO share 45–52%, versus 50–55% with a CIK), so
   the NO-INFO arm there is noisier. Remedy, free, about half a day: SEC fails-to-deliver files
   (twice monthly, 2017–2024) carry CUSIP, symbol and company name, giving a point-in-time
   symbol → name → CIK path for delisted names.
2. **Pre-2018 delistings are absent**; the study window starts 2018 for that reason.
3. **Novelty is not applied yet.** INFO-by-news in 1a is "specific item created in the window
   and not edited after the cutoff"; the `features-v1` TF-IDF novelty threshold is part of the
   1b protocol, with the 1a definition kept as a reported sensitivity.
4. **No historical spreads, borrow flags or halts.** Costs in 1b are the predeclared tier
   proxies; shortability is unknown historically; halted sessions appear as missing bars.
5. **Event density.** The median session has 14 positive shocks and the 90th percentile 47
   (727 at the 2020 peak), far more than a $3,000 portfolio can hold. Any live version is a
   selection problem among same-day events, which is where the AI Opportunity Analyst's
   ranking would be measured against the deterministic and numeric arms.

### 7.4 Verdict and the cost of phase 1b

**The dataset is reliable enough to justify the outcome experiment as a screen**, under the
labels above. It is free, survivorship-controlled by measurement, point-in-time in its two
information sources, immutable and hashed, and large: about 20,000 positive shocks per half,
roughly half INFO, enough to detect differences of a few tenths of a percent per trade at
three horizons after Holm.

Phase 1b, if approved, needs:

| Item | Estimate |
|---|---|
| Implementation (forward returns at H1/H3/H5 from the stored split-adjusted bars, entry at the next open with tier spread + 5 bps + dated fees, matched controls by shock-size decile × liquidity tier, session-block bootstrap and Holm reused from `sip.py`, novelty from `features-v1`, verdict rule, unit tests, freeze document and hash) | 1.5–2 working days |
| Optional CIK remedy via SEC fails-to-deliver files | 0.5 day, free |
| Compute | Outcomes and statistics under one hour; novelty over 1.34M items 1–2 hours, bounded, sequential |
| Data and money | No new data, no paid API call, no model call; about 0.5 GB more disk |
| Rules | Protocol frozen and hashed before any forward return is computed; one read of each half; every result reported; negative shocks tabulated unexecuted; Strategy A, canonical runs and the holdout untouched |

**Phase 1b outcome (2026-10-19):** run under the frozen protocol in `SHOCK_TEST_V1.md`; verdict `screen_only`: no repeatable long-only advantage after costs (the one screening signal was a reversal of no-news shocks that did not repeat in confirmation).

The parallel intraday track (`mim-test-v1`, SPY/QQQ 5-minute bars) is unaffected by this
dataset and remains behind the same approval gate.
