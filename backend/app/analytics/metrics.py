"""Trade and equity metrics, always in both dollars and R, net of modelled costs.

Deterministic: the bootstrap uses a fixed seed and trades are ordered by exit time.
"""

import random
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date
from statistics import fmean, median, pstdev
from typing import Any

from app.backtest.engine import TradeRecord

BOOTSTRAP_SEED = 20261016
BOOTSTRAP_SAMPLES = 2000


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 6)


def _drawdown(series: Sequence[float]) -> float:
    peak, worst, level = 0.0, 0.0, 0.0
    for x in series:
        level += x
        peak = max(peak, level)
        worst = min(worst, level - peak)
    return -worst


def trade_metrics(trades: Sequence[TradeRecord]) -> dict[str, Any]:
    ts = sorted(trades, key=lambda t: (t.exit_at, t.symbol))
    n = len(ts)
    if n == 0:
        return {"trades": 0}
    r = [t.costed.r_multiple for t in ts]
    net = [t.costed.net_pnl for t in ts]
    gross = [t.costed.gross_pnl for t in ts]
    wins = [x for x in net if x > 0]
    losses = [x for x in net if x < 0]
    risk = [t.costed.risk_usd for t in ts]
    costs = [g - x for g, x in zip(gross, net, strict=True)]
    rng = random.Random(BOOTSTRAP_SEED)  # noqa: S311 - reproducible statistics, not crypto
    boot = sorted(fmean(rng.choices(r, k=n)) for _ in range(BOOTSTRAP_SAMPLES))
    out: dict[str, Any] = {
        "trades": n,
        "win_rate": _r(len(wins) / n),
        "expectancy_r": _r(fmean(r)),
        "expectancy_r_ci95": [
            _r(boot[int(0.025 * BOOTSTRAP_SAMPLES)]),
            _r(boot[int(0.975 * BOOTSTRAP_SAMPLES) - 1]),
        ],
        "median_r": _r(median(r)),
        "std_r": _r(pstdev(r)),
        "total_r": _r(sum(r)),
        "max_drawdown_r": _r(_drawdown(r)),
        "net_pnl_usd": _r(sum(net)),
        "gross_pnl_usd": _r(sum(gross)),
        "avg_net_pnl_usd": _r(fmean(net)),
        "max_drawdown_usd": _r(_drawdown(net)),
        "profit_factor": _r(sum(wins) / -sum(losses)) if losses else None,
        "costs_usd": {
            "spread": _r(sum(t.costed.spread_cost for t in ts)),
            "slippage": _r(sum(t.costed.slippage_cost for t in ts)),
            "sec_fee": _r(sum(t.costed.fee_sec for t in ts)),
            "finra_taf": _r(sum(t.costed.fee_taf for t in ts)),
            "total": _r(sum(costs)),
        },
        "avg_cost_r": _r(fmean(c / k for c, k in zip(costs, risk, strict=True))),
        "avg_risk_usd": _r(fmean(risk)),
        "avg_held_bars": _r(fmean(t.held_bars for t in ts)),
        "exit_reasons": dict(sorted(Counter(t.exit_reason for t in ts).items())),
        "cost_fallback_share": _r(sum(t.costed.cost_fallback for t in ts) / n),
    }
    by_year: dict[int, list[TradeRecord]] = defaultdict(list)
    for t in ts:
        by_year[t.session.year].append(t)
    out["by_year"] = {
        str(y): {
            "trades": len(v),
            "expectancy_r": _r(fmean(t.costed.r_multiple for t in v)),
            "net_pnl_usd": _r(sum(t.costed.net_pnl for t in v)),
        }
        for y, v in sorted(by_year.items())
    }
    return out


def equity_metrics(curve: Sequence[tuple[date, float]], start_equity: float) -> dict[str, Any]:
    if not curve:
        return {"sessions": 0}
    peak, worst_usd, worst_pct = start_equity, 0.0, 0.0
    for _, eq in curve:
        peak = max(peak, eq)
        worst_usd = min(worst_usd, eq - peak)
        worst_pct = min(worst_pct, (eq - peak) / peak)
    end = curve[-1][1]
    return {
        "sessions": len(curve),
        "start_equity": _r(start_equity),
        "end_equity": _r(end),
        "net_return_pct": _r((end - start_equity) / start_equity),
        "max_drawdown_usd": _r(-worst_usd),
        "max_drawdown_pct": _r(-worst_pct),
    }
