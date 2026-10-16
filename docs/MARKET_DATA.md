# Market data (Milestone 2)

This file records how market data enters AlphaScout: the M2 Development Universe, the history
backfill, the series integrity boundaries, freshness, the quote policy, and what was verified
against the real Alpaca API.

## 1. M2 Development Universe

**Scope: US-listed liquid equities.** This is not strictly US common stock. ADRs and other
foreign issuers listed on US exchanges can be members. ETFs, ETNs, funds, warrants, rights,
units, preferred shares, debt and limited partnerships are excluded.

> **This is a DEVELOPMENT universe and is survivorship-biased.** It is derived from today's
> Alpaca asset list and today's exchange listing directory. Securities that were delisted,
> acquired or renamed during the two-year history window are absent. Results computed on it
> must not be presented as unbiased historical evidence. The API and the Settings page show
> this warning next to the universe.

Build and freeze it (once; the name `m2-dev` cannot be reused):

```powershell
cd backend
python -m uv run python -m app.universe.build --dry-run   # print only
python -m uv run python -m app.universe.build             # build and freeze
```

### Pipeline: cheap discovery first

1. **Asset master** (Alpaca trading API `/v2/assets`, paper host only): `status == active`,
   `tradable == true`, exchange in AMEX/ARCA/BATS/NASDAQ/NYSE (no OTC), and no `ptp_*`
   attribute (publicly traded partnerships).
2. **Listing directory** (Nasdaq Trader `nasdaqlisted.txt` and `otherlisted.txt`, covering
   Nasdaq, NYSE, NYSE American, NYSE Arca, Cboe and IEX): the symbol must be listed,
   `Test Issue == N` and `ETF == N`.
3. **Out-of-scope instruments by listing name:** warrants, rights, units, preferred shares,
   notes and debentures, ETNs, funds and beneficial-interest shares, and limited partnerships
   are excluded. ADRs are kept by default (`exclude_adr=False`, rules `dev-v2`).
   **`m2-dev` was frozen with rules `m2-dev-v1`**, where `exclude_adr=True`: it filtered the
   329 ADRs whose listing name says so (for example BABA, NIO, PDD). ADRs with unlabelled names
   (NVO, BP, UMC, TEVA, STM) remain members. `m2-dev` is kept frozen as is and is described as
   US-listed liquid equities.
4. **Daily SIP bars** for the survivors over the last 20 sessions ending at the as-of session
   (about 25 requests for about 5,000 symbols). Every one of the 20 sessions must have a bar.
5. **Price** between $5 and $100 inclusive, on the as-of close. **ADV** of at least 1,000,000
   shares (mean daily volume over the 20 sessions).
6. **Rank** by mean daily dollar volume (close × volume), highest first, ties broken by
   symbol. Take the **top 200**.

Only then is 5-minute history downloaded, and only for those 200 symbols.

### Why ETFs are excluded through the listing directory

Alpaca's asset object has no security-type field. This was checked against the API docs, and
a live test (`test_asset_master_has_no_security_type_field`) fails if Alpaca ever adds one.
The exchanges' daily listing files carry an explicit `ETF` flag for every listed security, so
the ETF rule uses that flag, not names. A symbol missing from the directory is excluded
(`not_in_listing_directory`), because its type cannot be verified.

The **name rules in step 3 are a documented heuristic**, not provider metadata:

- **They exclude only what a listing name clearly identifies.** Names without any descriptor,
  such as "AT&T Inc." or "Visa Inc.", are kept. Requiring a positive "Common Stock" match would
  wrongly drop many large operating companies.
- **The ADR rule, when switched on, can miss.** An ADR whose listing name does not say so
  (for example "Taiwan Semiconductor Manufacturing Company Ltd.") passes. This is why `m2-dev`
  contains some ADRs, and why the default is now to keep ADRs consistently.

Every excluded symbol is stored with its reason, so the classification can be audited.

### Freezing and identity

The universe is stored in Postgres table `universes`:

- **Contents:** ranked members with their metrics, the rules, the funnel counts, every
  exclusion list and the input provenance (asset-list hash, listing-file hashes and creation
  times, daily-bar window).
