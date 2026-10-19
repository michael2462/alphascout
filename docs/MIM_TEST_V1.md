# mim-test-v1: market intraday momentum on SPY and QQQ (frozen protocol)

Status: **frozen before any closing price was read for a return; evaluation complete, verdict `not_supported` (section 6).** The protocol is the
dictionary returned by `backend/app/mim/protocol.py::protocol()`; its SHA-256 and the SHA-256
of the code in `backend/app/mim/` are recorded in the store
(`data/research/mim/protocol/freeze.json`) and below. The session table (which carries the
closing prices) and the outcomes are built only by steps that re-check both hashes, and the
freeze step refuses to run once either exists. The information-shock track is paused after
`shock-test-v1` (`SHOCK_TEST_V1.md`); its code and the AI Opportunity Analyst architecture are
preserved unchanged. No holdout access, paid model call, trade or production change.

**Freeze log**
- 2026-10-19: protocol frozen after the raw bars were stored and before the session table or any return existed. Protocol sha256: `632b43c03d2ab4ca2dcae4f0be586da5cf610c2d46d982a9f7940820620e9f3c`. Code sha256 (`backend/app/mim/*.py`): `9c1201ecfa7692ce7d9d62c88035417c0c36e108ffdd75ab5c7c3fa3196102bf`.

## 1. Evidence review

| Source | Market and sample | Finding | Costs |
|---|---|---|---|
| Gao, Han, Li, Zhou, *Market intraday momentum*, JFE 2018 | SPY (ETF), 1993–2013, half-hour returns | First half-hour return (from the prior close) predicts the last half-hour return: slope 6.94 (×100), R² 1.6%; out-of-sample R² 1.2% (1.8% adding the twelfth half-hour). Stronger on volatile, high-volume, recession and macro-news days; present in ten other liquid ETFs | Timing strategy stays profitable after costs that reduce returns by 1.22–4.30% a year, i.e. institutional costs of roughly 0.5–1.7 bps per round trip |
| Baltussen, Da, Lammers, Martens, *Hedging demand and market intraday momentum*, JFE 2021 | 60+ futures (equity, bond, commodity, currency), 1974–2020 | Return of the rest of the day predicts the last 30 minutes; economically and statistically strong everywhere; reverts over following days; linked to gamma hedging by option market makers and leveraged ETFs | Futures costs (a fraction of a bp); no ETF execution modelled |
| Li, Sakkas, Urquhart, *Intraday time series momentum: global evidence*, JFM 2022 | 16 developed markets | Effect present across markets; stronger when liquidity is low, volatility high and information discrete | Academic cost assumptions |
| Zarattini, Aziz, Barbon, *Beat the Market* (SFI working paper 24-97, 2024) | SPY, 2007–early 2024, a different rule (noise-area breakout with VWAP trailing stops, entries any time of day) | Claims 19.6% a year, Sharpe 1.33 net of $0.0035/share commission and $0.001/share slippage | An informal public re-implementation found smaller returns and a low Sharpe; not peer reviewed; not the academic rule |
| APAC replication, Pacific-Basin Finance Journal 2023 | Asia-Pacific index ETFs | Effect found only in China and Japan | Shows the effect is not universal |

What the evidence does and does not say:

- The statistical effect is well documented, peer reviewed, found in several markets and in two
  different signal definitions (first half-hour; rest of day). Mechanisms (late informed trading,
  gamma hedging flows into the close) are plausible and structural rather than a data artefact.
- The economic size is a few basis points per trade. Gao's own cost sensitivity implies the
  strategy survives round trips of about 1–2 bps, which is institutional or futures execution.
  Baltussen's results are futures results. Neither paper models an ETF retail fill.
- **No peer-reviewed study shows the SPY rule surviving 2014–2024 net of costs.** The
  practitioner claims that do exist use a different, more complex rule and have not replicated
  cleanly. The question for us is exactly the unanswered one: does the simple, predeclared
  rule earn more than a realistic round trip on SPY and QQQ after 2013, and after 2020?
- Applicability of futures results to ETFs: SPY and QQQ are the most liquid ETFs; their quoted
  spread is one cent (0.2 bps on SPY) and a small order fills at the touch. The futures cost
  advantage is therefore small for *these two* ETFs; the real differences are the closing
  auction, which a market-on-close order hits exactly (Alpaca `cls` time in force, cutoff
  15:50 ET), and no leverage beyond the intraday margin framework.

