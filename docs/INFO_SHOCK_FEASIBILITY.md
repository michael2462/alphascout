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
- **Pattern day trading:** a margin account under $25,000 is limited to three day trades per
  five sessions, and a stop-out on entry day counts. The current cash-account model avoids PDT
  but cannot short.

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
