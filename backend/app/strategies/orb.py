"""ORB v1 rules (docs/TRADING_STRATEGY.md). Pure and synchronous: no I/O, no clock, no globals.

The backtest drives these functions through `backtest.runner.OrbSymbolRunner`; the M7 live
runtime will drive the same functions, so there is exactly one implementation of the strategy.

Price domains: stored bars are split-adjusted; quotes are raw (as traded). An `EntryPlan` carries
the day's adjustment factor `f = adjusted / raw` so that execution and accounting happen in raw
prices (real share counts, real per-share fees) while signals use the stored bars.
"""

import math
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Final

from app.core.calendar import SessionTimes
from app.engine.scheduler import DEFAULT_JOBS, JobSpec
from app.strategies.config import OrbConfig

# Common split ratios (both directions) used to recognise the adjustment factor of a day.
_SPLIT_RATIOS: Final = sorted(
    {float(r) for r in (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)}
    | {1.0 / r for r in (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)}
)
_FACTOR_TOLERANCE: Final = math.log(1.02)


def _job(name: str) -> JobSpec:
    return next(j for j in DEFAULT_JOBS if j.name == name)


@dataclass(frozen=True, slots=True)
class SessionRules:
    """Time rules of one session, anchored like the live schedule (early closes included)."""

    session: date
    open_utc: datetime
    close_utc: datetime
    first_signal_close: datetime  # open + 10m (09:40)
    entry_cutoff: datetime  # no new entries at or after this (close - 30m)
    eod_exit: datetime  # forced flattening (close - 15m)


def session_rules(s: SessionTimes, cfg: OrbConfig) -> SessionRules:
    return SessionRules(
        session=s.day,
        open_utc=s.open_utc,
        close_utc=s.close_utc,
        first_signal_close=s.open_utc + timedelta(minutes=cfg.first_signal_close_minutes),
        entry_cutoff=_job("no_new_entries").run_at(s),
        eod_exit=_job("eod_liquidation").run_at(s),
    )


@dataclass(frozen=True, slots=True)
class Trigger:
    """A completed bar that breaks out of the opening range on volume. Thresholds are kept as
    ratios so stricter configurations can filter the same trigger set."""

    symbol: str
    session: date
    bar_start: datetime
    decision_at: datetime  # bar end: the earliest moment the bar is known
    open: float
    close: float
    volume: int
    orh: float
    orl: float
    breakout_ratio: float  # close / ORH - 1
    slot_median: float
    volume_ratio: float  # volume / slot_median

    def passes(self, cfg: OrbConfig) -> bool:
        return (
            self.breakout_ratio > cfg.breakout_buffer and self.volume_ratio >= cfg.volume_multiplier
        )


def trigger_reason(
    bar_start: datetime,
    bar_end: datetime,
    o: float,
    c: float,
    volume: int,
    orh: float | None,
    slot_median: float | None,
    rules: SessionRules,
    cfg: OrbConfig,
) -> str | None:
    """None when the bar is a trigger under `cfg`, otherwise the first failing reason."""
    if orh is None:
        return "no_opening_range"
    if bar_end < rules.first_signal_close or bar_end >= rules.entry_cutoff:
        return "outside_signal_window"
    if not c > orh * (1 + cfg.breakout_buffer):
        return "no_breakout"
    if not c > o:
        return "not_up_bar"
    if slot_median is None or slot_median <= 0:
        return "insufficient_slot_history"
    if volume < cfg.volume_multiplier * slot_median:
        return "low_volume"
    return None


@dataclass(frozen=True, slots=True)
class QuoteView:
    ts: datetime
    bid: float
    ask: float


@dataclass(frozen=True, slots=True)
class EntryPlan:
    trigger: Trigger
    factor: float  # adjusted / raw for this session
    quote: QuoteView
    spread_pct: float
    limit_adj: float
    stop_raw: float
    stop_adj: float
    est_entry_raw: float  # the ask: sizing and R use it
    risk_per_share_raw: float


@dataclass(frozen=True, slots=True)
class Rejection:
    reason: str
    detail: str = ""


def adjustment_factor(close_adj: float, mid_raw: float) -> float | None:
    """Recognise f = adjusted / raw as a split ratio; None when it is not one (fail closed)."""
    if close_adj <= 0 or mid_raw <= 0:
        return None
    raw_ratio = close_adj / mid_raw
    best = min(_SPLIT_RATIOS, key=lambda r: abs(math.log(raw_ratio / r)))
    return best if abs(math.log(raw_ratio / best)) <= _FACTOR_TOLERANCE else None


