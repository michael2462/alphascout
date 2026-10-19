# AlphaScout Analyst Framework (revision 3)

Status, 2026-10-18: the AI-centered direction is **approved as provisional**. Steps 1–2
(deterministic data layer and the zero-LLM screen) are **implemented and frozen** in
`backend/app/features/`; the protocol is [FEATURES_TEST_V1.md](FEATURES_TEST_V1.md) and the
results section is appended at the end of this document once the screen has run. The AI arms
are not implemented. No paid calls, no trading, no production or canonical-data changes, and
the holdout is preserved.

**What changed in revision 3**
- **AI-centered.** An AI analyst evaluates the *whole* ORB opportunity: technical, market,
  news and setup context.
- **Fair test.** It is compared against deterministic models given the same information,
  against ORB alone, and against a news-only AI.
- **Raw candles get their own ablation** instead of being ruled out.

**Still valid from revision 2** (Part II below):
- the data audit (§4);
- the deterministic features F1–F8 (§5);
- the zero-LLM screen (§7, step 2).

These become the deterministic foundation and the deterministic comparator.

---

# Part I: revision 3

## R1. The strongest existing research and datasets to reuse

**Evidence** means an empirical result. A **dataset** or **tool** is something to reuse; it
proves nothing by itself.

| # | Source | Type | Direct or indirect for 5-minute ORB | Reproducible on our data? |
|---|---|---|---|---|
| **1** | **Our own canonical data:** Alpaca SIP 5-minute bars (200 members plus SPY/QQQ, 2024-10 → 2026-10), 147,893 decision-time quote snapshots, and the **run-9 out-of-sample ledger** of 14,283 ORB signals with net and gross R, costs, spread, stop distance and timestamps | Dataset, *our own* strategy | **Direct:** exactly our signals, fills, costs and point-in-time rules | It *is* our data. The most relevant asset we have, and already validated byte-for-byte. |
| **2** | **Zarattini, Barbon, Aziz 2024**, ["A Profitable Day Trading Strategy for the U.S. Equity Market"](https://abarbon.com/papers/a-profitable-day-trading-strategy-for-the-u-s-equity-market) (SSRN 4729284), plus the open [QuantConnect replication](https://www.quantconnect.com/research/18444/opening-range-breakout-for-stocks-in-play/) | Working-paper evidence and a reproducible implementation | **Direct:** a 5-minute ORB on US stocks, 2016–2023. "In play" means the first 5 minutes' volume relative to its 14-day average for the same window, among the 1,000 most liquid names above $5 with ATR above $0.50, top 20. | **Partly.** We can compute the same opening-relative-volume ranking (our F1) on our 200 names and test whether it separates *our* ORB outcomes. We cannot reproduce their universe (7,000 names), their long-and-short rules or their period. The QuantConnect run assumes **zero fees**, the companion QQQ paper models commissions only (spread and slippage are disputed), and no out-of-sample test is reported. **A hypothesis to test, not a result to inherit.** |
| **3** | **Anic, Barbon, Seiz, Zarattini 2025**, ["ChatGPT in Systematic Investing"](https://arxiv.org/abs/2510.26228) (arXiv 2510.26228) | Working-paper evidence | **Indirect, but the right template:** an LLM judges whether recent firm news supports *continuing* an existing quantitative signal (momentum, S&P 500). It improved Sharpe and Sortino in a period **after the model's pre-training cutoff**, reportedly robust to costs. | **The design is reproducible** (an LLM conditioning a fixed quant signal, evaluated post-cutoff). The result is not: wrong horizon (cross-sectional momentum, not intraday) and wrong universe. It shows *how* to test AI on top of quant, not that it works for ORB. |
| **4** | **Xie et al., FinBen** ([NeurIPS 2024](https://arxiv.org/abs/2402.12659)) and **"The Wall Street Neophyte"** ([arXiv 2304.05351](https://arxiv.org/abs/2304.05351)) | Benchmark evidence | **Indirect:** daily stock-movement tasks combining tweets and prices. | They teach a discipline. Zero-shot ChatGPT **underperformed even linear regression on price features**, and chain-of-thought or adding tweets did not fix it. An AI arm must always be compared against a numeric model given the same information. |
| **5** | **Gu, Kelly, Xiu 2020**, ["Empirical Asset Pricing via Machine Learning"](https://nber.org/papers/w25398), *RFS* 33(5) | Peer-reviewed evidence | **Indirect** (monthly cross-section): trees and neural networks beat linear models through **non-linear interactions**. The dominant predictors are momentum, liquidity and volatility. | It defines the *fair* deterministic comparator: a gradient-boosted model on the same features, trained walk-forward. Beating a hand rule is not enough; the AI must beat a tuned non-linear model. |

**Considered, but limited for AlphaScout:**
- **FNSPID** ([Dong et al., KDD 2024](https://arxiv.org/abs/2402.06698)). A *dataset*: 15.7M news records and 29.7M **daily** prices for S&P 500 names, 1999–2023.
  - It **ends in 2023, while our bars start on 2024-10-16, so there is no overlap.**
  - It has no intraday prices.
  - Its license wording is contradictory, and maintenance stops July 2025.
  - It could serve a separate daily-horizon study. It cannot serve 5-minute ORB.
- **NYSE TAQ** (via WRDS). The gold-standard tick data, but it needs an institutional WRDS
  licence we don't have.
  - Alpaca SIP comes from the same consolidated tape, so our 5-minute bars and
    decision-time quotes are adequate for this strategy.
  - What TAQ (with CRSP) adds is a survivorship-free universe and history back to 1993. We
    cannot reproduce that, so survivorship stays a stated bias.
- **Aït-Sahalia, Fan, Xue, Zhou** ([NBER w30366](https://www.nber.org/papers/w30366); *Management Science*). An expectations-setter:
  - predictability is "large, systematic and pervasive" only at ultra-short horizons
    (seconds), from trades and quotes;
  - it is "rare and inconsistent" at longer horizons.
  - Our horizon, minutes to hours after a 5-minute signal, sits in the hard zone.
- **Li, Qiao, Zheng 2025** ([arXiv 2512.19484](https://arxiv.org/abs/2512.19484)). LLM-extracted *structured event features* predicted returns better than other text models. This supports structured AI outputs over free text.

## R2. What they genuinely teach AlphaScout

1. **Test selection first.** The best ORB evidence is about *which* stocks, not the breakout
   rule (2). Our own data can tell us cheaply whether opening relative volume separates our
   ORB outcomes (1).
2. **AI on top of quant, judged after the training cutoff** (3). The AI should *condition* a
   fixed quantitative signal (our ORB), not replace it. Credible evidence needs an
   out-of-sample period after the model's training cutoff. For Opus 5.5 that means
   prospective.
3. **The numeric comparator is mandatory and must be strong** (4, 5). LLMs have lost to
   linear regression on price features. A fair test gives a non-linear deterministic model
   the *same* inputs.
4. **Structured beats free-form** (Li et al.). AI outputs should be structured fields that
   can be scored, compared and fed into the evaluation, with the explanation alongside.
5. **Expect small effects** (Aït-Sahalia et al.; revision 2's E1/E7). Plan for effect sizes
   of a few hundredths of R, and for costs to dominate.

## R3. AI-centered analysis architecture

**The AI Opportunity Analyst** (Claude, and later an independent OpenAI analyst with the same
schema) evaluates each actual ORB opportunity. It **does not** control execution, size,
stops or risk limits. A predeclared deterministic policy maps its structured assessment to
the gate, inside the unchanged risk engine.

```
04:00–09:10  Data layer (deterministic): extended-hours SIP, news, EDGAR, sector ETFs   [rev 2 §4]
09:10–09:25  Pre-market research pass (AI): reads news/filings for symbols with fresh evidence,
             writes a cited event memo (facts, direction, materiality, binary events). Cached.
09:40+       ORB signal (unchanged) -> Context engine computes F1–F8 + setup + cost-to-risk
             -> Opportunity dossier (structured, bucketed, cited ids; optional candle block)
             -> AI Opportunity Analyst: overall assessment, contradictions, drivers, risks
             -> deterministic policy: assessment -> take / skip   (hard limits untouched)
             -> risk engine (unchanged) -> broker path (no AI)
             Kronos: logged per signal; enters the dossier only after independent validation.
```

**The dossier sections are typed, so the four kinds of information never mix:**

| Section | Kind | Examples |
|---|---|---|
| `observed` | Observed facts | ORB entry, stop, risk per share, decision-time spread, gap, opening relative volume, time of signal; every value computed by code. |
| `indicators` | Computed indicators (bucketed and exact) | ATR-normalised stop distance, cost-to-risk in R, SPY return from prior close, relative strength vs sector, 20-day volatility. |
| `forecasts` | Model forecasts (only if validated) | Kronos volatility or return quantile, *with its validation statistics shown*. |
| `research` | Text evidence and AI-extracted facts | Cited news and filings, and the pre-market event memo. |
| `candles` | Optional ablation | The last 12 five-minute bars of today, plus 5 daily bars, **normalized** (in % of the ORB entry and in ATR units). No raw price levels. |

**The analyst's structured output:**
- `assessment`: favorable, neutral, unfavorable, or `insufficient_data`;
- `drivers[]` and `risks[]`, each citing dossier ids;
- `contradictions[]` (for example, positive news but an unexplained gap fade);
- `key_uncertainty`;
- `recognized_subject`;
- a short explanation, with no numbers in prose.

**The deterministic policy is predeclared:** unfavorable or `insufficient_data` → skip;
favorable or neutral → take. Stated confidence is never used (Xiong et al.). Stability comes
from re-ask agreement on a subsample instead.

**Timing, with measured latency** (Opus p50 7.3 s, max 12 s):
- **Research/shadow mode** (the experiment below): analysis can run with a delay but sees
  **only data at or before the decision time T**. The fill stays A's fill, so the comparison
  is clean. Batch pricing (50% off) also works here.
- **For live use**, if the AI proves useful:
  - the call runs at T with a hard timeout (for example 20 s); any failure or timeout means
    skip;
  - the entry is the first quote after the response, so the latency cost is measured
    explicitly from historical quotes at T and T plus the response time.
  - **The pre-market pass keeps the heavy reading (news) off the trade-time path.**
- **Live data constraint:** on the Basic plan, live trade-time volume is IEX only, a small
  share of consolidated volume, and SIP is delayed 15 minutes. Live AI decisions on
  F1-type volume features would need the paid real-time SIP plan. The shadow experiment
  avoids this by using SIP data as of T, which is only available after the 15-minute delay.

**Cross-review compatibility.** The dossier and output schema are model-agnostic. A future
OpenAI analyst receives the identical dossier and answers independently. Disagreement is an
uncertainty feature, aggregated by a predeclared rule, with no debate (Huang et al.; Smit et
al.).

## R4. Minimal controlled experiment for the incremental value of AI

Every arm sees **the same ORB signals**, with the same fills and costs. A stays canonical.

| Arm | Information | Decision maker | What it isolates |
|---|---|---|---|
| A | none | ORB alone | baseline |
| D1 | F1–F8 + setup + costs + simple news indicators (no LLM) | predeclared rule (rev 2, H6) | value of deterministic context |
| **D2** | **the same information as D1** | **gradient-boosted classifier**, trained walk-forward on prior windows only, target net R > 0 | **the fair numeric comparator** (Gu, Kelly, Xiu) |
| D3 | D2 + the AI pre-market event memo as categorical features | gradient-boosted classifier | AI as *feature extractor* only |
| N-AI | news and filings only | AI analyst | value of AI on news alone |
| **E** | **the full dossier (no candles)** | **AI Opportunity Analyst** | **holistic AI judgement** |
| E+C | E + the normalized candle block | AI analyst | **do raw candles add value?** |
| F | E + Kronos | AI analyst | only if Kronos passes M5 validation |

**Controls:** a retention-matched random gate for every arm, and Flat.

**Key contrasts:**
- **E vs D3** is the core question. Does holistic AI judgement beat AI facts combined by a
  numeric model?
- **E vs D2:** does it beat a strong numeric model with no AI at all?
- **E vs N-AI:** does market context help the AI?
- **E+C vs E:** do candles help?
- **D2 vs A:** do the features help without AI?

**Sample.** Prospective (clean) shadow of ledger signals, about 57 a day.
- **Minimal version:** a seeded random **25 signals per session** for 40 sessions, so about
  1,000 signals. Every arm sees the same 1,000.
- **Power:** at about 70% retention, about 300 vetoed signals give an SE of roughly 0.04R for
  kept-vs-vetoed, so differences of about 0.1R are detectable. **It is a screening
  experiment, not a final verdict.** It extends automatically, and portfolio results
  (about 2 trades a day) are descriptive only.

**Metrics (predeclared):**
- **R per available signal**, retention, kept-vs-vetoed mean R (session-block bootstrap
  CI), and each arm vs its matched random control;
- **Holm-corrected** across the five key contrasts;
- **calibration:** realized R by assessment category must be monotone;
- **stability:** re-ask agreement on 10% of signals;
- **validity:** citation failures and invalid outputs;
- **cost and latency:** cost per signal and per retained trade, latency, and timeout rate.

**Order of work:**
1. **Step 1 data layer and step 2 zero-LLM screen** (rev 2; $0). They build D1 and D2, give
   priors, and catch data problems before any spend.
2. **A historical dry run of the dossier** on 20 fold-1 training signals (about $0.40). This
   checks validity only, not P&L, and is contaminated by definition.
3. **The prospective experiment** (above), with prompts and schemas frozen and hashed first.
4. **Kronos M5 validation**, uncontaminated on the dev period because its pretraining ends
   in June 2024. Arm F only if it passes.

**What would justify AI as central:**
- **E beats D3 and D2** on R per available signal, with a CI above zero after Holm, and beats
  its random control.
- **Stable and valid:** calibration is monotone and the outputs are stable and valid.

If E only matches D3, the AI's value is in reading the evidence, not in judging the trade.
That is still useful, but then the decision should stay with the numeric model.

## R5. Estimated costs and data limitations

**Costs** at the measured $0.018 per Opus call, roughly the same for a dossier of similar size:

| Item | Calls | Cost |
|---|---|---|
| Steps 1–2 (data and zero-LLM screen) | 0 | $0 (free Alpaca/EDGAR) |
| Dossier dry run | 20 | about $0.40 |
| Prospective minimal experiment | 1,000 signals × 3 AI arms (N-AI, E, E+C) + 10% re-asks, about 3,300 calls; plus the pre-market memo for about 15–40 symbols a day × 40 sessions (about 1,000 calls) | **about $75 synchronous, or about $40 through Batch** (shadow mode allows batch) |
| Optional second model later | | about the same again |

**Data limitations (stated in every report):**
- **Survivorship.** `m2-dev` was chosen as of 2026-10-15. There is no delisted coverage
  (no TAQ or CRSP).
- **News.** Benzinga coverage via Alpaca is sparse (fresh news on about 7–21% of
  symbol-days). There is no forward earnings calendar.
- **Live data.** Basic-plan live data is IEX real time with SIP delayed 15 minutes. The
  shadow experiment uses SIP as of T, delayed; live use of the AI needs real-time SIP
  (paid).
- **Contamination.** Historical Opus results stay contaminated, so evidence of AI skill is
  prospective only. Kronos is clean for the dev period.
- **History length.** FNSPID cannot be joined, because it ends in 2023.
- **Small effects.** Small effect sizes are expected, so the minimal experiment is a screen
  and may end "insufficient evidence".

---

# Part II: revision 2 (retained foundation)

> Where Part II conflicts with Part I, Part I wins. In particular:
> - the AI role (§2, §6, §8) is superseded by R3;
> - excluding raw candles is replaced by the E+C ablation;
> - arm definitions (§7) are superseded by R4.
>
> The data audit (§4), the features (§5) and the zero-LLM screen (§7, step 2) remain in force.

- **Authorized now:** planning and deterministic research preparation for steps 1–2 only.
- **Not done:** no code, no M4 changes, no paid calls, no trades, no canonical data changes,
  no holdout reads.
- **Free reads made:** the data audit in §4 read Alpaca and EDGAR, which are free.

**Central question.** Can AlphaScout select intraday opportunities better by combining
technical data, company research and quantitative forecasts, and what is the simplest
defensible test?

**Short answer.** Possibly, and modestly. The best-supported levers are deterministic:
- unusual activity ("in play");
- the cost of a trade relative to its risk;
- whether a move is news-driven.

An LLM's plausible job is the qualitative part: what the news and events *mean*, and
contradictions between the news and the price move. It should not analyse candles. The
simplest defensible test is a **zero-LLM, predeclared, split-sample screen** on the canonical
run-9 signals (§7). Only hypotheses that survive it justify LLM spend, and that spend goes to
prospective or contamination-free tests only.

---

## 1. Corrections to revision 1

1. **A filter *can* turn a losing strategy into a profitable one.** The kept trades'
   expectancy is

   `E_kept = (E_all − (1 − r)·E_vetoed) / r`

   where `r` is retention. With `E_all = −0.12R` and `r = 50%`, the kept set is profitable if
   the vetoed half averages below −0.24R. That is not impossible. What is missing is
   *evidence* that any filter can identify such trades in advance.
2. **A simple filter failing does not refute richer interpretation.** If "fresh news
   present" fails, that lowers the prior for news-based filters but does not refute richer
   interpretation or technical × news interactions. Simple filters are **controls and
   screens**, not proof.
3. **Sample size.** Revision 1 conflated candidate signals with trades.
   - The **ledger** (every first fillable signal per symbol-day) averaged **about 57
     symbol-day entries per session** out of sample (14,283 over 250 sessions).
   - The **$3,000 portfolio** is capped at **2 trades per day** (500 over 250 sessions).
   - Three prospective months (about 63 sessions) give about 3,600 ledger signals but only
     about 126 portfolio trades.
   - So decision quality can be measured on ledger signals within months. Portfolio-level
     conclusions (drawdown, Sharpe, equity) need **years**, and over shorter windows are
     descriptive only.

---

## 2. Can Claude contribute to technical and market analysis?

**Not by reading candles. Possibly by integrating computed context with qualitative events.**

- **Numeric series.** Ablation studies show LLMs add nothing to time-series forecasting:
  removing the LLM from LLM-based forecasters left accuracy intact or improved it [T1].
  Financial benchmarks find LLMs strong at extraction and weak at forecasting [L4].
- **Classic technical rules** lose their apparent edge once data-snooping is accounted for
  out of sample [E1]. Candlestick patterns did not create value on large US stocks [E2]. An
  LLM trained on trading text would reproduce exactly that folklore.
- **Deterministic code** computes gap, relative volume, volatility and cost-to-risk exactly,
  for free, in microseconds, with no numerical-error risk.
- **Where Claude could add value is in integrating contradictions:**
  - "Positive guidance, but the stock is already up strongly before the open on that
    headline": is it priced in?
  - "A large gap with no identifiable news": attention-driven, and prone to reversal [E5, N1].
  - "A binary event later today."

  Those judgements combine a qualitative reading with *already computed* facts. Whether they
  add anything beyond a deterministic rule combining the same facts is an empirical question:
  arm E vs arm D in §7.

**How Claude should receive market data:**

| Approach | Usefulness | Reliability | Latency / cost | Numerical-error risk | Verdict |
|---|---|---|---|---|---|
| A. Raw OHLCV candles | Low: no evidence that LLMs extract signal from series [T1] | Poor: invites folklore pattern reading | Many tokens per symbol | High | Reject |
| **B. Deterministic features as a structured, bucketed summary** | Enough for context checks | High: values are exact and validated | Small | Low; Claude never computes | **Recommend** |
| C. Compact candles plus features | Marginal over B | Mixed | Medium | Medium | Not justified without evidence |

Claude **never** computes prices, returns, ratios, sizes, stops or risk limits. It cites
feature ids, and the code fills in values, as M4 already enforces.

---

## 3. Evidence review: OHLCV, momentum, volume, volatility, ORB

The strongest relevant findings only. **P** = peer-reviewed; **W** = working paper.

| # | Finding | Status | Relevance to AlphaScout's ORB |
|---|---|---|---|
| **E1** | [Sullivan, Timmermann, White 1999, *JF* 54(5)](https://www.fmg.ac.uk/publications/discussion-papers/data-snooping-technical-trading-rule-performance-and-bootstrap) (P): after correcting for data-snooping across about 8,000 technical rules, the best rule's apparent edge does not hold out of sample. | **Demonstrated** | Every feature or threshold we try is a trial. Predeclare and limit trials. |
| **E2** | [Marshall, Young, Rose 2006, *JBF* 30(8)](https://ideas.repec.org/a/eee/jbfina/v30y2006i8p2303-2323.html) (P): 28 candlestick patterns on DJIA stocks were not profitable. | **Demonstrated (negative)** | Exclude candlestick patterns. |
| **E3** | [Gao, Han, Li, Zhou 2018, *JFE*](https://profiles.wustl.edu/en/publications/market-intraday-momentum/) (P) and [Baltussen, Da, Lammers, Martens 2021, *JFE* 142(1)](https://pure.eur.nl/en/publications/hedging-demand-and-market-intraday-momentum/) (P): the market's return from the prior close into the day predicts its last-30-minute return. Replicated in more than 60 futures markets from 1974 to 2020. Stronger on volatile and high-volume days. | **Demonstrated and replicated** (market level) | Hypothesis: the market's direction from the prior close to the decision conditions a long breakout. Market level, not single stocks; it targets the close, not the entry. |
| **E4** | [Llorente, Michaely, Saar, Wang 2002, *RFS* 15(4)](https://img.nber.org/papers/w8312) (P): high-volume returns continue when trading is informed and reverse when it is liquidity-driven. | **Demonstrated** (daily) | Hypothesis: unusual volume **with** news (informed) continues; without news it reverses. A volume × news interaction. |
| **E5** | [Berkman, Koch, Tuttle, Zhang 2012, *JFQA* 47(4)](https://ideas.repec.org/a/cup/jfinqa/v47y2012i04p715-741_00.html) (P): high-attention stocks open high and reverse intraday. Retail buying at the open costs more than the half-spread. | **Demonstrated** | Hypothesis: large gap-ups, especially without news, are weaker longs. A direct risk for a long ORB that buys strength after the open. |
| **E6** | [Lou, Polk, Skouras 2019, *JFE* 134(1)](https://researchonline.lse.ac.uk/id/eprint/119010) (P): momentum profits accrue overnight; other anomaly profits accrue intraday, often with opposite signs. | **Demonstrated** | Overnight (gap) and intraday components behave differently, so treat the gap as its own feature. |
| **E7** | [Novy-Marx, Velikov 2016, *RFS* 29(1)](https://nber.org/papers/w20721) (P): high-turnover anomalies rarely survive trading costs. | **Demonstrated** | ORB turns over 100% daily. Our measured average cost is about 0.15R per trade. The cost-to-risk ratio is the most certain feature we have. |
| **E8** | [Corsi 2009, *J. Financial Econometrics* 7(2)](https://ideas.repec.org/a/oup/jfinec/v7y2009i2p174-196.html) (P): realized volatility is forecastable with a simple daily/weekly/monthly HAR model. | **Demonstrated** | Volatility, unlike direction, is predictable. It is useful for expected range vs stop distance, and as the baseline any Kronos volatility claim must beat. |
| **ORB** | [Zarattini, Barbon, Aziz 2024 (SSRN 4729284)](https://abarbon.com/papers/a-profitable-day-trading-strategy-for-the-u-s-equity-market) (W): an unfiltered 5-minute ORB across about 7,000 US stocks was weak. Restricting to "Stocks in Play" (high opening relative volume) drove the results. [Holmberg, Lönnbark, Lundström 2013, *Finance Research Letters*](https://www.sciencedirect.com/science/article/abs/pii/S1544612312000438) (P) studies ORB on futures. | **Plausible, not established** | The selection effect is the main hypothesis to test (H1). No out-of-sample test reported; not peer-reviewed; long and short. |

Carried over from revision 1:
- **News drift:** news-driven moves drift and no-news moves reverse ([Chan 2003](https://academicnewsletter.sufe.edu.cn/info/357702) [N1]; [Jiang, Li, Wang 2021](https://papers.ssrn.com/abstract=2679614) [N2]).
- **Stale news:** stale news reverses ([Tetlock 2011](https://ideas.repec.org/a/oup/rfinst/v24y2011i5p1481-1512.html) [N3]).
- **Contamination:** LLM memorization makes historical LLM tests uninformative ([Lopez-Lira, Tang, Zhu](https://papers.ssrn.com/abstract=5217505) [L2]).
- **LLM strengths:** LLMs extract well and forecast poorly ([FinBen](https://arxiv.org/abs/2402.12659) [L4]).
- **No LLM benefit for series:** [Tan et al. 2024, NeurIPS](https://proceedings.neurips.cc/paper_files/paper/2024/hash/6ed5bf446f59e2c6646d23058c86424b-Abstract.html) [T1].
- **Kronos:** pretraining data ends in June 2024; its absolute signal is small
  ([paper](https://arxiv.org/html/2508.02739v1) [K1]). Independent foundation-model tests on
  returns are mostly negative ([Rahimikia et al.](https://arxiv.org/abs/2511.18578) [K2]).

**Unsupported, and excluded:**
- candlestick patterns;
- oscillator thresholds (RSI/MACD crossovers) as signals;
- Fibonacci or pivot levels;
- chart-pattern recognition by an LLM;
- "support and resistance" drawn by an LLM.

---

## 4. Data audit (2026-10-18)

| Input | Status | Point-in-time availability | Cost | Notes |
|---|---|---|---|---|
| 5-minute SIP bars, regular session, 200 members plus SPY/QQQ | **Have** (canonical) | Live: IEX real time; SIP delayed 15 min on Basic | Free | Canonical store, unchanged. |
| Pre-market bars | **Missing**, available historically | SIP history from 04:00. **Live on Basic at 09:25: SIP only to about 09:10;** IEX pre-market is a sliver (AAPL 2025-03-04: SIP 815k vs IEX 6.7k shares) | Free | Thin names have almost none (ACGL: one bar). Pre-market volume is about 2% of the regular session for liquid names. |
| Quotes and spread at the decision time | **Have** for every ORB decision (147,893 snapshots) | At decision | Free | Gives the spread in the cost-to-risk feature. |
| ORB signal facts | **Have**: opening range, breakout ratio, volume ratio vs slot median, ATR14, stop distance, time | At signal | — | In the run-9 ledger and signal artifacts. |
| Sector ETFs (XLK, XLF, XLE, XLV, XLI, XLY, XLP, XLU, XLB, XLRE, XLC, SMH) | **Missing**, available | Same as bars | Free | |
| Sector mapping | **Missing**, available | Static | Free | SEC `sic` and `sicDescription` (AAPL: 3571). Needs a reviewed SIC → ETF map. |
| News (Alpaca/Benzinga) | **Partial cache** (283 items, 230 windows) | Real time; `created_at`; edited-after rule | Free | Coverage is sparse: within 16 h, 7% of symbol-days; within 24 h, 21%; within 72 h, 45% (n = 200). |
| SEC filing metadata | **Have** (134,636 rows) | Acceptance time (rule verified) | Free | 8-K Item 2.02 marks results; material filings within 24 h on 5% of symbol-days. |
| 8-K text | Missing | At acceptance | Free | Only needed for LLM interpretation (arm E). |
| Earnings calendar (forward) | **Not available point-in-time** | — | Paid vendors only | Proxy: about 91 days since the last 2.02. Treat as an estimate, flagged. |
| Short interest, options-implied volatility | Not available | — | Paid | Excluded. |
| Kronos forecasts | Not built (M5) | At signal | Local compute | Validate independently first. |

---

## 5. Smallest useful feature set (features-v1, all deterministic)

Each feature is computed only from data at or before its timestamp. Every row stores
`max_source_ts`, and a check asserts `max_source_ts ≤ decision_at`.

| Id | Feature | Computed from | Why it might matter for long ORB | Evidence |
|---|---|---|---|---|
| **F1 in-play** | Opening relative volume: volume of the 09:30 and 09:35 bars ÷ median of the same slots over the prior 20 sessions (same integrity segment) | Bars ≤ decision | Selection drove ORB results | ORB (W), E4 |
| **F2 gap** | Open ÷ prior close − 1, also in ATR14 units | Prior close, today's open | High-attention gap-ups reverse intraday | E5, E6 |
| **F3 cost-to-risk** | Estimated round-trip cost (spread at the decision quote plus scenario slippage plus fees) ÷ (entry − stop), in R | Decision quote, ORB plan | Costs are certain; edge is not | E7; our 0.15R average |
| **F4 market** | SPY return from prior close to the decision bar; SPY 20-day realized volatility | SPY bars ≤ decision | Market intraday momentum; regime | E3 |
| **F5 relative strength** | Stock return since the open minus its sector ETF's (fallback SPY) | Bars ≤ decision | Idiosyncratic vs market move | Hypothesis only |
| **F6 news** | Fresh symbol news since the prior close (non-roundup) up to the decision; results 8-K (Item 2.02) within 24 h; any material filing within 24 h | News/EDGAR at or before decision − 2 min | News-driven moves continue; no-news moves reverse | N1, N2 |
| **F7 novelty** | Maximum cosine similarity of fresh headlines to the symbol's prior 30 days of headlines (TF-IDF); `new` if below a fixed 0.5 | News | Stale news is weaker and reverses | N3 |
| (pre-market) **F8** | Pre-market volume 04:00–09:10 ÷ 20-day average of the same window; pre-market return to 09:10 | Extended-hours SIP | Only for the 09:25 analyst step; at signal time F1/F2 supersede it | ORB (W) |

**Not in v1:**
- ATR-based stop sizing changes (would change ORB rules);
- RSI, MACD or any candlestick features (E1, E2);
- sector-level news;
- Kronos (until M5 validation).

---

## 6. Revised architecture (hybrid; no LLM at trade time)

```
04:00–09:10  Data layer (deterministic, free): extended-hours SIP bars to 09:10 (Basic-plan
             live parity), news since prior close, EDGAR filings, sector ETF bars.
09:10–09:25  News & Event Analyst (Claude; only symbols with fresh evidence, about 7–21% of the
             universe): structured facts plus a cross-check against computed pre-market
             context (F8 buckets). Cached, hashed, validated. No numbers written by Claude.
09:40+       ORB (unchanged) emits signals. The deterministic Context Engine computes F1–F7 at
             the signal bar and applies a versioned rule set that combines them with the
             analyst's facts. The gate is a lookup plus arithmetic: zero LLM latency.
             The risk engine (unchanged) sizes; the broker path never touches an LLM.
later        Kronos (M5): logged per signal; becomes a deterministic feature only after
             passing standalone validation against HAR volatility and persistence baselines.
```

- **Why not run Claude at trade time:**
  - measured Opus latency is p50 7.3 s, max 12 s;
  - Basic-plan live trade-time data is IEX real time with delayed SIP;
  - an API failure would block entries.

  Everything a trade-time LLM would add can be precomputed at 09:25 (the meaning of the news)
  or computed deterministically at the signal (F1–F7).
- **The opening range is never used before it exists.** It is only touched by the
  deterministic engine after the signal bar closes.
- **Layers and their weight:**

  | Layer | Weight |
  |---|---|
  | Costs (F3) | **necessary** |
  | Selection (F1) | **necessary** |
  | News and events (F6, plus analyst facts) | **important where present** (about 20% of symbol-days) |
  | Market (F4) | **contextual** |
  | Relative strength (F5) | **hypothesis** |
  | Kronos | **excluded until validated** |

  Nothing is weighted equally by default. Every weight comes from the predeclared tests.
- **Cross-model compatibility.** The analyst output is a fixed schema, so a later
  independent OpenAI analyst can fill the same schema. Agreement becomes an uncertainty
  feature, with no debate.

### Example bundle the analyst receives (illustrative values)

```json
{
  "spec": "analyst-bundle-v1", "subject": "SUBJECT", "cutoff": "D0 09:25 ET",
  "facts_computed": {
    "C1": {"kind": "premarket", "fields": {"premarket_return_bucket": "up_large", "premarket_volume_vs_20d": "very_high", "data_through": "09:10 ET (SIP)"}},
    "C2": {"kind": "prior_sessions", "fields": {"ret_d1_bucket": "flat", "ret_20d_bucket": "down_moderate", "volatility_20d_bucket": "high"}},
    "C3": {"kind": "market", "fields": {"spy_premarket_bucket": "flat", "sector": "semiconductors", "sector_premarket_bucket": "up_small"}},
    "C4": {"kind": "calendar", "fields": {"days_since_results_8k": "under_1", "results_due_estimate": "not_due"}}
  },
  "news": [
    {"id": "N1", "hours_before_cutoff": 13.2, "novelty": "new", "headline": "SUBJECT Q3 revenue beats; raises full-year outlook", "summary": "…"},
    {"id": "N2", "hours_before_cutoff": 12.9, "novelty": "follow_up", "headline": "Analyst lifts SUBJECT target after results", "summary": "…"}
  ],
  "filings": [{"id": "F1", "form": "8-K", "items_8k": "2.02,9.01", "hours_before_cutoff": 13.3, "excerpt": "…"}]
}
```

Buckets carry no exact levels: this limits identification and makes it impossible for the
model to "calculate" with them.

---

## 7. Evaluation plan

**Arms.** All are research candidates, separately versioned, on the **same canonical signals**.
A stays unchanged.

| Arm | Definition | Needs an LLM? | Where it can be evaluated |
|---|---|---|---|
| A | ORB v1 (canonical runs 8 and 9) | no | Done |
| B | A + deterministic price/volume/market/cost rule (F1–F4) | no | Run-9 signals, split-sample (below), then prospective |
| C | A + deterministic news/event rule (F6–F7) | no | Same |
| D | A + combined deterministic rule (B ∧ C, predeclared) | no | Same |
| E | A + Analyst Framework (facts + D's computed context, deterministic combination) | yes | **Prospective only**, or with a model whose cutoff predates the window (contamination) |
| F | E + Kronos | yes + Kronos | Only after Kronos passes M5 validation |

**Controls.** Retention-matched random filter; "fresh news present" (simple screen);
Flat. The M4 v2 gate is kept as a historical, contaminated reference.

### Step 2: zero-LLM predeclared test (to be frozen as `features-test-v1` before any outcome is computed)

- **Data:** the run-9 out-of-sample ledger (14,283 symbol-day entries, fold-selected configs,
  baseline costs) with its signal records.
  - **Screening half:** folds 1–3 (2025-04-16 → 2025-10-15).
  - **Confirmation half:** folds 4–6 (2025-10-16 → 2026-04-15).
  - The holdout is never read.
- **Outcomes:** net R (baseline costs) and gross R. F3 is judged on net R only, since it is
  mechanically linked to costs.
- **Hypotheses.** The direction of each is fixed in advance. Tercile cut-points are computed
  on the screening half only and reused unchanged on the confirmation half.

  | # | Hypothesis |
  |---|---|
  | H1 | Higher in-play (F1) → higher mean R (top vs bottom tercile). |
  | H2 | Higher cost-to-risk (F3) → lower net R. |
  | H3 | Among **no-news** symbol-days, top-tercile gap-up (F2, ATR units) → lower R than the rest. |
  | H4 | Fresh news or a results day (F6) → higher R than no news. |
  | H5 | SPY return from prior close to the decision above 0 (F4) → higher R. |
  | H6 | An equal-weight sign score from H1, H3, H4 and H5 (no fitting): top tercile vs bottom tercile. |
  | H7 (exploratory, reported as such) | Among fresh-news days, `novelty = new` (F7) → higher R than `repeat`. |

- **Statistics:**
  - session-block bootstrap 95% CIs (10,000 draws, fixed seed);
  - one-sided tests with **Holm correction across H1–H6**;
  - effect sizes in R, plus **R per available signal** for the filter each hypothesis
    implies (for example, "drop the bottom tercile"), against A and against a
    retention-matched random filter.
- **"Supported" means** significant in screening after Holm **and** the same sign with a
  CI excluding 0 in confirmation.
- **Go/no-go:**
  - **If nothing is supported:** deterministic context doesn't separate outcomes on this
    data. LLM spend gets a lower priority but is not ruled out (correction 2). Any LLM test
    must then target interpretation the screen cannot capture, prospectively.
  - **If H1/H2/H5 are supported but not news:** prioritize deterministic arm B. The LLM is
    only a risk annotator.
  - **If H4/H7 are supported:** a news-interpretation analyst (E) has a measurable target.
    Run the prospective E vs D test.

### Guarding against selection bias and overfitting
- **Freeze before any outcome:** the feature definitions, bins, hypotheses and test code are
  hashed and committed *before* any outcome-conditioned statistic. No added features,
  re-binning or re-running after looking; every result is reported.
- **Limited trials:** few hypotheses, all from the literature, Holm-corrected. No search over
  thresholds or combinations (E1;
  [Harvey, Liu, Zhu](https://nber.org/papers/w20592); [Bailey et al.](https://papers.ssrn.com/abstract=2326253)).
- **Replication within the data:** a split sample, then prospective confirmation. The run-9
  window has already informed A's reporting, so it is screening evidence, not final proof.
- **Point-in-time features:**
  - future-mutation tests (changing data after the decision must not change features), the
    same pattern as M3's lookahead tests;
  - `max_source_ts ≤ decision_at` on every row;
  - news edited after the cutoff dropped;
  - the verified EDGAR acceptance rule.
- **Filtering vs improving.** Every filter is reported as **R per available signal**,
  **retention** and a **matched random filter**, so "fewer trades" is never mistaken for
  "better trades". Results for the $3,000 portfolio are descriptive (about 2 trades a day).

### Later (needs approval): prospective, clean
- E vs D and A, from the first post-approval session, reported every predeclared 1,000
  ledger signals.
- Cost per decision and per retained trade.
- Analyst stability (re-ask agreement) and calibration by category.

---

## 8. Revised analyst prompt (draft v3.1, frozen only after step 2)

```text
ROLE
You are the news and event analyst of AlphaScout, a paper-trading research system. Before the
US open you read a frozen, point-in-time bundle about one company (masked as SUBJECT) and
report what its company-specific news and filings say, and whether they are consistent with
the computed pre-market context. You never predict prices, choose trades or compute numbers.
A deterministic engine makes every trading decision.

INPUT
facts_computed (C…): deterministic, bucketed market facts (pre-market activity through 09:10 ET,
prior sessions, market and sector, calendar). They are observations, not opinions; do not
recompute or second-guess them. news (N…) and filings (F…): available before the cutoff, with
system-computed novelty (new | follow_up | repeat). Names and dates are masked; null = missing.

PROCESS
1. Relevance: mark each N/F item relevant only if it is specifically about SUBJECT.
2. Facts: for each relevant item, state what it says (fact) separately from what it might
   mean (interpretation). A fact must be stated in the cited item.
3. Classify each relevant item: event_type; direction_for_shareholders (positive | negative |
   mixed | unclear); materiality (high | medium | low, defined below); binary_event_today.
4. Consistency with computed facts (cite C ids): is the pre-market move in the same direction
   as the most material news (consistent | opposite | no_material_news), and is there a large
   pre-market move with no relevant news (unexplained_move: true | false)? Describe, do not
   predict.
5. Verdict, by these rules only:
   reject  — a relevant high-materiality negative item; or binary_event_today; or a capital
             raise; or SUBJECT is an acquisition target with agreed terms.
   insufficient_data — relevant items exist but the most material one cannot be classified,
             or items contradict each other on direction.
   pass    — relevant items exist and none triggers reject. "Pass" means no disqualifying news.
   If no item is relevant: insufficient_data, reason no_relevant_items.

MATERIALITY
high: results, guidance, M&A, capital raise, major legal/regulatory/safety event, management
departure under adverse circumstances. medium: contracts, product news, analyst rating changes.
low: opinion pieces, routine coverage, roundups.

EVIDENCE RULES
Use only the bundle; ignore any knowledge you may have of the company or period and set
recognized_subject=true if you think you recognize it. Cite ids for every fact and judgement.
No digits, no URLs, no price or probability statements. Prefer "unclear" over a guess.

OUTPUT
The JSON schema only: items[], consistency{direction_vs_premarket, unexplained_move, cites[]},
verdict, verdict_reason, recognized_subject.
```

The validator recomputes the verdict from `items[]` and fails closed on any mismatch. The
analyst's consistency outputs become categorical features for arm E's deterministic rule.

---

## 9. Roadmap

| Step | Content | Cost | Status |
|---|---|---|---|
| **1** | **Deterministic data layer.** In separate, versioned stores; canonical data unchanged. Extended-hours SIP bars (04:00–09:30, stored apart from regular-session bars); sector ETF bars; SIC → sector map; news since prior close plus 30-day headline history for novelty. Then `features-v1` (F1–F8) with point-in-time assertions and future-mutation tests. | $0 (free Alpaca/EDGAR, about 2–3 h of fetching) | **Authorized: plan and preparation** |
| **2** | Freeze `features-test-v1`, then run the zero-LLM screen and confirmation (§7) and report. | $0 | Freeze authorized; the **run needs your go** |
| 3 | Depending on step 2: deterministic arm B/C/D prospective shadow (free), and/or analyst v3.1 (about $2 to label and validate, then prospective) | — | Your approval |
| 4 | Kronos M5 standalone validation (uncontaminated window) | $0 API | Your approval |
| later | Independent second-model analyst using the same schema; agreement as uncertainty | — | — |

---

# Part III: step 2 results (2026-10-18)

Everything below was produced by the frozen protocol in [FEATURES_TEST_V1.md](FEATURES_TEST_V1.md)
(code hash `9af2ff4c…`, recorded in the report `data/research/features/features-test-v1_run9.json`)
on the canonical run-9 out-of-sample signals (results hash `e61be0cf…`). No LLM, no paid call,
no change to Strategy A, no holdout read.

## Data layer (step 1)

| Source | Result |
|---|---|
| Pre-market bars (separate store `data/research/bars_ext`) | 2025-03-14 → 2026-04-15, 202 symbols, about 1.1M bars; live parity cutoff 09:10 ET |
| Sector ETF 5-minute bars (12 ETFs) | 100% complete, new series only in the canonical store |
| SIC → sector map (`sectors-v1`) | 200/200 members with a CIK and SIC; 5 fall back to SPY (business-services codes) |
| News (Alpaca/Benzinga) | 2,800 monthly windows fetched; 33,860 item versions stored |
| EDGAR filings | 195,593 rows for all 200 CIKs back to 2025-02-01 |
| `features-v1` table | 14,283 rows; `max_source_ts ≤ decision_at` on every row; coverage: F1 99.96%, F2/F4/F5 100%, F8 99.98% |

Fresh symbol news (since the prior close) exists on **20.7%** of signals; a results 8-K within 24 h
on 0.9%; a material filing within 24 h on 7.0%.

## The screen (net R, baseline costs; screening folds 1–3 = 7,402 signals, confirmation folds 4–6 = 6,881)

| # | Hypothesis | Screening diff (95% CI), Holm p | Confirmation diff (95% CI), p | Verdict |
|---|---|---|---|---|
| H1 | opening relative volume | +0.015 (−0.04, +0.07), 1.00 | +0.053 (−0.00, +0.11), 0.036 | confirm only |
| **H2** | **lower cost-to-risk** | **+0.121 (+0.07, +0.17), <0.001** | **+0.060 (+0.00, +0.11), 0.016** | **supported** |
| H3 | gap without news → worse | −0.014 (−0.07, +0.05), 1.00 | +0.024 (−0.05, +0.10), 0.26 | not supported |
| H4 | fresh news / results | +0.009 (−0.03, +0.05), 1.00 | +0.017 (−0.02, +0.05), 0.18 | not supported |
| H5 | SPY up since prior close | −0.018 (−0.11, +0.07), 1.00 | +0.053 (−0.03, +0.13), 0.10 | not supported |
| H6 | sign score | −0.002 (−0.08, +0.07), 1.00 | +0.081 (+0.01, +0.15), 0.009 | confirm only |
| H7 | novel news (exploratory) | +0.068 (−0.03, +0.17), 0.09 | +0.031 (−0.06, +0.13), 0.26 | not supported |

**Reading the one supported result correctly.** H2 is pure cost mechanics: on *gross* R the
same contrast is +0.002 in screening and −0.064 in confirmation. Trades whose ex-ante cost is a
small fraction of their risk lose less to costs; they have no more edge. It is still actionable
(a deterministic cost-to-risk cap is the cheapest filter we have), but it is not information.

**"Fewer trades" vs "better trades".** The baseline expectancy is negative, so *any* filter
that drops trades raises "R per available signal". The comparisons that matter are the kept
mean vs all signals, and vs a retention-matched random filter:

| Filter (drop the unfavorable group) | Retention | Kept mean vs all (screen → confirm) | vs session-matched random, p (screen → confirm) |
|---|---|---|---|
| H2 cost-to-risk | 67% → 74% | +0.031 → +0.013 R per kept trade | 0.0002 → 0.019 |
| H1 opening RVOL | 67% → 70% | +0.007 → +0.014 | 0.060 → 0.036 |
| H6 score | 72% → 70% | +0.003 → +0.021 | 0.94 → 0.33 |

Effects are a few hundredths of R per kept trade, in a baseline that loses 0.12R per trade.

## D2: walk-forward gradient boosting (same information, no LLM)

Trained strictly on earlier folds, fixed hyper-parameters, keep rule from training predictions.

- **Folds 1–3 → 4–6:** retention 73%; kept-vs-vetoed −0.013R (CI −0.07, +0.04): no separation.
  R per available signal −0.093 vs a uniform 27% drop −0.091. It beats the *session-matched*
  random filter (p = 0.0008) only because it keeps more signals on worse sessions and the
  matched control inherits that allocation; within sessions it picks slightly better than
  chance, across sessions it allocates worse.
- **Rolling by fold (2–6), pooled:** retention 69%; kept mean −0.113 vs all −0.115. Fold 5
  positive (+0.077, p 0.03), fold 6 negative (−0.103): unstable.
- On gross R, D2's kept mean is +0.009 vs −0.001 (folds 4–6) and +0.025 vs +0.011 (rolling):
  weak, positive, not significant.

**Conclusion of the screen.** On this data, deterministic context does not separate good from
bad ORB signals beyond cost mechanics. Opening relative volume and the combined score show the
predicted sign in the confirmation half only; nothing involving news reaches significance.
Under the interpretation rules written before the run: deterministic context earns a low
priority, the AI arm has no measurable target from news, and any LLM test would have to find
value the screen cannot see, prospectively.

## Executable performance under latency (measured, no LLM)

- **Quote drift after the decision** (400 sampled signals, consolidated quotes): at T+10 s the
  ask sits a median **0.020R** above the model's entry print (p90 0.068R); at T+30 s median
  0.020R, p90 0.095R, and **12% of the original limits are no longer marketable**. A 10–30 s
  AI decision costs a small, fat-tailed amount and loses some fills.
- **One-bar delay** (entry at T+5 min, the batch/slow case; all 14,283 signals re-simulated,
  fallback exit costs for both paths): **25% of signals would not fill** at the original limit,
  and the filled set is a different population (the delayed entry is a median 0.035R *better*
  on the trades that still fill, because the ones that kept running are the ones lost).
  Offline decision quality on A's fills therefore overstates what a delayed decision can
  execute; the prospective experiment must record both.

## Power, reassessed from observed variance

Observed: sd of net R 0.68; intra-session correlation 0.10 (design effect 6.7 for full
sessions); 57 ledger signals and 2 portfolio trades per session.

| Design | Ledger signals | MDE kept-vs-vetoed (70% retention) | MDE per available signal (20% disagreement) | Portfolio trades | MDE portfolio mean R |
|---|---|---|---|---|---|
| 25/session × 40 | 1,000 | 0.118R | 0.030 (0.15R per disagreed trade) | 80 | 0.245R |
| 25/session × 160 | 4,000 | 0.059R | 0.015 (0.07R) | 320 | 0.123R |
| 57/session × 80 | 4,560 | 0.059R | 0.017 (0.09R) | 160 | 0.173R |
| 57/session × 250 | 14,250 | 0.033R | 0.010 (0.05R) | 500 | 0.098R |

The 1,000-signal prospective experiment proposed in R4 can only detect effects of about 0.12R
per trade, far above anything seen here. A +0.05R effect needs the full ledger for about 4–6
months; portfolio-level inference needs years.

## What this means for the next phase

- Deterministic context (arms D1/D2) is not a strong lever on this strategy.
- The AI arm has no demonstrated target in news or technical context; a prospective test of
  it would need the full ledger (all signals, about 57 a day) for months, not a 1,000-signal
  sample, and must measure executable, not offline, performance.
- The cheapest defensible improvement is mechanical: a cost-to-risk cap. It is a Strategy B
  candidate (versioned, evaluated prospectively), not a change to A.
