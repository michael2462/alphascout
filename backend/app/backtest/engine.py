"""Backtest engine: data pass, per-signal ledger and portfolio simulation.

1. `collect_days`: every universe symbol is read through `ResearchDataAccess` (integrity
   boundaries applied, holdout refused) and fed bar by bar to `OrbSymbolRunner`. Sessions with
   at least one trigger are kept in memory with their bars and ATR values.
2. `run_ledger`: every symbol-session is evaluated independently (fixed capital, no portfolio
   limits): the first trigger that passes the entry checks and fills is the trade; earlier
   triggers are recorded with their rejection reason. This is the counterfactual signal ledger.
3. `run_portfolio`: one virtual account (cash_t1, max positions, daily loss limit) takes the
   same triggers in time order.

Strategy B passes a `SignalGate` (the pre-market research gate). It is consulted only once a
signal has passed every deterministic check, so it never changes what A would do with the
signals it keeps; a gate rejection never uses capacity. With `gate=None` (Strategy A) the code
path is exactly M3's.

Triggers are processed in global time order, so all quotes needed at one timestamp are
fetched in one batched request (through `QuoteSource`), and only where they are needed.
"""

import heapq
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

from app.backtest.config import BacktestConfig, CostScenario
from app.backtest.costs import Costed, cost_path
from app.backtest.data_access import ResearchDataAccess
from app.backtest.fill_model import BAR, Path, SymbolDay, simulate_path
from app.backtest.quotes import QuoteKey, QuoteSource
from app.backtest.runner import OrbSymbolRunner
from app.core.calendar import MarketCalendar
from app.obs.logging import get_logger
from app.risk.sizing import size_position
from app.strategies.config import OrbConfig
from app.strategies.orb import EntryPlan, QuoteView, Rejection, Trigger, plan_entry
from app.strategies.research_gate import PASS, SignalGate

log = get_logger("backtest.engine")


# -- 1. data pass -------------------------------------------------------------------------------


def superset_config(configs: Sequence[OrbConfig]) -> OrbConfig:
    """The most permissive trigger thresholds of a grid; every other field must agree, so one
    data pass serves all configurations (each filters the shared triggers)."""
    base = configs[0]
    shared = {"breakout_buffer", "volume_multiplier", "trail_atr_mult"}
    for c in configs[1:]:
        a = base.model_dump(exclude=shared)
        b = c.model_dump(exclude=shared)
        if a != b:
            raise ValueError(
                "grid configs may differ only in breakout_buffer, "
                "volume_multiplier and trail_atr_mult"
            )
    return base.model_copy(
        update={
            "breakout_buffer": min(c.breakout_buffer for c in configs),
            "volume_multiplier": min(c.volume_multiplier for c in configs),
        }
    )


def collect_days(
    symbols: Sequence[str],
    access: ResearchDataAccess,
    orb: OrbConfig,
    calendar: MarketCalendar,
    first_day: date,
    last_day: date,
) -> list[SymbolDay]:
    """Read warm-up history plus first_day..last_day; keep sessions in range with a trigger."""
    warm_first = calendar.sessions_ending(
        calendar.previous_session(first_day), orb.volume_lookback_sessions + 1
    )[0]
    days: list[SymbolDay] = []
    for rank, sym in enumerate(symbols, start=1):
        runner = OrbSymbolRunner(sym, orb, calendar)
        current: SymbolDay | None = None
        for segment in access.read_segments(sym, warm_first, last_day):
            for b in segment:
                ev = runner.on_bar(b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end)
                session = runner.rules.session if runner.rules else None
                if session is None or session < first_day:
                    continue
                if current is None or current.session != session:
                    if current is not None and current.triggers:
                        days.append(current)
                    assert runner.rules is not None
                    current = SymbolDay(
                        sym, rank, session, runner.rules, [], [], [], [], [], [], []
                    )
                current.starts.append(b.start)
                current.o.append(b.open)
                current.h.append(b.high)
                current.low.append(b.low)
                current.c.append(b.close)
                current.v.append(b.volume)
                current.atr.append(ev.atr)
                if ev.trigger is not None:
                    current.triggers.append((len(current.starts) - 1, ev.trigger))
        if current is not None and current.triggers:
            days.append(current)
        if rank % 25 == 0:
            log.info("collect_progress", symbols=rank, of=len(symbols), symbol_days=len(days))
    days.sort(key=lambda d: (d.session, d.rank))
    return days


# -- records ------------------------------------------------------------------------------------


@dataclass
class SignalRecord:
    symbol: str
    session: date
    decision_at: datetime
    breakout_ratio: float
    volume_ratio: float
    outcome: str  # "entered" or a rejection reason
    detail: str = ""


@dataclass
class TradeRecord:
    book: str  # "ledger" | "portfolio"
    symbol: str
    rank: int
    session: date
    decision_at: datetime
    entry_at: datetime
    exit_at: datetime
    exit_reason: str
    held_bars: int
    factor: float
    entry_quote_ts: datetime
    entry_bid: float
    entry_ask: float
    entry_spread_pct: float
    exit_quote_ts: datetime | None
    stop_initial_raw: float
    costed: Costed

    def flat(self) -> dict[str, Any]:
        d = {k: v for k, v in asdict(self).items() if k != "costed"}
        d.update(asdict(self.costed))
        return d


