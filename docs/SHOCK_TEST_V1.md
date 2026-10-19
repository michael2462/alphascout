# shock-test-v1 phase 1b: the outcome experiment (frozen protocol)

Status: **frozen before any forward return was computed; outcome run complete, verdict `screen_only` (see Results).** The protocol is the dictionary
returned by `backend/app/shock/protocol1b.py::protocol()`; its SHA-256 and the SHA-256 of the
code in `backend/app/shock/` are recorded in the store (`data/research/shock/protocol/
freeze_1b.json`) and below. `outcomes.py` refuses to run unless both hashes equal the running
code's, and the freeze step refuses to run once any outcome file exists. Phase 1a (the data,
its coverage report and its limitations) is documented in `INFO_SHOCK_FEASIBILITY.md`
sections 6 and 7; its protocol hash is nested inside this one.

**Freeze log**
- 2026-10-19: protocol frozen after the CIK coverage review and before any forward return. Protocol sha256: `295d2d6a15787af54396d84cc2e1c483d15fdfa81b4b588dabff4bfdda4ff445`. Code sha256 (`backend/app/shock/*.py`): `14cf26d8c072902ba227bd6a3ddea5d1bde712f231fc0b384b19c4fb85fde61d`. Two corrections to the CIK remap rule preceded the freeze and are logged in the store manifest (no outcome existed).

## Question

Do positive one-day price shocks that coincide with identifiable new information continue
over the next one, three and five sessions, net of realistic costs, more than otherwise
similar shocks without such information? Long only. This is a screen on a historical daily
dataset, not evidence that a live signal is executable.

## Data (phase 1a store, immutable)

- Point-in-time daily universe 2018-01-02 → 2024-09-30 (prior close ≥ $5, 20-session median
  dollar volume ≥ $2M, ≥ 60 prior bars in the integrity segment), measured residual
  survivorship (survivors-only would miss 33% → 13% of member-sessions).
- Shocks: member sessions with |close-to-close return| ≥ 2 × ATR(14), split-adjusted. 84,582
  events, 39,233 positive. Negative shocks are carried through the same arithmetic and
  tabulated, never executed.
- Information: 8-K acceptance instants from EDGAR submissions (items 1.01, 1.03, 2.02, 5.02,
  7.01, 8.01) and Benzinga items with `created_at`/`updated_at`, window (previous session
  16:00 ET, session 16:00 ET].
- Screening half 2018-01-02 → 2021-06-30; confirmation half 2021-07-01 → 2024-09-30. The study
  ends before the first development session (2024-10-16) and far from the M8 holdout.

## CIK remedy (phase 1b step 1, before the freeze)

Phase 1a could not map 2,288 symbols with member sessions to a CIK (no name in any asset
master, or an ambiguous name). The remedy uses the SEC fails-to-deliver files (twice monthly,
`settlement date | CUSIP | symbol | quantity | description | price`), which carry the issuer
name in force on each settlement day. Identity is accepted only when all of the following hold,
and every candidate decision is logged (`filings/cik_remap_log.parquet`):

1. the FTD record for the symbol overlaps the symbol's member-session span (30 days slack),
   grouped by CUSIP issuer prefix so that ticker reuse by another issuer produces separate,
   date-bounded mappings;
2. the normalized description resolves to EDGAR filers on the historical name list: exact
   match of the description or of its abbreviation expansions (HLDGS → HOLDINGS, TR → TRUST,
   FIN → FINANCIAL/FINANCE, …, every combination tried); a plain prefix only when the
   description is truncated at the file's 30-character width;
3. the candidate filer's own submissions document names the company (current or former name)
   and shows periodic or current reports (10-K/Q, 8-K, 20-F, 40-F, 6-K) inside the span (180
   days slack). If several filers pass, the one whose ticker list names the symbol is taken;
   otherwise the symbol stays ambiguous.

Symbols that fail any step keep `cik = NULL` with a reason (`ftd_no_record`,
`ftd_no_name_match`, `ftd_name_unverified`, `ftd_ambiguous`). Descriptions that mark a fund,
ETF/ETN, preferred, depositary share, unit, warrant, right or debt security (`ftd_non_common`)
identify nameless symbols that are not common equity; their events are excluded from the
trade set and counted (an identity fact, not an outcome). The coverage before and after is
in section "CIK coverage" below and in `data/research/shock/coverage/CIK_REPORT_1.md`.

