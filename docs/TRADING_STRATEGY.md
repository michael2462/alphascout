# ORB v1: trading strategy (variant A, no gates)

This is the definitive ORB v1 specification, as implemented in
`backend/app/strategies/` (rules), `backend/app/risk/sizing.py` (sizing) and
`backend/app/backtest/runner.py` (the per-symbol driver).

- **Shared code:** the backtest and the future live runtime (M7) call the same pure functions.
- **Configurable:** every parameter lives in `OrbConfig` / `RiskConfig`.
- **Traceable:** each run records the config hash.

## Data

- **Bars:** 5-minute, regular-session, split-adjusted SIP bars, read only through
  `EligibleBarReader`, so integrity boundaries apply (`docs/MARKET_DATA.md` §3).
- **Time stamps:** bar `[t, t + 5m)` is labelled by its start and becomes known at `t + 5m`.
- **Missing bars stay missing.** Nothing is filled or interpolated.

## Opening range

- **The range:** the 09:30 ET bar. **ORH** is its high and **ORL** its low.
- **Missing 09:30 bar:** the symbol does not trade that session.

## Trigger

A completed bar is a trigger when **all** of these hold:

| Rule | Default |
|---|---|
| Its close falls in `[open + 10 min, no_new_entries)`: 09:40 up to, but excluding, 15:30 ET (12:30 on early-close days) | `first_signal_close_minutes = 10` |
| `close > ORH × (1 + buffer)` | `breakout_buffer = 0.0005` |
| `close > open` | |
| `volume ≥ multiplier × median(volume of the same ET time slot over the prior 20 sessions)` | `volume_multiplier = 1.5`, `volume_lookback_sessions = 20` |
| At least 15 of those 20 slots exist (missing slots are missing, not zero) | `min_slot_observations = 15` |
| All 20 lookback sessions lie in the current integrity segment (fresh warm-up after a boundary) | |

Only the first entry per symbol per session is allowed. If a trigger is rejected, a later
trigger the same session may still enter.

## Entry checks at decision time T (the trigger bar's end)

1. **Quote:** the last valid two-sided SIP quote with `T − 15 s ≤ ts ≤ T`. If there is none,
   the entry is **rejected** (`no_entry_quote` / `stale_entry_quote`).
2. **Spread:** `(ask − bid) / mid ≤ 0.30%`, otherwise `spread_too_wide`.
3. **Split factor:** `f = trigger close / quote mid` must match a split ratio within 2%
   (normally 1), otherwise `adjustment_mismatch` (fail closed). Execution and accounting use
   raw prices: real share counts and real per-share fees.
4. **Stop:** `ORL(raw) − $0.01`. The distance `(ask − stop) / ask` must lie in
   `[0.2%, 3.0%]`. The stop is never moved closer to increase size.
5. **Entry:** a marketable limit at `ask × 1.001`.
   - It fills at the **next bar's open**, which must be the bar starting exactly at T.
   - There is no fill if that bar is missing (`next_bar_missing`) or opens above the limit
     (`limit_not_filled`).

## Size

```
shares = floor(0.25% × start-of-day equity / (ask − stop))
         capped by  floor(equity / max_positions / ask)        (slot cash)
                    floor(settled cash / ask)                    (cash_t1; portfolio only)
                    floor(1% × signal-bar volume)                (liquidity, raw shares)
shares < 1  →  rejected
```

## Position management (completed bars only, conservative order)

1. **Forced flatten:** at the open of the `eod_liquidation` bar (15:45 ET; 12:45 on
   early-close days). If it opens below the stop, the exit is reported as a stop.
2. **Stop:** if the bar's low reaches the stop, exit at the stop, or at the open on a gap
   through it. This is checked before any trailing update, so a bar that touches both the stop
   and a new trailing level stops out.
3. **Trailing:**
   - **Breakeven:** once a completed bar's high is at least entry + 1R, the stop moves to the
     entry.
   - **ATR trail:** after that, `stop = max(stop, highest close − 1.0 × ATR14)`. ATR14 is the
     simple mean of 14 true ranges within the current integrity segment.
   - **Timing and direction:** an update applies from the next bar, and the stop never moves
     down.
4. **No later bar:** if no bar at or after the flatten time exists, the exit is the last
   available close, flagged `forced_exit_fallback`.

Entry and trailing use the adjusted fill reference (the next bar's open). R for reporting is
`net P&L / (shares × (ask − initial stop))`.

## Portfolio rules

- **Account:** $3,000 virtual capital, `cash_t1`. At the open, cash equals equity, because
  everything is flat and settled. Same-day sale proceeds are not reused.
- **Limits:** at most 2 concurrent positions and at most 2 entries per day.
- **Daily loss limit:** realized plus marked P&L ≤ −1% of start-of-day equity blocks new
  entries for the rest of the day.
- **Ordering:** simultaneous triggers are taken in universe rank order (dollar volume), then
  by symbol.