## 2. Account rules for the $3,000 mandate (corrected 2026-10-19)

The earlier drafts assumed the pattern-day-trader rule. That is outdated. FINRA retired the
PDT provisions of Rule 4210 on 2026-06-04 (Regulatory Notice 26-10) and Alpaca replaced them
with an intraday margin framework (Alpaca blog of 2026-04-27, updated 2026-06-04; docs "The
intraday margin rule"). What applies to us:

- No day-trade counting and no $25,000 minimum. Intraday buying power is dynamic and includes
  intraday gains; pre-trade checks reject orders that would create a margin deficit.
- Leverage-enabled accounts with at least $2,000 equity get 4x intraday buying power;
  Regulation T applies overnight; margin calls are due in two business days; repeated unmet
  calls bring a 90-day restriction. All Alpaca accounts are limited-purpose margin accounts.
- Short positions and intraday debits need at least $2,000 equity, which $3,000 satisfies.
  SPY and QQQ are easy to borrow; the paper account charges no borrow fee, and the live fee on
  these two is near zero. Regulation SHO Rule 201 applies after a 10% decline, rare for index
  ETFs but not impossible; such sessions are not excluded in the backtest and are reported if
  they occur.
- Therefore **all three arms (long-short, long-only, short-only) at 1x notional are
  executable** in the mandate: one position in one ETF, opened at 15:30 and closed at the
  auction. Research-only items are the volatility subset, the regression diagnostics, the
  last-bar exit sensitivity and the baseline cost set.

## 3. Frozen experiment

| Element | Definition |
|---|---|
| Instruments | SPY, QQQ |
| Data | Alpaca SIP 1-minute bars (raw) and daily bars (raw), 2016-01-04 → 2024-09-30, write-once hashed store `data/research/mim/`; regular session only (09:30–15:59 bars); early-close sessions excluded via the exchange calendar. The development window (2024-10-16 →) and the M8 holdout are never read |
| Halves | Screening 2016-01 → 2020-12; confirmation 2021-01 → 2024-09 |
| Signal `gao` | close of the 09:59 bar / prior session official close − 1 |
| Signal `baltussen` | close of the 15:29 bar / prior session official close − 1 |
| Direction | sign of the signal; no trade when exactly 0 |
| Entry | open of the 15:30 bar (first trade at or after 15:30:00); if absent, the first bar 15:31–15:34, flagged `entry_late`; later → session excluded |
| Exit `moc` (primary) | the official closing auction print, proxied by the session's daily bar close; no spread or slippage on the auction print; the MOC order is entered at 15:30, well before the 15:50 cutoff |
| Exit `last` (sensitivity) | market exit at the close of the 15:59 bar with the cost set applied: the missed or rejected MOC case |
| Blended sensitivity | 0.95 × moc + 0.05 × last per trade (a 5% MOC miss rate, predeclared) |
| Auction-price difference | the distribution of (auction print / 15:59 close − 1) is reported in bps (mean, mean absolute, p50, p90, share above 2 bps) |
| Notional | $3,000, one position at 1x |
| Cost set `touch` (primary) | 0.5 bps half spread + 1 bp slippage against the direction on each market leg |
| Cost set `baseline` | 0.5 bps half spread + 5 bps slippage, the ORB single-stock assumption |
| Fees | SEC Section 31 and FINRA TAF at the dated rates on the sell leg (exit of a long, entry of a short), `backend/app/mim/costs.py` with sources: $18.40/M to 2016-02-15, $21.80 from 2016-02-16, $23.10 from 2017-07-04, then the schedule verified for the shock test; TAF $0.000119 to 2021, $0.000130 in 2022, $0.000145 in 2023, $0.000166 in 2024. No commission; no borrow fee |
| Arms | long-short (primary), long-only, short-only; each with gross and net under both cost sets and both exits |
| Exclusions | early-close sessions; the first session (no prior close); sessions missing the signal bar, an entry bar in 15:30–15:34, the 15:59 bar or the daily close; sessions with fewer than 300 regular bars; a split check raises if the open gaps more than 20% from the prior close |
| Primary statistic | mean net return per trade of the long-short arm, moc exit, touch costs; one-sided p from a 10,000-draw bootstrap over sessions (seed 20261019); Holm across the four instrument × signal tests within each half |
| Research arms | in-sample OLS of the last-half-hour return on the signal (slope, t, R²) per half; out-of-sample R² in confirmation with the screening slope; by-year means; the volatility subset (prior-session range above its trailing 252-session median, at least 60 sessions) |
| Verdict | `supported` only if some instrument × signal has Holm p < 0.05 in **both** halves with a positive primary net mean in both halves **and** a positive net mean under the baseline cost set in both halves; `screen_only` / `confirm_only` when the Holm condition holds in one half; `both_halves_but_not_net_positive`; otherwise `not_supported` |

## 4. What justifies continuing, and what stops us

Continuing was justified by three things together: peer-reviewed evidence under two
independent signal definitions, free data and a one-day build, and an open question that
decides whether this direction can matter for a small account. The stop rules, frozen:

1. **Stop** if the gross mean last-half-hour return per trade of the primary arm is below 5 bps
   in either half for every instrument and signal. A round trip at the baseline set costs about
   11 bps, and even the touch case (≈ 1.5 bps plus fees) leaves no margin at that size. No
   optimisation is allowed to rescue it.
2. **Stop** if the primary net mean is not positive with Holm-adjusted p < 0.05 in **both**
   halves for the same instrument and signal. A screening-only result is recorded and the track
   is parked, as with the shock test.
3. **Stop** if the effect is positive only before 2020 (by-year table, reported, no retest).
4. **Continue to a prospective paper test only if**, in addition, the net mean under the
   baseline cost set is positive in both halves for that instrument and signal.

Power: about 1,250 sessions per half per instrument; last-half-hour return SD about 0.25–0.35%,
so the standard error of a mean is about 1 bp. A 3–4 bp effect is detectable; a 1 bp effect
is not, and a 1 bp effect would not pay anyway.

## 5. Reassessment of costs, universe and execution assumptions

- **Costs did not kill the shock result; the absence of drift did.** For intraday momentum the
  opposite holds: the documented effect is a few bps, so the cost model decides everything,
  which is why two cost sets are carried.
- **The universe caps at $100.** `m2-dev` excludes SPY, QQQ and most mega caps by the price
  rule; whole-share sizing for $3,000 was the reason. Fractional or notional orders remove it.
- **Day-trading rules no longer bind.** Under the intraday margin framework a $3,000 account
  can take one intraday position a day, long or short, in an easy-to-borrow ETF. The
  constraint that remains is size: one position, no meaningful diversification, and a 4x
  intraday buying power that this protocol does not use.
- **Execution.** Next-bar-open fills with slippage are the right model for single stocks. For
  SPY and QQQ the touch model is realistic and the closing auction gives an exact, observable
  exit price. If the effect exists only at the auction print, the live version must use `cls`
  orders, which the broker adapter does not yet send.

## 6. Results

### Reading the result (2026-10-19)

**Verdict `not_supported`: neither signal on either ETF earns a realistic round trip, in
either half.** Tables below are copied from `data/research/mim/outcomes/RESULTS_1.md`
(`results_1.json`, trade table `outcomes/trades.parquet`). Results were appended after the
freeze; the frozen document is the version whose sha256 is recorded in `protocol/freeze.json`.

1. **Stop rule 1 fires.** The gross mean last-half-hour return of the sign strategy is between
   -0.8 and +2.3 bps per trade in screening and between -2.4 and +0.9 bps in confirmation, for
   every instrument and signal. Nothing reaches the 5 bps floor. The touch round trip costs about
   1.6 bps plus fees and the baseline round trip about 11 bps, so net means are negative almost
   everywhere (best case QQQ rest-of-day in screening: +0.6 bps net under touch costs, p 0.29,
   -3.4 bps under baseline costs).
2. **No test passes Holm in either half.** All four Holm-adjusted p-values are 1.0 in both
   halves. Stop rule 2 also fires.
3. **The one real signal does not survive.** On QQQ the regression of the last-half-hour return
   on the signal is significant in screening (first half-hour: t 5.8, R-squared 2.6%; rest of
   day: t 5.0, R-squared 2.0%), the same order as the published SPY estimates. In confirmation
   the slopes are slightly negative (t -1.6 and +0.6) and the out-of-sample R-squared with the
   screening slope is negative (-7.3% and -3.2%). On SPY there is no slope in either half. The
   by-year table shows the screening effect concentrated in 2018 and 2020, the two volatile
   years, which stop rule 3 treats as a warning and not as a strategy.
4. **Volatility subset.** Conditioning on a wide prior-session range gives +2.6 to +3.3 bps net
   on QQQ in screening and nothing on SPY or in confirmation. Declared as research only; it
   does not change the verdict.
5. **Execution realism.** The 15:30 bar was never missing (late-entry share 0%). The auction
   print differed from the 15:59 close by 1.7 bps on average in absolute terms (p90 3.5 bps,
   23% of sessions above 2 bps), the same size as the whole effect, so an implementation that
   missed the auction would have no edge even if the signal were real. The 5% missed-MOC blend
   moves means by under 0.1 bp.
6. **Arms.** Long-only and short-only behave like the combined arm; neither side carries a
   hidden edge. All three were executable under the current account rules, so the answer does
   not depend on account mechanics.

**Plain language.** The academic intraday momentum pattern is present in our data as a weak
statistical relation on QQQ before 2021 and absent on SPY, and it earned one or two basis points
a day gross at best. That is less than it costs to trade even at the touch, and the relation
reversed sign after 2020. There is no repeatable advantage after realistic costs, and nothing
here is worth a paper test.

### Frozen output


Protocol sha256 `632b43c03d2ab4ca2dcae4f0be586da5cf610c2d46d982a9f7940820620e9f3c`; code sha256 `9c1201ecfa7692ce7d9d62c88035417c0c36e108ffdd75ab5c7c3fa3196102bf`.

Rows 8800, eligible 8726; late entry bar share 0.0; auction minus 15:59 close (bps): {'mean': 0.049, 'mean_abs': 1.725, 'p50_abs': 0.929, 'p90_abs': 3.458, 'share_abs_over_2bps': 0.2324}.

**Verdict: `not_supported`**; supported tests []; gross below 5 bps everywhere: True.


## screening (1247 sessions)

| test | arm | n | gross moc bps | net moc touch bps (CI) | p | Holm p | net moc baseline bps | net last touch bps | blend touch bps |
|---|---|---|---|---|---|---|---|---|---|
| SPY:gao | long_short | 1242 | -0.782 | -2.489 [-4.35, -0.61] | 0.9953 | 1.0 | -6.488 | -3.585 | -2.544 |
| SPY:gao | long_only | 676 | -0.931 | -2.638 [-4.92, -0.18] | 0.9823 |  | -6.635 | -3.807 | -2.696 |
| SPY:gao | short_only | 566 | -0.604 | -2.311 [-5.36, 0.68] | 0.9343 |  | -6.314 | -3.32 | -2.361 |
| SPY:baltussen | long_short | 1245 | 0.901 | -0.806 [-2.69, 1.1] | 0.7973 | 1.0 | -4.806 | -1.82 | -0.857 |
| SPY:baltussen | long_only | 699 | 0.64 | -1.068 [-3.33, 1.42] | 0.8138 |  | -5.065 | -2.175 | -1.123 |
| SPY:baltussen | short_only | 546 | 1.235 | -0.472 [-3.51, 2.55] | 0.6261 |  | -4.474 | -1.366 | -0.516 |
| QQQ:gao | long_short | 1245 | 1.771 | 0.061 [-2.08, 2.31] | 0.4717 | 1.0 | -3.938 | -1.599 | -0.022 |
| QQQ:gao | long_only | 688 | 1.755 | 0.045 [-2.38, 2.69] | 0.5018 |  | -3.953 | -1.745 | -0.045 |
| QQQ:gao | short_only | 557 | 1.791 | 0.082 [-3.64, 3.95] | 0.4835 |  | -3.92 | -1.419 | 0.007 |
| QQQ:baltussen | long_short | 1242 | 2.317 | 0.607 [-1.55, 2.83] | 0.2873 | 1.0 | -3.393 | -1.298 | 0.512 |
| QQQ:baltussen | long_only | 725 | 2.14 | 0.43 [-1.84, 2.88] | 0.3594 |  | -3.568 | -1.55 | 0.331 |
| QQQ:baltussen | short_only | 517 | 2.565 | 0.855 [-3.23, 4.99] | 0.3467 |  | -3.147 | -0.945 | 0.765 |

| test | OLS n | slope | t | R2 | OOS R2 | vol-high n | vol-high net bps |
|---|---|---|---|---|---|---|---|
| SPY:gao | 1246 | -0.00734 | -0.599 | 0.00029 |  | 577 | -2.192 |
| SPY:baltussen | 1246 | -0.00027 | -0.031 | 0.0 |  | 579 | -0.181 |
| QQQ:gao | 1245 | 0.07278 | 5.758 | 0.02598 |  | 590 | 2.594 |
| QQQ:baltussen | 1245 | 0.04319 | 5.001 | 0.01973 |  | 589 | 3.251 |

By year, primary net bps:

- SPY:gao: {'2016': -2.534, '2017': -2.399, '2018': -2.127, '2019': -1.802, '2020': -3.571}
- SPY:baltussen: {'2016': -2.103, '2017': -2.868, '2018': -0.634, '2019': -1.231, '2020': 2.781}
- QQQ:gao: {'2016': -1.775, '2017': -1.819, '2018': 1.576, '2019': -1.982, '2020': 4.299}
- QQQ:baltussen: {'2016': -1.374, '2017': -1.426, '2018': 3.449, '2019': -1.664, '2020': 4.058}

## confirmation (936 sessions)

| test | arm | n | gross moc bps | net moc touch bps (CI) | p | Holm p | net moc baseline bps | net last touch bps | blend touch bps |
|---|---|---|---|---|---|---|---|---|---|
| SPY:gao | long_short | 936 | -0.495 | -2.123 [-3.91, -0.38] | 0.9912 | 1.0 | -6.123 | -3.824 | -2.208 |
| SPY:gao | long_only | 529 | -1.272 | -2.899 [-5.07, -0.8] | 0.9979 |  | -6.895 | -4.608 | -2.984 |
| SPY:gao | short_only | 407 | 0.516 | -1.116 [-4.0, 1.86] | 0.7701 |  | -5.118 | -2.804 | -1.2 |
| SPY:baltussen | long_short | 936 | 0.544 | -1.085 [-2.83, 0.61] | 0.8904 | 1.0 | -5.084 | -2.826 | -1.172 |
| SPY:baltussen | long_only | 497 | -0.376 | -2.001 [-4.14, 0.17] | 0.9633 |  | -5.998 | -3.762 | -2.089 |
| SPY:baltussen | short_only | 439 | 1.585 | -0.048 [-2.87, 2.75] | 0.5022 |  | -4.05 | -1.767 | -0.134 |
| QQQ:gao | long_short | 934 | -2.42 | -4.05 [-6.03, -2.08] | 1.0 | 1.0 | -8.049 | -5.562 | -4.125 |
| QQQ:gao | long_only | 522 | -2.821 | -4.448 [-7.0, -1.94] | 0.9999 |  | -8.444 | -5.856 | -4.518 |
| QQQ:gao | short_only | 412 | -1.912 | -3.545 [-6.73, -0.44] | 0.989 |  | -7.549 | -5.19 | -3.628 |
| QQQ:baltussen | long_short | 935 | 0.904 | -0.726 [-2.67, 1.23] | 0.7638 | 1.0 | -4.725 | -1.891 | -0.784 |
| QQQ:baltussen | long_only | 508 | 0.226 | -1.401 [-3.9, 1.09] | 0.8636 |  | -5.399 | -2.491 | -1.456 |
| QQQ:baltussen | short_only | 427 | 1.71 | 0.078 [-3.04, 3.22] | 0.4749 |  | -3.924 | -1.176 | 0.015 |

| test | OLS n | slope | t | R2 | OOS R2 | vol-high n | vol-high net bps |
|---|---|---|---|---|---|---|---|
| SPY:gao | 936 | -0.02503 | -1.956 | 0.00408 | 0.00127 | 420 | -1.924 |
| SPY:baltussen | 936 | 0.00401 | 0.458 | 0.00022 | -0.0008 | 420 | -1.395 |
| QQQ:gao | 936 | -0.01757 | -1.632 | 0.00284 | -0.07282 | 420 | -4.221 |
| QQQ:baltussen | 936 | 0.004 | 0.555 | 0.00033 | -0.032 | 420 | 0.776 |

By year, primary net bps:

- SPY:gao: {'2021': -4.787, '2022': -3.157, '2023': 0.554, '2024': -0.717}
- SPY:baltussen: {'2021': -1.575, '2022': 2.438, '2023': -1.302, '2024': -4.85}
- QQQ:gao: {'2021': -4.793, '2022': -5.197, '2023': -3.01, '2024': -2.896}
- QQQ:baltussen: {'2021': -0.318, '2022': 2.794, '2023': -2.226, '2024': -3.97}