Correction log: the first remap (exact names only, no non-common flag) was retracted before
the freeze and before any outcome; the manifest records the removed hashes and the reason.

## Classification (frozen)

| Class | Rule |
|---|---|
| INFO | an 8-K with a predeclared item accepted in the window by the CIK mapped for that session, **or** at least one verifiable specific Benzinga item (≤ 3 symbols, created in the window, not edited after the cutoff) whose headline is novel: TF-IDF cosine against the symbol's prior headlines (items tagging < 5 symbols, created in the 30 days before the window, not edited after the cutoff) below 0.5, the `features-v1` definition |
| UNKNOWN | not INFO and any of: no CIK mapped for the session; no Benzinga item tagging the symbol (≤ 10 symbols) in the 365 days before the cutoff; a specific item in the window edited after the cutoff. Missing or unverifiable evidence is never counted as NO_INFO |
| NO_INFO | mapped CIK with no qualifying 8-K, Benzinga coverage present, every specific item verifiable and none novel (or no specific item) |

Earnings subgroup: INFO with an 8-K Item 2.02 in the window. Sensitivities, declared here:
the phase-1a rule (any specific item counts, no novelty, UNKNOWN pooled into NO_INFO) and
novelty thresholds 0.3 and 0.7.

Look-ahead control: every news item used was created **and last edited** at or before the
16:00 ET cutoff of the shock session (`max_source_ts` is asserted per row); every 8-K was
accepted at or before the cutoff; the universe and the shock itself use only the session's own
bars and earlier ones; the entry is the next session's open.

## Trades and costs (frozen)

- Entry: open of session d+1 in the same integrity segment; long; notional $1,000.
- Exits: close of d+1 (H1), d+3 (H3), d+5 (H5); no stops; all three reported.
- Fill: entry open × (1 + half spread + 5 bps); exit close × (1 − half spread − 5 bps). Spread
  proxy by liquidity tier: 5 bps (ADV ≥ $50M), 10 bps ($10–50M), 25 bps (< $10M).
- Fees on the sell at the rates in force on the exit date (`backend/app/shock/costs.py`,
  sources inside): SEC Section 31 $23.10/M to 2018-05-21, $13.00 from 2018-05-22, $20.70 from
  2019-04-16, $22.10 from 2020-02-18, $5.10 from 2021-02-25, $22.90 from 2022-05-14, $8.00 from
  2023-02-27, $27.80 from 2024-05-22; FINRA TAF $0.000119/share (max $5.95) to 2021-12-31,
  $0.000130 ($6.49) 2022, $0.000145 ($7.27) 2023, $0.000166 ($8.30) 2024.
- Exclusions, counted: `ftd_non_common` securities; shock sessions without five following
  study sessions; events missing any bar d+1..d+5 inside the segment (delisting, halt);
  non-positive entry open. The event set is the same at all horizons.
- Dividends are not adjusted (split-adjusted bars only): a small downward bias on long returns
  across ex-dividend dates, identical across arms.

## Statistics (frozen)

- Primary: INFO − NO_INFO mean **net** return per trade, matched by stratifying on shock-size
  decile (ret/ATR, deciles fitted on INFO ∪ NO_INFO within the half) × liquidity tier, weights
  equal to the INFO count per stratum (average effect on the INFO events), session-block
  bootstrap (10,000 draws, seed 20261019), one-sided p for INFO higher; Holm across the three
  horizons within each half.
- Secondary: INFO vs zero (net and gross); earnings vs non-earnings INFO; UNKNOWN arm; the
  unmatched difference; spread-proxy-to-ATR terciles as the daily cost-to-risk covariate (the
  intraday `features-v1` cost-to-risk does not exist in daily data).
- Gross and net are reported for every arm and horizon, with mean cost per trade.
- Verdict: `supported` only if, at the same horizon, Holm-adjusted p < 0.05 in **both** halves
  and the INFO mean net return > 0 in both halves; otherwise `screen_only`, `confirm_only` or
  `not_supported`.