@dataclass
class LedgerResult:
    signals: list[SignalRecord] = field(default_factory=list)  # evaluated triggers
    trades: dict[str, list[TradeRecord]] = field(default_factory=dict)  # by scenario
    triggers_total: int = 0  # triggers under this config, incl. those after a same-day entry


@dataclass
class PortfolioResult:
    scenario: str
    candidates: int = 0  # triggers under this config on the simulated sessions
    trades: list[TradeRecord] = field(default_factory=list)
    equity: list[tuple[date, float]] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))


# -- helpers ------------------------------------------------------------------------------------


def _entry_key(t: Trigger, orb: OrbConfig) -> QuoteKey:
    return (t.symbol, t.decision_at, orb.entry_quote_max_age_s)


def _exit_key(day: SymbolDay, path: Path, orb: OrbConfig) -> QuoteKey:
    return (day.symbol, path.exit_at, orb.exit_quote_max_age_s)


@dataclass
class _Entry:
    day: SymbolDay
    trigger: Trigger
    plan: EntryPlan
    path: Path


def _try_enter(
    day: SymbolDay, row: int, t: Trigger, quote: QuoteView | None, cfg: BacktestConfig
) -> _Entry | Rejection:
    plan = plan_entry(t, quote, cfg.orb)
    if isinstance(plan, Rejection):
        return plan
    path = simulate_path(day, plan, row, cfg.orb)
    if isinstance(path, Rejection):
        return path
    return _Entry(day, t, plan, path)


def _record(book: str, e: _Entry, exit_quote: QuoteView | None, costed: Costed) -> TradeRecord:
    return TradeRecord(
        book=book,
        symbol=e.day.symbol,
        rank=e.day.rank,
        session=e.day.session,
        decision_at=e.trigger.decision_at,
        entry_at=e.path.entry_at,
        exit_at=e.path.exit_at,
        exit_reason=e.path.exit_reason,
        held_bars=e.path.held_bars(),
        factor=e.plan.factor,
        entry_quote_ts=e.plan.quote.ts,
        entry_bid=e.plan.quote.bid,
        entry_ask=e.plan.quote.ask,
        entry_spread_pct=e.plan.spread_pct,
        exit_quote_ts=exit_quote.ts if exit_quote else None,
        stop_initial_raw=e.plan.stop_raw,
        costed=costed,
    )


# -- 2. ledger ----------------------------------------------------------------------------------


def run_ledger(
    days: Sequence[SymbolDay],
    cfg: BacktestConfig,
    quotes: QuoteSource,
    sessions: set[date] | None = None,
    gate: SignalGate | None = None,
) -> LedgerResult:
    orb, risk = cfg.orb, cfg.risk
    equity = float(risk.initial_capital)
    out = LedgerResult()
    eligible = [d for d in days if sessions is None or d.session in sessions]
    # Per symbol-day: the triggers that pass this config, in time order.
    queues = {i: [(r, t) for r, t in d.triggers if t.passes(orb)] for i, d in enumerate(eligible)}
    out.triggers_total = sum(len(q) for q in queues.values())
    heap: list[tuple[datetime, int, str, int, int]] = []
    for i, q in queues.items():
        if q:
            heapq.heappush(heap, (q[0][1].decision_at, eligible[i].rank, eligible[i].symbol, i, 0))
    entries: list[_Entry] = []
    while heap:
        t0 = heap[0][0]
        group = []
        while heap and heap[0][0] == t0:
            group.append(heapq.heappop(heap))
        got = quotes.get_many(_entry_key(queues[g[3]][g[4]][1], orb) for g in group)
        for _, _, _, i, k in group:
            row, trig = queues[i][k]
            res = _try_enter(eligible[i], row, trig, got[_entry_key(trig, orb)], cfg)
            if isinstance(res, _Entry):
                shares = size_position(
                    equity,
                    res.plan.risk_per_share_raw,
                    res.plan.est_entry_raw,
                    trig.volume * res.plan.factor,
                    None,
                    risk,
                )
                if shares >= 1:
                    verdict = PASS if gate is None else gate.decide(trig.symbol, trig.session)
                    if verdict != PASS:
                        # Sticky for the symbol-day: the gate is decided once before the open.
                        out.signals.append(_signal(trig, f"research_{verdict}"))
                        continue
                    entries.append(res)
                    out.signals.append(_signal(trig, "entered"))
                    continue
                res = Rejection("size_below_one_share")
            out.signals.append(_signal(trig, res.reason, res.detail))
            if k + 1 < len(queues[i]):
                nxt = queues[i][k + 1][1]
                heapq.heappush(heap, (nxt.decision_at, eligible[i].rank, nxt.symbol, i, k + 1))

    exit_quotes = quotes.get_many(_exit_key(e.day, e.path, orb) for e in entries)
    for sc in cfg.cost_scenarios:
        trades = []
        for e in entries:
            shares = size_position(
                equity,
                e.plan.risk_per_share_raw,
                e.plan.est_entry_raw,
                e.trigger.volume * e.plan.factor,
                None,
                risk,
            )
            xq = exit_quotes[_exit_key(e.day, e.path, orb)]
            trades.append(
                _record("ledger", e, xq, cost_path(e.plan, e.path, shares, xq, sc, e.day.session))
            )
        out.trades[sc.name] = trades
    out.signals.sort(key=lambda s: (s.decision_at, s.symbol))
    return out


