# Strategy reassessment: what should AlphaScout's foundation be?

Status: **planning only**, 2026-10-19. No strategy implemented, no backtest run, no trade, no
paid call, nothing committed. Strategy A, S1, the M4 work, the canonical data and the M8
holdout are untouched.

Owner decision (2026-10-19): the recommendation in section 5 is **not adopted as a replacement**
for ORB. Information-shock continuation proceeds as a separate research strategy, long-only
first, with 1/3/5-session horizons as predeclared comparisons; the intraday track (market
intraday momentum) is kept for comparison. Feasibility findings and the smallest valid
experiment are in `docs/INFO_SHOCK_FEASIBILITY.md`; the survivorship statements in section 3
are superseded there (Alpaca does serve daily bars for delisted names).

## 1. Is long-only 5-minute ORB on the fixed 200-stock universe the right foundation?

No. Four independent findings, three of them ours, point the same way.

1. **No gross edge, full cost exposure.** On 14,283 out-of-sample signals the strategy makes
   +0.01R before costs and −0.12R after (costs about 0.13R per trade, two-thirds slippage).
   It turns over 100% a day; strategies with that turnover rarely survive costs
   ([Novy-Marx & Velikov 2016](https://nber.org/papers/w20721)). Every filter we tested
   (context features, opening-volume selection) explained at most a few hundredths of R and
   none replicated across halves.
2. **The universe is the most efficient corner of the market.** Intraday predictability
   concentrates in smaller, cheaper, less liquid names ([Aït-Sahalia et al.](https://www.nber.org/papers/w30366);
   [Chan 2003](https://academicnewsletter.sufe.edu.cn/info/357702);
   [Jiang, Li & Wang 2021](https://papers.ssrn.com/abstract=2679614)) and in event-driven moves.
   The 200 most liquid large caps, chosen as of one date, are where edges are smallest and
   survivorship bias is baked in.
3. **The breakout buys strength at the wrong time of day.** Attention-driven buying inflates
   opens and reverses intraday ([Berkman et al. 2012](https://ideas.repec.org/a/cup/jfinqa/v47y2012i04p715-741_00.html));
   individual-stock intraday winners reverse in the last 30 minutes
   ([Baltussen, Da & Soebhag 2025, working paper](https://academicweb.nd.edu/~zda/EOD.pdf)), which is
   exactly when our forced flatten sits. Momentum's profits accrue overnight, not intraday
   ([Lou, Polk & Skouras 2019](https://researchonline.lse.ac.uk/id/eprint/119010)).
4. **Long-only discards the stronger half of the one effect that works.** News-driven drift
   is strongest after bad news ([Chan 2003](https://academicnewsletter.sufe.edu.cn/info/357702);
   [Lopez-Lira & Tang](https://arxiv.org/abs/2304.07619)). A long-only day trade cannot use it.

ORB remains the canonical baseline for comparison. It should not remain the foundation.

## 2. Candidates with the strongest evidence

### Candidate 1: information-shock continuation (event-driven momentum)

**The evidence.** Large price moves accompanied by information drift further; moves without
information reverse ([Savor 2012, *JFE*](https://ideas.repec.org/a/eee/jfinec/v106y2012i3p635-659.html)).
The news-driven component of returns continues for several days, net of costs, and more so
when investors are distracted ([Jiang, Li & Wang 2021, *JFE*](https://papers.ssrn.com/abstract=2679614)).
Stale news reverses, novel news does not ([Tetlock 2011, *RFS*](https://ideas.repec.org/a/oup/rfinst/v24y2011i5p1481-1512.html)).
Overnight news explains a large part of overnight returns and of the continuation/reversal that
follows ([Glasserman et al. 2025, preprint](https://arxiv.org/abs/2507.04481)). After earnings
surprises, abnormal returns accrue overnight for weeks while intraday trades against them
([Gamm, working paper](https://madoc.bib.uni-mannheim.de/54456);
[Liu, Hope & Hu 2023, *J. Corporate Finance*, China](https://ideas.repec.org/a/eee/corfin/v82y2023ics0929119923001207.html)).
LLM-classified headlines predict the subsequent drift, mainly for small stocks and bad news
([Lopez-Lira & Tang](https://arxiv.org/abs/2304.07619)); an LLM reading news improved a
momentum strategy in a period after the model's training cutoff
([Anic et al. 2025](https://arxiv.org/abs/2510.26228)).

**What it implies.** The effect lives on a horizon of **one to several days**, and much of it
accrues **overnight**. A pure intraday version captures the weakest slice, and the literature
says the intraday leg often trades *against* the news. An honest design holds positions for a
predeclared 1–5 sessions, long **and** short.

| Element | Design |
|---|---|
| Trigger | A material, novel, company-specific information event: 8-K Item 2.02 or other material items, or symbol-specific news with high novelty, accompanied by a price shock of at least k × ATR (k predeclared, e.g. 2) in the direction of the news |
| Entry | After the initial reaction, not before: e.g. at the open following an overnight event, or N minutes after an intraday event; direction = news direction |
| Exit | Fixed horizon (1, 3 or 5 sessions, predeclared) or a stop in ATR units; no intraday forced flatten |
| Data | News with timestamps (Alpaca/Benzinga, free, real-time WebSocket available); EDGAR 8-K metadata (free; real-time via EDGAR feeds with about a minute's delay); daily and 5-minute bars; a wider universe |
| Execution | Entry at the open or after an event is less latency-sensitive than a 5-minute breakout; overnight gap risk needs sizing by overnight volatility, since stops do not protect overnight |
| Main risks | Overnight gaps; shorting constraints (fine in paper, hard-to-borrow live); event clustering (earnings season); small-cap costs; LLM contamination in any historical classification |
| Where AI adds measurable value | Deciding **whether a shock is information-based**, its **direction for shareholders**, its **novelty** and **materiality**: the same job Savor did with analyst reports and Lopez-Lira with headlines. This is the demonstrated LLM capability, and the strategy's core decision. Deterministic proxies (8-K items, news presence, novelty score) give the comparator |

### Candidate 2: market intraday momentum (index ETF, last half-hour)

**The evidence.** The S&P 500 ETF's return from the prior close through the first half-hour
predicts its last-half-hour return; stronger on volatile, high-volume and macro-news days
([Gao, Han, Li & Zhou 2018, *JFE*](https://profiles.wustl.edu/en/publications/market-intraday-momentum/)).
Replicated in more than 60 futures markets over 1974–2020 and tied to gamma hedging
([Baltussen, Da, Lammers & Martens 2021, *JFE*](https://pure.eur.nl/en/publications/hedging-demand-and-market-intraday-momentum/));
present in 12 of 16 developed markets ([Nottingham working paper](https://nottingham-repository.worktribe.com/OutputFile/5273196)).
This is the best-replicated purely intraday effect in the literature.

**Limits.** Out-of-sample R² about 2%; a simple SPY rule earned about 6% a year gross in the
original sample; the effect reverses over following days; I found no dedicated 2020–2024
net-of-cost replication, so post-publication decay is unknown.

| Element | Design |
|---|---|
| Trigger | Sign (or size) of SPY's return from the prior close to 15:30 ET (Baltussen variant) or to 10:00 ET (Gao variant), predeclared |
| Entry / exit | Enter at 15:30, exit at the close; one trade a day, long or short (both executable in a $3,000 Alpaca margin account under the 2026-06-04 intraday margin framework; the earlier cash-account caveat was outdated) |
| Data | SPY 5-minute bars only; **free SIP history back to 2016**, so a long never-examined window exists; no stock universe, **no survivorship problem** |
| Execution | SPY spread about 1 bp; IEX real-time is adequate for an index ETF; latency irrelevant at a 15:30 decision |
| Main risks | Small expected return per trade, so costs matter; decay after publication; macro-news-day concentration |
| Where AI adds value | Little. Conditioning on macro-news days is a calendar lookup. Its value to AlphaScout is as an **infrastructure and discipline test**: can our pipeline capture a documented effect net of costs, prospectively? |

### Candidate 3: Gap & Go, and why it collapses into candidate 1

The generic rule (buy large gap-ups at the open) is contradicted by the evidence: opens are
inflated by attention-driven retail buying and reverse intraday
([Berkman et al. 2012](https://ideas.repec.org/a/cup/jfinqa/v47y2012i04p715-741_00.html)); overnight
returns followed by daytime reversals are a persistent pattern
([Akbas, Boehmer, Jiang & Koch 2022, *JFE*](https://ideas.repec.org/a/eee/jfinec/v145y2022i3p850-875.html));
the reversal is strongest in small illiquid names and negative after costs (an unreviewed
2011–2024 thesis). Gaps **with** information continue; gaps **without** reverse
([Savor 2012](https://ideas.repec.org/a/eee/jfinec/v106y2012i3p635-659.html)). So "Gap & Go"
only works as "news-driven gap continuation", which is candidate 1 entered at the open. Fading
no-news gaps is a short-side variant whose evidence is in exactly the names where costs and
borrow kill it.

### Mentioned for completeness: cross-sectional end-of-day reversal

Buying the day's intraday losers at 15:30 and selling at the close is "economically and
statistically highly significant" in a 2025 working paper
([Baltussen, Da & Soebhag](https://academicweb.nd.edu/~zda/EOD.pdf)), attributed to retail
attention and short-seller risk management. Unreviewed, cost treatment unverified, and it is a
pure price-pressure effect with no role for AI. Worth a predeclared free check later, not a
foundation.

## 3. Universe: wider and dynamic, with the survivorship problem stated

- **What the evidence wants.** Information-shock effects are strongest in small and mid caps
  and in less-covered names. A universe should be **selected daily by rule** (price above a
  floor, dollar volume above a floor, listed common stock or ADR), not frozen.
- **What our data allows.** Alpaca's bars endpoint does not return history for delisted
  symbols (users report empty results for inactive tickers; staff confirm OTC-delisted series
  stop and are forward-filled) ([Alpaca forum](https://forum.alpaca.markets/t/get-historical-data-for-inactive-stocks/10097),
  [Alpaca forum](https://forum.alpaca.markets/t/is-there-a-way-to-get-a-list-of-supported-symbols-by-the-historical-api-also-how-are-mergers-handled-in-the-historical-data/8082)).
  Any *historical* wide universe built from Alpaca is survivors-only, and the bias is largest
  exactly where candidate 1's effects are strongest (small caps that later failed).
- **Options.**
  1. **Prospective, free, bias-free:** build the universe daily from the live asset list from
     now on; every name that later delists stays in the record. This is the clean path for
     any strategy we trade forward.
  2. **Historical, paid, bias-free:** Massive (formerly Polygon) claims 32,000+ active and
     delisted tickers with point-in-time symbols; individual plans from $29 (delayed) to $199
     (real-time) a month, history depth and delisted minute-bar coverage by plan unverified
     ([Massive](https://massive.com/landing/trading-data), [pricing summary](https://apicostcalc.com/polygon.html)).
     Worth it only after a free screen says candidate 1 deserves a historical test.
  3. **Historical, free, biased:** Alpaca daily bars back to 2016 for the current active list
     (about 1,000 names above $5 and $1M ADV). Usable for a labelled screen, never for a
     claim.
- **Live data constraint stays.** On the Basic plan single-stock intraday decisions see IEX
  only, with SIP 15 minutes late; real-time SIP needs the paid plan ($99 a month). Candidate 2
  (SPY) and the open-based variant of candidate 1 are the least exposed to this.

## 4. Where AI analysis adds measurable value

| Layer | Deterministic comparator | AI's claim | How it is measured |
|---|---|---|---|
| Is the shock information-based? | 8-K item codes, news presence, novelty score | Reads the text: results vs rumour vs roundup | Agreement with hand labels; incremental drift prediction over the comparator, prospectively |
| Direction and materiality | Sign of the price move | Direction for shareholders when price and headline disagree; materiality tiers | Same |
| Market context | SPY/sector return, volatility regime, macro-day calendar | Explains contradictions (positive news, market selling off) | Only if arm E beats D2 on the same dossier |
| Price action | Computed features | None demonstrated; candles stay out of the prompt | The E+C ablation, if ever |

Everything historical the LLM touches is contaminated (its training data covers the period);
AI's value can only be shown **prospectively** or with a model whose cutoff predates the test
window. That is unchanged from the Analyst Framework.

## 5. Recommendation

**Make information-shock continuation (candidate 1) the foundation**, on a dynamically
selected wide universe, long and short, with a predeclared 1–5-session horizon, and keep the
**AI Opportunity Analyst as the core decision layer** of that strategy, because classifying
information is the one thing an LLM has been shown to do and the one thing the strategy
depends on. Run **market intraday momentum on SPY (candidate 2)** in parallel as a cheap,
AI-free, survivorship-free benchmark that tests whether our pipeline can capture a replicated
edge net of costs at all. Keep ORB-A as the frozen baseline for comparison only.

This changes two assumptions in the original spec, and you should decide them explicitly:
- **Holding period:** days, not hours. Overnight gap risk enters the risk engine (sizing by
  overnight volatility; no stop protection overnight).
- **Direction:** long and short in the paper account.

## 6. A small, predeclared evaluation plan that does not re-mine the same data

The development window (2024-10-16 → 2026-04-15) has now been examined three times (ORB,
features, selection). The plan below uses data we have **never looked at** for the new
hypotheses, and keeps the holdout for M8.

**Phase 1 (free, deterministic, about 2 weeks of work; no LLM, no paid data)**
1. **Fetch** Alpaca daily SIP bars 2016-01 → 2024-09 for the current active list above $5
   and $1M ADV (about 1,000 names; survivors-only, labelled), plus Benzinga news 2016 → 2024-09
   and EDGAR 8-K metadata for those CIKs. SPY/QQQ 5-minute bars 2016-01 → 2024-09.
2. **Freeze and hash two protocols before any outcome:**
   - **Shock test (candidate 1):** among daily moves of at least 2 ATR, compare the next 1-,
     3- and 5-session returns (direction-signed) for moves **with** a material event (8-K 2.02
     or other material items within 24 h, or novel symbol-specific news) against moves
     **without**, long and short separately, with realistic costs (spread proxy by liquidity
     tier, 5 bps slippage, dated fees). Screening 2016–2020, confirmation 2021–2024-09, Holm
     across the three horizons; retention-matched random and liquidity-matched controls as in
     `sip-test-v1`.
   - **Market intraday momentum test (candidate 2):** on SPY and QQQ, the Gao and Baltussen
     variants, net of spread and 5 bps slippage, screening 2016–2020, confirmation
     2021–2024-09; a sign test and a bootstrap CI on net return per trade.
3. **Report both** with the same honesty rules: effect sizes with CIs, "fewer trades" controls,
   survivorship and data-plan caveats. Decide on paid survivorship-free data only if the shock
   test is supported.

**Phase 2 (prospective, free except data plan if needed)**
4. Shadow the supported candidate(s) from the next session with a daily rule-built universe,
   logging every event, decision and executable price; the AI analyst runs on candidate 1's
   events only (about $1–2 a day), compared against the deterministic classifier on identical
   dossiers; predeclared checkpoints every 500 events.

**Phase 3**
5. Only a candidate that survives phases 1 and 2 gets the integrated evaluation on the M8
   holdout, once, at the end.

**Rules.** One frozen protocol per hypothesis, hashed and committed before the run; no
threshold search; every result reported; no LLM on historical data; no change to A, S1 or the
canonical runs; no holdout read before phase 3.