## Labels

Point-in-time universe with measured residual survivorship; pre-2018 delistings absent; tier
cost proxies, no historical spreads, borrow or halts; deterministic classifier only, no LLM;
a screen on delayed daily data, not a live signal.

## CIK coverage after the remedy (reported before the freeze)

Remap scope: the symbols with member sessions and no CIK after phase 1a. Verified mappings added: **1804** rows; unresolved or non-common rows: **571** (by reason below). Full tables: `data/research/shock/coverage/CIK_REPORT_1.md`.

**Mapping rows by method (after)**

| mapped_rows | method | rows | symbols |
|---|---|---|---|
| 5363 | current_ticker | 5363 | 5363 |
| 0 | no_name | 3808 | 3808 |
| 1625 | ftd_name_verified | 1625 | 1599 |
| 373 | name_exact | 373 | 373 |
| 0 | ftd_no_name_match | 233 | 217 |
| 179 | ftd_prefix_verified | 179 | 179 |
| 0 | ftd_non_common | 155 | 151 |
| 0 | ftd_ambiguous | 119 | 108 |
| 0 | ftd_no_record | 43 | 43 |
| 0 | name_ambiguous | 29 | 29 |
| 0 | none | 25 | 25 |
| 0 | ftd_name_unverified | 21 | 21 |

**Member-sessions with a CIK, by year (before, after)**

| after | ambiguous_sessions | before | member_sessions | year |
|---|---|---|---|---|
| 0.9375 | 3 | 0.7217 | 714936 | 2018 |
| 0.946 | 0 | 0.7683 | 688851 | 2019 |
| 0.9524 | 0 | 0.7837 | 707415 | 2020 |
| 0.955 | 27 | 0.7665 | 842836 | 2021 |
| 0.9583 | 0 | 0.7971 | 754318 | 2022 |
| 0.9664 | 0 | 0.8408 | 691317 | 2023 |
| 0.9755 | 0 | 0.8763 | 523215 | 2024 |

**Positive shocks with a CIK, by half**

| after | after_share | before | half | n |
|---|---|---|---|---|
| 18390 | 0.9703 | 15508 | confirmation | 18953 |
| 19276 | 0.9505 | 15285 | screening | 20280 |

**Verification log**

| decision | filings_in_span | match_kind | n | name_ok | ticker_match |
|---|---|---|---|---|---|
| fail | 0 | exact | 708 | 708 | 0 |
| pass | 1781 | exact | 1781 | 1781 | 3 |
| too_many_candidates | 0 | exact | 7 | 0 | 0 |
| no_name_match | 0 | none | 233 | 0 | 0 |
| non_common_security | 0 | none | 155 | 0 | 0 |
| fail | 0 | prefix | 199 | 199 | 0 |
| pass | 252 | prefix | 252 | 252 | 2 |
| too_many_candidates | 0 | prefix | 14 | 0 | 0 |

**Largest unresolved symbols (member sessions)**

| first_s | last_s | member_sessions | methods | names | symbol |
|---|---|---|---|---|---|
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | SUMMIT MATERIALS | SUM |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | IAC | IAC |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | ALEXANDER AND BALDWIN | ALEX |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_no_name_match | WEBSTER FINL CORP WATERBURY CN | WBS |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | SELECT MEDICAL | SEM |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_no_name_match | WALGREEN BOOTS ALLIANCE | WBA |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_non_common | PROSHARES ULTRAPRO QQQ | TQQQ |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | BLOCK | SQ |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | ASPEN TECHNOLOGY | AZPN |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | BANK | BK |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_name_unverified | NEXERA ENERGY | NEP |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_non_common | PROSHARES TR ULTRAPRO SHORT QQ | SQQQ |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | INDEPENDENT BANK | IBTX |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | CARNIVAL | CUK |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_ambiguous | VECTOR | VGR |
| 2018-01-02 | 2024-09-30 | 1697 | ftd_no_name_match | TOWNE BANK | TOWN |
| 2018-01-11 | 2024-09-30 | 1690 | ftd_non_common | SPDR PORTFOLIO S AND P 500 ETF | SPLG |
| 2018-01-02 | 2024-09-09 | 1682 | ftd_ambiguous | LIBERTY MEDIA | LSXMK |
| 2018-01-02 | 2024-09-09 | 1682 | ftd_ambiguous | LIBERTY MEDIA | LSXMA |
| 2018-01-30 | 2024-09-30 | 1678 | ftd_no_name_match | ALTAIR ENGR | ALTR |

