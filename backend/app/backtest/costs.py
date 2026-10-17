"""Price a simulated path under one cost scenario, in raw (as-traded) dollars.

entry fill = next open * (1 + entry slippage + m * half-spread at decision)
exit fill  = exit reference * (1 - exit or stop slippage - m * half-spread at exit)
fees       = SEC Section 31 + FINRA TAF in force on the trade date (sell side only)
R          = net P&L / (shares * (ask at decision - initial stop))

Half-spreads are relative (spread / mid), so raw quotes apply to split-adjusted bars. A missing
exit quote uses the scenario's conservative fallback spread and is flagged.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.backtest.config import CostScenario
from app.backtest.fees import sell_fees
from app.backtest.fill_model import Path
from app.strategies.orb import EntryPlan, QuoteView


@dataclass(frozen=True, slots=True)
class Costed:
    scenario: str
    shares: int
    entry_raw: float
    exit_raw: float
    entry_fill: float
    exit_fill: float
    exit_spread_pct: float
    cost_fallback: bool
    gross_pnl: float
    spread_cost: float
    slippage_cost: float
    fee_sec: float
    fee_taf: float
    net_pnl: float
    risk_usd: float
    r_multiple: float


def spread_pct(q: QuoteView | None) -> float | None:
    if q is None or q.bid <= 0 or q.ask < q.bid:
        return None
    return (q.ask - q.bid) / ((q.ask + q.bid) / 2)


def cost_path(
    plan: EntryPlan,
    path: Path,
    shares: int,
    exit_quote: QuoteView | None,
    scenario: CostScenario,
    session: date,
) -> Costed:
    if shares < 1:
        raise ValueError("a costed trade needs at least one share")
    f = plan.factor
    entry_raw, exit_raw = path.entry_ref / f, path.exit_ref / f
    hs_entry = plan.spread_pct / 2
    sp = spread_pct(exit_quote)
    fallback = sp is None
    hs_exit = (scenario.fallback_spread_pct if sp is None else sp) / 2
    m = scenario.spread_multiplier
    slip_e = scenario.entry_slippage_bps / 10_000
    slip_x = (
        scenario.stop_slippage_bps if path.exit_reason == "stop" else scenario.exit_slippage_bps
    ) / 10_000
    entry_fill = entry_raw * (1 + slip_e + m * hs_entry)
    exit_fill = exit_raw * (1 - slip_x - m * hs_exit)
    fees = sell_fees(session, shares, Decimal(str(round(shares * exit_fill, 6))))
    net = shares * (exit_fill - entry_fill) - float(fees.total)
    risk = shares * plan.risk_per_share_raw
    return Costed(
        scenario=scenario.name,
        shares=shares,
        entry_raw=entry_raw,
        exit_raw=exit_raw,
        entry_fill=entry_fill,
        exit_fill=exit_fill,
        exit_spread_pct=hs_exit * 2,
        cost_fallback=fallback,
        gross_pnl=shares * (exit_raw - entry_raw),
        spread_cost=shares * m * (hs_entry * entry_raw + hs_exit * exit_raw),
        slippage_cost=shares * (slip_e * entry_raw + slip_x * exit_raw),
        fee_sec=float(fees.sec),
        fee_taf=float(fees.taf),
        net_pnl=net,
        risk_usd=risk,
        r_multiple=net / risk,
    )