- **Frozen:** a trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`.
- **`content_hash`:** sha256 over name, kind, as-of session, rules and ranked members. It is the
  identity that every experimental variant (A, B, C, D) reads.
- **`symbols_hash`:** sha256 of the sorted symbol list.
- **Determinism:** the generation time and input provenance are recorded but not hashed.
  Identical inputs give an identical hash (unit-tested with shuffled inputs).

## 2. History backfill

```powershell
python -m uv run python -m app.market_data.backfill --universe m2-dev   # 2 years ending at its as-of
```

- **Format:** 5-minute SIP bars, split-adjusted, regular session only, written to Parquet
  (`data/bars/provider=alpaca/feed=sip/tf=5/adj=split/symbol=*/YYYY.parquet`).
- **Bounded memory:** work goes one 50-symbol group at a time. Quality is computed from what
  was actually written.
- **Gaps:** missing bars are counted against the calendar grid and never filled. That grid
  handles holidays, early closes and DST.
- **Manifest:** each run writes a `bar_ingestions` row with the universe `content_hash`.

## 3. Series integrity boundaries

**Raw provider history is immutable.** The Parquet files hold exactly what Alpaca returned
(regular session only). Nothing is deleted, rewritten, price-adjusted by hand or imputed.
Reviewed facts about a symbol's history live in an append-only registry,
`backend/app/market_data/integrity.py` (`BOUNDARIES`). Git records who added each entry and
when, and each entry names its `source`. `registry_hash()` identifies the exact set a run used.
The API (`/api/market-data/boundaries`) and the Settings page show the registry.

| Symbol | Kind | Effective session | Why | Source |
|---|---|---|---|---|
| FIG | identity start | 2025-07-31 | Ticker reuse. Earlier bars are a different ~$21–23 security; Figma IPO'd 2025-07-31 (first bar 13:55 ET at $85). | M2 Alpaca validation 2026-10-16 |
| GRML | identity start | 2025-06-09 | Pre-merger shell (~$8–9, thin) before; the current company from 2025-06-09. | M2 Alpaca validation 2026-10-16 |
| CTVA | corporate-action discontinuity | 2026-10-01 | Separation/spin-off not covered by split adjustment: $77 → $12–14 on 80M shares. | M2 Alpaca validation 2026-10-16 |

**Semantics** (session-level, ET date of the bar start):

- **Identity start:** bars from sessions before the effective session are excluded from
  backtests and experiments. All bars of the effective session are eligible, including FIG's
  13:55 IPO bar.
- **Discontinuity:** history splits into separate segments. The new CTVA segment begins with
  the first regular-session bar on 2026-10-01. No indicator, strategy lookback or Kronos window
  may contain bars from both 2026-09-30 and 2026-10-01. Warm-up restarts from the first
  eligible bar on 2026-10-01.
- **Missing bars stay missing.** Segments carry gaps as gaps, and lookbacks skip over them.
  Nothing is synthesized.

**M3 obligations.** Every computation on bars must read through `EligibleBarReader.read_segments`
and take windows with `lookback_window(symbol, bars, end, n)`. That call returns `None` until
`n` bars exist in the current segment, which forces a fresh warm-up. `check_window` raises
`BoundaryViolation` for any window that starts before eligibility or spans a discontinuity. The
raw `ParquetBarStore.read` stays available for audit only.

Corrections are made by appending a new, documented entry, never by editing an existing one.

## 4. Freshness

- **What is probed:** the engine fetches Alpaca's latest **1-minute IEX** bars (real-time on
  the free plan) every 30 s for `MARKET_DATA_PROBE_SYMBOLS` (default AAPL, MSFT, SPY). It stores
  the bar time, the receive time and any error in `market_data_freshness`.
- **Computed at read time:** the API derives the status from the end of the newest completed
  bar. The status is therefore honest even if the engine dies.
  - **fresh:** that bar ended at most one bar plus 90 s ago.
  - **stale:** the bar is older than that, or it hasn't finished yet.
  - **unavailable:** no observation exists.
- **Failed probes:** the last good bar is kept, so its age keeps growing. The error is shown,
  and an audit event is written only when the probe changes between failing and recovered.
- **Where it shows:**
  - `/api/market-data/freshness` reports provider, feed, `as_of`, `received_at`, age and
    status for each live probe symbol and for each stored historical series.
  - The Overview page has a "Market data freshness" card.
  - `/api/status` summarizes it.
- **The `live` label:** data is labelled live only while it is actually fresh. Stored bars are
  always labelled historical.

## 5. Quotes

Historical quotes are **not** bulk-stored. Two years of SIP quotes for 200 symbols would be
many billions of rows. `MarketDataProvider.get_quotes` stays the capability, and the live tests
verify that it pages in order, respects `max_records` and reports truncation. In M3, quotes are
fetched and cached on demand around actual ORB signal timestamps for spread and
execution-cost modeling.

## 6. Verified against the real Alpaca API

Measured on 2026-10-16 with paper credentials on the free (`basic`) data plan. The live tests
in `backend/tests/live` (`pytest -m alpaca`) encode each of these findings.

| Question | Finding | How it was settled |
|---|---|---|
| What does bar `t` mean? | **The bar start.** The 5-minute AAPL bar at 13:30Z on 2026-10-15 has volume 2,897,976. That equals the sum of the 1-minute bars 13:30–13:34 (start-labelled). The end-labelled sum is 1,585,260. Open and high also match. | `test_bar_timestamp_is_bar_start` |
| Is the request `end` inclusive? | **Yes, on Alpaca's side.** Asking for 13:30–20:00Z returned 79 bars, including the bar starting at 20:00 (after the close). The adapter now enforces half-open `[start, end)` for bars and quotes. | `test_full_regular_session_has_every_5min_bar`, unit `test_inclusive_provider_end_is_made_half_open` |
| How are daily bars labelled? | **Midnight ET of the session** (`04:00Z` in summer). Every label falls on an XNYS session. | `test_daily_bars_are_labelled_midnight_et_on_sessions` |
| Does daily volume include extended hours? | **Yes.** AAPL 2026-10-15: daily 39,920,905; regular-session 1-minute sum 38,159,118; 04:00–20:00 1-minute sum 39,878,190. The universe ADV filter therefore uses volume including extended hours, about 4–5% above regular-session volume. The daily close (342.00) matches the last regular 1-minute close (341.9999). | diagnostic |
| Is the latest bar complete? | **Yes, it is the last completed minute.** At 15:03:10Z the latest IEX bar was 15:02–15:03. The 15:15 bar was received 4.8 s after it closed. | `test_iex_latest_bar_is_completed_and_fresh_during_session` |
| Recent SIP on the free plan | With an explicit `end` inside the last 15 minutes: **HTTP 403** "subscription does not permit querying recent SIP data". **Without `end`, Alpaca silently returns 200 with data only up to 15 minutes ago.** The adapter always sends `end` and refuses such requests before calling. | `test_recent_sip_is_403_on_basic_plan_when_end_is_explicit`, `test_recent_sip_is_refused_before_any_request` |
| Rate limit | `X-RateLimit-Limit: 200` requests per minute. | response headers |
| Quote volume | AAPL near the open: about 5,300 quotes per minute at 13:40 and 20,899 in the opening minute. 99.96% are two-sided; the median spread is 2.3 bps. One minute downloads in about 0.5 s. | diagnostic, `test_historical_quotes_paginate_in_order_and_respect_cap` |
| Asset master | 14,414 active `us_equity` assets (13,522 tradable). There is **no security-type field**: SPY and AAPL have the same keys. Attributes seen: `ptp_no_exception`, `ptp_with_exception`, `ipo`, `has_options`, `options_late_close`, `fractional_eh_enabled`, `overnight_tradable`, `overnight_halted`. | `test_asset_master_has_no_security_type_field` |

### m2-dev as frozen

- **as_of** 2026-10-15; **generated** 2026-10-16 15:10Z.
- **content_hash** `ecde41af9beb5c3032677fcd63ea5acd021418cc6a15c890e1cadd1e6ee8b2f9`;
  **symbols_hash** `56c64528200a254b47a56ba25cc355454988dd578550d09a0fe5ccaf7f2eb379`.
- **Determinism:** three independent builds produced the same hash, even though the hourly
  listing files had changed between them.
- **Funnel:** 14,414 assets → 5,207 after metadata → 1,156 after liquidity → 200 selected. The
  200th ranks at $237M per day.
- **Excluded:** etf 5,761 · price 2,217 · ADV 1,811 · below top 200: 956 · not tradable 892 ·
  not in listing directory 433 (all preferred/depositary series such as `JPM.PRC`; no common
  stock) · warrant 403 · ADR 329 · fund 311 · exchange (OTC) 308 · unit 270 · debt 172 ·
  preferred 130 · right 122 · PTP 58 · insufficient history 23 · ETN 14 · limited partnership 4.
- **Scope:** US-listed liquid equities. Rules `m2-dev-v1` filtered name-identified ADRs. Some
  ADRs whose official listing name says "Common Stock" or "Ordinary Shares" remain members, as
  intended: NVO, BP, UMC, TEVA and probably STM.

### Two-year backfill (ingestion 1)

| | |
|---|---|
| Range | 2024-10-16 → 2026-10-15: 501 sessions, of which 5 early closes (2024-11-29, 2024-12-24, 2025-07-03, 2025-11-28, 2025-12-24) |
| Bars written | **7,577,048** (0 rejected, 0 retries, 0 zero-volume bars) |
| Expected on the full grid | 7,779,600 (200 × 38,898). The manifest's "missing 202,552" counts pre-listing time too |
| Symbols with full two-year history | 191 of 200 |
| Listed or re-listed inside the window | CRWV 2025-03-28, CRCL 2025-06-05, BMNR 2025-06-05, SKYD 2025-08-07, PURR 2025-12-03, MDLN 2025-12-17, FPS 2026-02-05, SUNB 2026-03-02, MMED 2026-03-06 |
| Gaps within each symbol's trading life | 30,700 of 7,607,748 = 99.60% complete (counting from each symbol's first stored bar) |
| **Gaps within eligible history** (section 3 applied) | **11,050 of 7,580,160 = 99.854% complete.** 155 symbols are 100% complete. Worst: JHX 93.6%, ASST 94.1%, AXTI 96.4%, GRML 97.1% (from 2025-06-09), ORLY 97.5%. FIG has 53 missing, all of them the 2025-07-31 slots before its 13:55 IPO open |
| Where the gaps are | Mostly midday (11:45–14:10 ET) in names that were small or thinly traded early in the window (FIG pre-IPO, GRML, JHX, ASST, AXTI, ORLY pre-split, KOD, ONDS). FIG, GRML, JHX and ASST account for 25,265 of the 30,700. Gaps are not filled |
| Storage | **255 MB** (243 MiB) in 588 Parquet files (zstd), about 34 bytes per bar |
| Duration | 62 minutes (15:10–16:13Z). Fetching and parsing pages is the bottleneck; we stayed well under Alpaca's 200 requests per minute |

### Known data limitations

1. **Ticker reuse (FIG).** Alpaca keys history by symbol, so the earlier security's 116
   sessions are stored under FIG. Handled by an identity-start boundary (section 3); the raw
   bars remain.
2. **Pre-merger shell (GRML).** Handled by an identity-start boundary at 2025-06-09.
3. **Spin-off not adjusted (CTVA).** Handled by a discontinuity at 2026-10-01: no window may
   span it, and warm-up restarts after it. Raw prices are not adjusted.
4. **Selection on recent liquidity.** Members were chosen on the last 20 sessions. Several
   (for example AXTI, KOD, ONDS) were far less liquid earlier in the window, which is where
   most gaps sit. This adds to the survivorship bias in section 1.
5. **ADRs in m2-dev.** It is described as US-listed liquid equities. Unlabelled ADRs (NVO,
   BP, UMC, TEVA, STM) are members; name-identified ADRs were filtered (section 1).
6. **Price changes after selection.** The $5–$100 bound applies on the as-of date only;
   historical prices fall outside it (for example ORLY before its split).

No stored data was modified. Items 1–3 are handled by the registry in section 3. Other
corporate actions found later must be added there in the same way.