**Classes by half and sign (1b rule)**

| by_8k | by_novel_news | earnings | half | info_class | n | share | sign |
|---|---|---|---|---|---|---|---|
| 4805 | 8983 | 3833 | confirmation | INFO | 9555 | 0.4815 | -1 |
| 0 | 0 | 0 | confirmation | NO_INFO | 9025 | 0.4548 | -1 |
| 0 | 0 | 0 | confirmation | UNKNOWN | 1263 | 0.0636 | -1 |
| 4885 | 9761 | 3856 | confirmation | INFO | 10234 | 0.54 | 1 |
| 0 | 0 | 0 | confirmation | NO_INFO | 7823 | 0.4128 | 1 |
| 0 | 0 | 0 | confirmation | UNKNOWN | 896 | 0.0473 | 1 |
| 4540 | 8314 | 3384 | screening | INFO | 9312 | 0.3651 | -1 |
| 0 | 0 | 0 | screening | NO_INFO | 13610 | 0.5336 | -1 |
| 0 | 0 | 0 | screening | UNKNOWN | 2584 | 0.1013 | -1 |
| 4762 | 9195 | 3510 | screening | INFO | 9993 | 0.4928 | 1 |
| 0 | 0 | 0 | screening | NO_INFO | 8511 | 0.4197 | 1 |
| 0 | 0 | 0 | screening | UNKNOWN | 1776 | 0.0876 | 1 |

**UNKNOWN reasons, positive shocks**

| half | no_cik | no_news_coverage | non_common_ftd | unknown | unverifiable_news |
|---|---|---|---|---|---|
| confirmation | 337 | 636 | 81 | 896 | 3 |
| screening | 711 | 1246 | 145 | 1776 | 0 |

**Novelty, positive shocks**

| half | mean_min_sim | mean_prior_headlines | novel_at_0_3 | novel_at_0_5 | novel_at_0_7 | with_specific_news |
|---|---|---|---|---|---|---|
| confirmation | 0.0919 | 4.44 | 9487 | 9761 | 9864 | 9978 |
| screening | 0.0693 | 2.56 | 9016 | 9195 | 9267 | 9295 |

## Results

### Reading the result (2026-10-19)

**Verdict `screen_only`: no repeatable long-only advantage after costs.** The rendered tables
below are copied from `data/research/shock/outcomes/RESULTS_1B_1.md` (results JSON
`results_1b_1.json`); the trade table is `outcomes/trades.parquet`. Results were appended to
this document after the freeze; the frozen version of the document is the one whose sha256 is
recorded in `protocol/freeze_1b.json`.

1. **Screening half (2018-01 to 2021-06).** The only contrast that survives Holm is the
   three-session horizon: INFO minus NO_INFO, matched, +1.06% net per trade (95% CI +0.13% to
   +1.67%, Holm p 0.033). But INFO shocks themselves lost money: -0.47% net (-0.24% gross) over
   three sessions, and the difference exists because NO_INFO shocks reversed harder (-1.06%
   net). That is a reversal of unexplained jumps, not a continuation of informed ones. At one
   and five sessions there is no difference (p 0.42 and 0.51).
2. **Confirmation half (2021-07 to 2024-09).** No difference at any horizon (matched INFO minus
   NO_INFO -0.10%, -0.40%, -0.29% net; one-sided p 0.69 to 0.93). INFO shocks earned +0.17%,
   +0.20% and +0.05% gross over one, three and five sessions, and the round trip cost about
   0.23% (spread proxy, slippage and dated fees), so the net is -0.06%, -0.03% and -0.18%. The
   apparent effect is below the cost floor, and the screening-half reversal of NO_INFO shocks
   did not repeat.
3. **Earnings.** Within INFO, earnings 8-Ks did better than other INFO events in screening at
   three sessions (+0.44% net, p 0.007) but not in confirmation (+0.13%, p 0.20).