def plan_entry(t: Trigger, quote: QuoteView | None, cfg: OrbConfig) -> EntryPlan | Rejection:
    """Spread, quote-freshness and stop-distance checks at decision time `t.decision_at`."""
    if quote is None:
        return Rejection("no_entry_quote")
    if quote.ts > t.decision_at:
        raise ValueError("entry quote is after the decision time (lookahead)")
    if (t.decision_at - quote.ts).total_seconds() > cfg.entry_quote_max_age_s:
        return Rejection("stale_entry_quote")
    if not (quote.bid > 0 and quote.ask >= quote.bid):
        return Rejection("no_two_sided_quote")
    mid = (quote.bid + quote.ask) / 2
    spread_pct = (quote.ask - quote.bid) / mid
    if spread_pct > cfg.max_spread_pct:
        return Rejection("spread_too_wide", f"{spread_pct:.5f}")
    f = adjustment_factor(t.close, mid)
    if f is None:
        return Rejection("adjustment_mismatch", f"close {t.close} vs mid {mid}")
    stop_raw = t.orl / f - cfg.stop_offset_usd
    if stop_raw <= 0:
        return Rejection("invalid_stop")
    dist = (quote.ask - stop_raw) / quote.ask
    if dist < cfg.min_stop_pct:
        return Rejection("stop_too_tight", f"{dist:.5f}")
    if dist > cfg.max_stop_pct:
        return Rejection("stop_too_wide", f"{dist:.5f}")
    return EntryPlan(
        trigger=t,
        factor=f,
        quote=quote,
        spread_pct=spread_pct,
        limit_adj=quote.ask * (1 + cfg.entry_limit_offset) * f,
        stop_raw=stop_raw,
        stop_adj=stop_raw * f,
        est_entry_raw=quote.ask,
        risk_per_share_raw=quote.ask - stop_raw,
    )


def entry_fill(
    plan: EntryPlan, next_start: datetime | None, next_open: float | None
) -> float | Rejection:
    """Marketable limit filled at the next bar's open, if that bar exists and is within limit."""
    if next_start is None or next_open is None or next_start != plan.trigger.decision_at:
        return Rejection("next_bar_missing")
    if next_open > plan.limit_adj:
        return Rejection("limit_not_filled", f"open {next_open} > limit {plan.limit_adj:.4f}")
    return next_open


@dataclass(frozen=True, slots=True)
class PositionState:
    entry_ref: float  # fill reference (next open, adjusted domain); trailing uses it
    initial_stop: float
    stop: float  # current stop, adjusted domain
    breakeven_armed: bool = False
    highest_close: float = 0.0

    @property
    def risk_ref(self) -> float:
        return self.entry_ref - self.initial_stop


@dataclass(frozen=True, slots=True)
class Exit:
    reason: str  # "stop" | "eod"
    bar_start: datetime
    ref_price: float  # adjusted domain, before costs


def open_position(entry_ref: float, stop: float) -> PositionState:
    return PositionState(entry_ref=entry_ref, initial_stop=stop, stop=stop, highest_close=entry_ref)


def manage_bar(
    pos: PositionState,
    bar_start: datetime,
    o: float,
    h: float,
    low: float,
    c: float,
    atr: float | None,
    rules: SessionRules,
    cfg: OrbConfig,
) -> tuple[Exit | None, PositionState]:
    """One completed bar for an open long position.

    Order (conservative): forced EOD exit at the bar open; then the current stop against the
    bar's low (a gap fills at the open); only then the trailing update, which applies from the
    *next* bar. So a bar that touches both the stop and a new trailing level stops out first.
    """
    if bar_start >= rules.eod_exit:
        return Exit("stop" if o <= pos.stop else "eod", bar_start, o), pos
    if low <= pos.stop:
        return Exit("stop", bar_start, min(o, pos.stop)), pos
    nxt = pos
    if not nxt.breakeven_armed and h >= nxt.entry_ref + cfg.breakeven_at_r * nxt.risk_ref:
        nxt = replace(nxt, breakeven_armed=True, stop=max(nxt.stop, nxt.entry_ref))
    if nxt.breakeven_armed:
        nxt = replace(nxt, highest_close=max(nxt.highest_close, c))
        if atr is not None:
            nxt = replace(nxt, stop=max(nxt.stop, nxt.highest_close - cfg.trail_atr_mult * atr))
    return None, nxt