def _signal(t: Trigger, outcome: str, detail: str = "") -> SignalRecord:
    return SignalRecord(
        t.symbol, t.session, t.decision_at, t.breakout_ratio, t.volume_ratio, outcome, detail
    )


# -- 3. portfolio -------------------------------------------------------------------------------


@dataclass
class _Open:
    entry: _Entry
    shares: int
    costed: Costed
    record: TradeRecord


def run_portfolio(
    days: Sequence[SymbolDay],
    cfg: BacktestConfig,
    quotes: QuoteSource,
    scenario: CostScenario,
    sessions: Sequence[date],
    start_equity: float,
    gate: SignalGate | None = None,
) -> PortfolioResult:
    orb, risk = cfg.orb, cfg.risk
    res = PortfolioResult(scenario=scenario.name)
    by_session: dict[date, list[SymbolDay]] = defaultdict(list)
    for d in days:
        by_session[d.session].append(d)
    equity = start_equity
    for session in sorted(sessions):
        sod, cash = equity, equity  # cash_t1: everything is flat and settled at the open
        realized = 0.0
        open_pos: list[_Open] = []
        entered: set[str] = set()
        entries_today = 0
        blocked = False
        cands = sorted(
            (
                (t.decision_at, d.rank, d.symbol, r, t, d)
                for d in by_session.get(session, [])
                for r, t in d.triggers
                if t.passes(orb)
            ),
            key=lambda x: (x[0], x[1]),
        )
        res.candidates += len(cands)
        i = 0
        while i < len(cands):
            t0 = cands[i][0]
            group = []
            while i < len(cands) and cands[i][0] == t0:
                group.append(cands[i])
                i += 1
            # Release positions that have exited by t0 (sale proceeds stay unsettled today).
            for p in [p for p in open_pos if p.entry.path.release_at <= t0]:
                realized += p.costed.net_pnl
                open_pos.remove(p)
            unrealized = sum(
                p.shares
                * (
                    (p.entry.day.mark(t0) or p.entry.path.entry_ref) / p.entry.plan.factor
                    - p.costed.entry_fill
                )
                for p in open_pos
            )
            if realized + unrealized <= -risk.daily_loss_limit * sod:
                blocked = True
            if blocked:
                res.skipped["daily_loss_limit"] += len(group)
                continue
            live = [g for g in group if g[2] not in entered]
            res.skipped["already_entered_today"] += len(group) - len(live)
            if (
                not live
                or len(open_pos) >= risk.max_positions
                or entries_today >= risk.max_entries_per_day
            ):
                res.skipped["capacity"] += len(live)
                continue
            got = quotes.get_many(_entry_key(g[4], orb) for g in live)
            for _, _, sym, row, trig, day in live:
                if len(open_pos) >= risk.max_positions or entries_today >= risk.max_entries_per_day:
                    res.skipped["capacity"] += 1
                    continue
                e = _try_enter(day, row, trig, got[_entry_key(trig, orb)], cfg)
                if isinstance(e, Rejection):
                    res.skipped[e.reason] += 1
                    continue
                sizing = (
                    sod,
                    e.plan.risk_per_share_raw,
                    e.plan.est_entry_raw,
                    trig.volume * e.plan.factor,
                )
                if size_position(*sizing, None, risk) < 1:
                    res.skipped["size_below_one_share"] += 1  # sizing rule, not cash
                    continue
                shares = size_position(*sizing, cash, risk)
                if shares < 1:
                    res.skipped["insufficient_settled_cash"] += 1
                    continue
                if gate is not None and (verdict := gate.decide(sym, session)) != PASS:
                    res.skipped[f"research_{verdict}"] += 1
                    continue
                xq = quotes.get_many([_exit_key(day, e.path, orb)])[_exit_key(day, e.path, orb)]
                costed = cost_path(e.plan, e.path, shares, xq, scenario, session)
                if shares * costed.entry_fill > cash:
                    res.skipped["insufficient_settled_cash"] += 1
                    continue
                cash -= shares * costed.entry_fill
                rec = _record("portfolio", e, xq, costed)
                open_pos.append(_Open(e, shares, costed, rec))
                res.trades.append(rec)
                entered.add(sym)
                entries_today += 1
        realized += sum(p.costed.net_pnl for p in open_pos)
        equity = sod + realized
        res.equity.append((session, round(equity, 6)))
    res.skipped = dict(sorted(res.skipped.items()))
    return res


__all__ = ["BAR", "LedgerResult", "PortfolioResult", "collect_days", "run_ledger", "run_portfolio"]