4. **Novelty did not matter.** Benzinga headlines on shock days were almost always novel by the
   `features-v1` rule (98% of events with specific news; prior-headline corpora average 2.6 to
   4.4 items), so the 0.3 / 0.5 / 0.7 thresholds and the phase-1a rule give the same answer.
   The news-based INFO label is close to "any symbol-specific headline that day".
5. **UNKNOWN arm** (no CIK, no Benzinga coverage, or unverifiable news; 8% of positive shocks
   in screening, 4% in confirmation) behaves like the others and changes nothing. Excluded as
   non-common securities: 1,018 events; missing forward bars: 349; last five sessions: 201.
6. **Negative shocks (tabulated, never executed).** In screening, NO_INFO negative shocks kept
   falling (-2.1% gross over three sessions, -2.7% over five) while INFO ones did not; in
   confirmation neither did. Shorting was out of scope and is not supported by this either.

**Plain language.** Information-driven one-day jumps do not keep going in a way a $3,000
long-only account can harvest. Gross drift after a news-backed shock is a few tenths of a
percent at best and is smaller than the cost of trading it; the one statistically significant
contrast is in the first half only and comes from no-news shocks reversing, which disappeared in
the second half. The apparent edge is not repeatable after costs.

**What this does and does not say.** It is a screen on delayed daily data with proxy costs and
a measured-but-residual survivorship bias; it says nothing about intraday behaviour, about
selection among same-day events (the median session had 14 positive shocks), or about an
analyst's ranking of events, which was the planned role of the AI Opportunity Analyst. Those
remain open questions for separately approved tests. Strategy A, the canonical runs, the
development data and the M8 holdout were not touched.

### Frozen output


Protocol sha256 `295d2d6a15787af54396d84cc2e1c483d15fdfa81b4b588dabff4bfdda4ff445`; code sha256 `14cf26d8c072902ba227bd6a3ddea5d1bde712f231fc0b384b19c4fb85fde61d`.

Events in the table: 84582; exclusions: {'nan': 83014, 'non_common_ftd': 1018, 'missing_forward_bar': 349, 'after_last_full_window': 201}.

**Verdict: `screen_only`** (horizons passing both halves: []).


## screening: 20049 positive shocks, 870 sessions

Classes: {'INFO': 9956, 'NO_INFO': 8473, 'UNKNOWN': 1620}


| H | arm | n | gross mean | net mean | share net > 0 | mean cost |
|---|---|---|---|---|---|---|
| 1 | INFO | 9956 | -0.215% | -0.444% | 0.432 | +0.229% |
| 1 | NO_INFO | 8473 | -0.285% | -0.526% | 0.413 | +0.241% |
| 1 | UNKNOWN | 1620 | -0.248% | -0.512% | 0.401 | +0.264% |
| 3 | INFO | 9956 | -0.237% | -0.465% | 0.456 | +0.229% |
| 3 | NO_INFO | 8473 | -0.818% | -1.058% | 0.410 | +0.240% |
| 3 | UNKNOWN | 1620 | -0.152% | -0.416% | 0.440 | +0.264% |
| 5 | INFO | 9956 | -0.040% | -0.269% | 0.480 | +0.229% |
| 5 | NO_INFO | 8473 | -0.263% | -0.504% | 0.479 | +0.241% |
| 5 | UNKNOWN | 1620 | +0.289% | +0.024% | 0.485 | +0.265% |

| H | INFO - NO_INFO net (matched) | 95% CI | p | Holm p | INFO vs 0 net | p |
|---|---|---|---|---|---|---|
| 1 | +0.034% | ['-0.311%', '+0.509%'] | 0.4248 | 0.8496 | -0.444% | 1.0 |
| 3 | +1.063% | ['+0.132%', '+1.667%'] | 0.0111 | 0.0333 | -0.465% | 0.9999 |
| 5 | -0.065% | ['-1.002%', '+1.204%'] | 0.51 | 0.8496 | -0.269% | 0.9413 |

