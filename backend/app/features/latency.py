"""Executable performance under decision latency (no LLM; measured from data).

The canonical fill model enters at the open of the bar that starts at the decision time T
(a marketable limit at ask(T) x 1.001). A model that answers d seconds later cannot get that
print. Two measurements separate "offline decision quality" from "executable performance":

1. `delayed_entry`: re-simulate every canonical signal with the entry one bar later (the open
   at T + 5 min, same limit, same stop and management rules). This is the executable estimate
   for a slow or batched decision (d >= 5 min) and an upper bound on the cost of a shorter delay
   under the next-open fill convention. Exit quotes are replaced by the conservative fallback
   spread for both the original and the delayed path, so the two are priced identically.
2. `quote_drift`: for a seeded sample of signals, fetch consolidated quotes in [T, T + 30 s]
   and measure the ask at T + 5/10/20/30 s against the model entry price, in units of risk
   per share, and whether the original limit would still be marketable.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from app.backtest.config import BASELINE, BacktestConfig
from app.backtest.costs import cost_path
from app.backtest.data_access import ResearchDataAccess
from app.backtest.engine import collect_days, superset_config
from app.backtest.fill_model import BAR, Path, SymbolDay
from app.core.calendar import MarketCalendar
from app.domain.market import Feed
from app.features.signals import Signal
from app.market_data.provider import MarketDataProvider
from app.obs.logging import get_logger
from app.strategies.orb import (
    EntryPlan,
    QuoteView,
    Rejection,
    manage_bar,
    open_position,
    plan_entry,
)

log = get_logger("features.latency")
DRIFT_SECONDS = (5, 10, 20, 30)


@dataclass
class DelayedResult:
    symbol: str
    session: date
    decision_at: datetime
    original_net_r: float
    delayed_net_r: float | None  # None: not filled (open after the delay above the limit)
    delayed_entry_move_r: float | None  # (delayed entry - original entry) / risk per share


def _delayed_path(
    day: SymbolDay, plan: EntryPlan, trig_row: int, cfg: BacktestConfig
) -> Path | Rejection:
    entry_row = trig_row + 2  # one bar later than the canonical entry
    if entry_row >= len(day.starts):
        return Rejection("next_bar_missing")
    if day.starts[entry_row] != plan.trigger.decision_at + BAR:
        return Rejection("next_bar_missing")
    fill = day.o[entry_row]
    if fill > plan.limit_adj:
        return Rejection("limit_not_filled")
    pos = open_position(fill, plan.stop_adj)
    for i in range(entry_row, len(day.starts)):
        ex, pos = manage_bar(
            pos,
            day.starts[i],
            day.o[i],
            day.h[i],
            day.low[i],
            day.c[i],
            day.atr[i],
            day.rules,
            cfg.orb,
        )
        if ex is not None:
            at_open = ex.reason == "eod" or ex.ref_price == day.o[i]
            release = day.starts[i] if at_open else day.starts[i] + BAR
            return Path(
                entry_row,
                day.starts[entry_row],
                fill,
                i,
                ex.bar_start,
                ex.reason,
                ex.ref_price,
                release,
            )
    last = len(day.starts) - 1
    return Path(
        entry_row,
        day.starts[entry_row],
        fill,
        last,
        day.starts[last],
        "forced_exit_fallback",
        day.c[last],
        day.starts[last] + BAR,
    )


def delayed_entry(
    signals: Sequence[Signal],
    access: ResearchDataAccess,
    calendar: MarketCalendar,
    grid: Sequence[BacktestConfig],
    fold_config: dict[int, str],
    symbols: Sequence[str],
) -> tuple[list[DelayedResult], dict[str, Any]]:
    by_hash = {c.config_hash: c for c in grid}
    first = min(s.session for s in signals)
    last = max(s.session for s in signals)
    days = collect_days(
        symbols, access, superset_config([c.orb for c in grid]), calendar, first, last
    )
    index = {(d.symbol, d.session): d for d in days}
    out: list[DelayedResult] = []
    missing = 0
    for sig in signals:
        day = index.get((sig.symbol, sig.session))
        cfg = by_hash[fold_config[sig.fold]]
        trig = next(
            (
                (row, t)
                for row, t in (day.triggers if day else [])
                if t.decision_at == sig.decision_at
            ),
            None,
        )
        if day is None or trig is None or sig.entry_quote_ts is None:
            missing += 1
            continue
        row, t = trig
        plan = plan_entry(t, QuoteView(sig.entry_quote_ts, sig.entry_bid, sig.entry_ask), cfg.orb)
        if isinstance(plan, Rejection):
            missing += 1
            continue
        from app.backtest.fill_model import simulate_path

        p0 = simulate_path(day, plan, row, cfg.orb)
        if isinstance(p0, Rejection):
            missing += 1
            continue
        sc = cfg.scenario(BASELINE)
        c0 = cost_path(plan, p0, sig.shares, None, sc, sig.session)
        p1 = _delayed_path(day, plan, row, cfg)
        if isinstance(p1, Rejection):
            out.append(
                DelayedResult(sig.symbol, sig.session, sig.decision_at, c0.r_multiple, None, None)
            )
            continue
        c1 = cost_path(plan, p1, sig.shares, None, sc, sig.session)
        move = (p1.entry_ref - p0.entry_ref) / plan.factor / plan.risk_per_share_raw
        out.append(
            DelayedResult(
                sig.symbol, sig.session, sig.decision_at, c0.r_multiple, c1.r_multiple, move
            )
        )
    filled = [r for r in out if r.delayed_net_r is not None]
    summary = {
        "signals": len(signals),
        "resimulated": len(out),
        "unmatched": missing,
        "not_filled_after_delay": len(out) - len(filled),
        "share_not_filled": round((len(out) - len(filled)) / max(len(out), 1), 4),
        "mean_net_r_original_fallback_costs": round(
            float(np.mean([r.original_net_r for r in out])), 5
        )
        if out
        else None,
    }
    if filled:
        delayed = np.array([float(r.delayed_net_r or 0.0) for r in filled])
        original = np.array([r.original_net_r for r in filled])
        moves = np.array([float(r.delayed_entry_move_r or 0.0) for r in filled])
        summary.update(
            {
                "mean_net_r_delayed_filled_only": round(float(delayed.mean()), 5),
                "mean_net_r_original_same_subset": round(float(original.mean()), 5),
                "entry_move_r_p50": round(float(np.percentile(moves, 50)), 4),
                "entry_move_r_p90": round(float(np.percentile(moves, 90)), 4),
                "delayed_minus_original_r_mean": round(float((delayed - original).mean()), 5),
            }
        )
    return out, summary


@dataclass
class DriftResult:
    symbol: str
    session: date
    decision_at: datetime
    quotes: int
    truncated: bool
    covered_through_s: float
    ask_move_r: dict[int, float | None]  # seconds -> (ask(T+d) - model entry) / risk per share
    marketable: dict[int, bool | None]  # ask(T+d) <= original limit


def quote_drift(
    signals: Sequence[Signal],
    provider: MarketDataProvider,
    entry_open_raw: dict[tuple[str, date], float],
    sample: int,
    seed: int,
) -> tuple[list[DriftResult], dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311 - sampling
    picked = sorted(
        rng.sample(list(signals), min(sample, len(signals))), key=lambda s: s.decision_at
    )
    out: list[DriftResult] = []
    for i, sig in enumerate(picked, start=1):
        t = sig.decision_at
        batch = provider.get_quotes(
            [sig.symbol], t, t + timedelta(seconds=30, microseconds=1), Feed.SIP, max_records=10_000
        )
        qs = sorted(batch.quotes.get(sig.symbol, []), key=lambda q: q.ts)
        covered = (qs[-1].ts - t).total_seconds() if qs else 0.0
        if batch.truncated and qs:
            covered = min(covered, (qs[-1].ts - t).total_seconds())
        entry = entry_open_raw.get((sig.symbol, sig.session))
        risk = sig.entry_ask - sig.stop_raw
        limit = sig.entry_ask * 1.001
        moves: dict[int, float | None] = {}
        mk: dict[int, bool | None] = {}
        for d in DRIFT_SECONDS:
            at = t + timedelta(seconds=d)
            prior = [q for q in qs if q.ts <= at and q.ask > 0]
            if not prior or (batch.truncated and covered < d) or entry is None or risk <= 0:
                moves[d], mk[d] = None, None
                continue
            ask = prior[-1].ask
            moves[d] = (ask - entry) / risk
            mk[d] = ask <= limit
        out.append(
            DriftResult(
                sig.symbol,
                sig.session,
                t,
                len(qs),
                bool(batch.truncated),
                round(covered, 3),
                moves,
                mk,
            )
        )
        if i % 50 == 0:
            log.info("quote_drift_progress", done=i, of=len(picked))
    summary: dict[str, Any] = {"sampled": len(out), "truncated": sum(r.truncated for r in out)}
    for d in DRIFT_SECONDS:
        vals = np.array([float(v) for r in out if (v := r.ask_move_r[d]) is not None])
        mkt = np.array([float(v) for r in out if (v := r.marketable[d]) is not None])
        block: dict[str, Any] = {"n": len(vals)}
        if len(vals):
            block.update(
                {
                    "ask_move_r_p50": round(float(np.percentile(vals, 50)), 4),
                    "ask_move_r_p75": round(float(np.percentile(vals, 75)), 4),
                    "ask_move_r_p90": round(float(np.percentile(vals, 90)), 4),
                    "ask_move_r_mean": round(float(vals.mean()), 4),
                    "share_adverse_over_0.1r": round(float((vals > 0.1).mean()), 4),
                    "share_still_marketable_at_original_limit": round(float(mkt.mean()), 4),
                }
            )
        summary[f"t+{d}s"] = block
    return out, summary
