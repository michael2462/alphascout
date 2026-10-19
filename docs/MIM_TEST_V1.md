# mim-test-v1: market intraday momentum on SPY and QQQ (frozen protocol)

Status: **frozen before any closing price was read for a return.** The protocol is the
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

RESULTS_PLACEHOLDER