| H | gross matched diff | earnings - other INFO (net) | sens 1a | sens 0.3 | sens 0.7 |
|---|---|---|---|---|---|
| 1 | +0.034% | +0.181% (p 0.0451) | +0.077% (p 0.3441) | +0.019% (p 0.4564) | +0.044% (p 0.4023) |
| 3 | +1.065% | +0.435% (p 0.0074) | +0.911% (p 0.0074) | +1.101% (p 0.0097) | +1.057% (p 0.011) |
| 5 | -0.065% | +0.333% (p 0.0704) | -0.003% (p 0.4714) | -0.057% (p 0.5099) | -0.072% (p 0.5161) |

## confirmation: 18595 positive shocks, 810 sessions

Classes: {'INFO': 10132, 'NO_INFO': 7666, 'UNKNOWN': 797}


| H | arm | n | gross mean | net mean | share net > 0 | mean cost |
|---|---|---|---|---|---|---|
| 1 | INFO | 10132 | +0.167% | -0.059% | 0.470 | +0.225% |
| 1 | NO_INFO | 7666 | +0.269% | +0.028% | 0.469 | +0.242% |
| 1 | UNKNOWN | 797 | +0.242% | -0.032% | 0.454 | +0.273% |
| 3 | INFO | 10132 | +0.199% | -0.026% | 0.487 | +0.225% |
| 3 | NO_INFO | 7666 | +0.446% | +0.203% | 0.493 | +0.242% |
| 3 | UNKNOWN | 797 | +0.376% | +0.102% | 0.453 | +0.274% |
| 5 | INFO | 10132 | +0.047% | -0.178% | 0.479 | +0.225% |
| 5 | NO_INFO | 7666 | +0.119% | -0.122% | 0.471 | +0.242% |
| 5 | UNKNOWN | 797 | -0.369% | -0.641% | 0.456 | +0.272% |

| H | INFO - NO_INFO net (matched) | 95% CI | p | Holm p | INFO vs 0 net | p |
|---|---|---|---|---|---|---|
| 1 | -0.098% | ['-0.397%', '+0.216%'] | 0.6915 | 1.0 | -0.059% | 0.7686 |
| 3 | -0.396% | ['-0.900%', '+0.137%'] | 0.926 | 1.0 | -0.026% | 0.5716 |
| 5 | -0.287% | ['-0.901%', '+0.277%'] | 0.8346 | 1.0 | -0.178% | 0.8556 |

| H | gross matched diff | earnings - other INFO (net) | sens 1a | sens 0.3 | sens 0.7 |
|---|---|---|---|---|---|
| 1 | -0.098% | -0.053% (p 0.7249) | -0.125% (p 0.7672) | -0.089% (p 0.6772) | -0.089% (p 0.6746) |
| 3 | -0.397% | +0.125% (p 0.1989) | -0.383% (p 0.9393) | -0.413% (p 0.9371) | -0.396% (p 0.9252) |
| 5 | -0.288% | +0.164% (p 0.1925) | -0.307% (p 0.8732) | -0.274% (p 0.8262) | -0.301% (p 0.8458) |

## Negative shocks (tabulated, never executed; gross next-session returns)

{
 "screening": {
  "INFO": {
   "n": 9270,
   "mean_gross_r_1": -0.002045,
   "mean_gross_r_3": -0.006281,
   "mean_gross_r_5": -0.006464
  },
  "NO_INFO": {
   "n": 13580,
   "mean_gross_r_1": 0.003906,
   "mean_gross_r_3": -0.021125,
   "mean_gross_r_5": -0.026713
  },
  "UNKNOWN": {
   "n": 2171,
   "mean_gross_r_1": 0.001163,
   "mean_gross_r_3": -0.021471,
   "mean_gross_r_5": -0.026078
  }
 },
 "confirmation": {
  "INFO": {
   "n": 9476,
   "mean_gross_r_1": 0.0013,
   "mean_gross_r_3": 0.003175,
   "mean_gross_r_5": 0.003302
  },
  "NO_INFO": {
   "n": 8948,
   "mean_gross_r_1": -0.002273,
   "mean_gross_r_3": -0.004399,
   "mean_gross_r_5": -0.00249
  },
  "UNKNOWN": {
   "n": 925,
   "mean_gross_r_1": -0.003036,
   "mean_gross_r_3": -0.007579,
   "mean_gross_r_5": -0.004216
  }
 }
}


