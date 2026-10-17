"""Date-versioned regulatory fees and cost-scenario accounting."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from app.backtest.config import DEFAULT_COST_SCENARIOS, BacktestConfig, CostScenario
from app.backtest.costs import cost_path
from app.backtest.fees import FeeScheduleError, sell_fees
from app.backtest.fill_model import Path
from app.strategies.orb import EntryPlan, QuoteView, Trigger


@pytest.mark.parametrize(
    "day, notional, shares, sec, taf",
    [
        (date(2024, 10, 16), "100000", 1000, "2.78", "0.17"),  # $27.80/M; 1000 x 0.000166
        (date(2025, 5, 13), "100000", 1000, "2.78", "0.17"),  # last day at $27.80
        (date(2025, 5, 14), "100000", 1000, "0.00", "0.17"),  # SEC $0.00 from 2025-05-14
        (date(2026, 1, 2), "100000", 1000, "0.00", "0.20"),  # TAF $0.000195 from 2026
        (date(2026, 4, 3), "100000", 1000, "0.00", "0.20"),
        (date(2026, 4, 4), "100000", 1000, "2.06", "0.20"),  # SEC $20.60 from 2026-04-04
        (date(2025, 3, 3), "10", 1, "0.01", "0.01"),  # rounded up to the cent
        (date(2025, 3, 3), "1000000", 60_000, "27.80", "8.30"),  # TAF capped at $8.30
        (date(2026, 3, 3), "1000000", 60_000, "0.00", "9.79"),  # 2026 cap $9.79
        (date(2026, 10, 1), "100000", 1000, "2.06", "0.00"),  # FINRA TAF holiday
    ],
)
def test_fees_follow_the_trade_date(
    day: date, notional: str, shares: int, sec: str, taf: str
) -> None:
    f = sell_fees(day, shares, Decimal(notional))
    assert (f.sec, f.taf) == (Decimal(sec), Decimal(taf))


def test_dates_outside_the_verified_schedule_raise() -> None:
    with pytest.raises(FeeScheduleError):
        sell_fees(date(2024, 5, 21), 100, Decimal(1000))
    with pytest.raises(FeeScheduleError):
        sell_fees(date(2027, 1, 4), 100, Decimal(1000))


def test_fee_schedule_and_scenarios_are_part_of_the_config_hash() -> None:
    base = BacktestConfig()
    assert len(base.config_hash) == 64 and base.config_hash == BacktestConfig().config_hash
    worse = BacktestConfig(
        cost_scenarios=(
            *DEFAULT_COST_SCENARIOS[:2],
            DEFAULT_COST_SCENARIOS[2].model_copy(update={"stop_slippage_bps": 30}),
        )
    )
    assert worse.config_hash != base.config_hash
    with pytest.raises(ValueError, match="required"):
        BacktestConfig(cost_scenarios=DEFAULT_COST_SCENARIOS[1:])


T0 = datetime(2025, 3, 12, 14, 0, tzinfo=UTC)


def plan(spread_pct: float = 0.001, factor: float = 1.0) -> EntryPlan:
    t = Trigger(
        "XYZ",
        date(2025, 3, 12),
        T0 - timedelta(minutes=5),
        T0,
        50.0,
        50.5,
        10_000,
        50.2,
        49.0,
        0.006,
        2000.0,
        5.0,
    )
    return EntryPlan(
        t,
        factor,
        QuoteView(T0, 50.475, 50.525),
        spread_pct,
        50.55,
        48.99,
        48.99 * factor,
        50.525,
        50.525 - 48.99,
    )


def path(reason: str, exit_ref: float, entry_ref: float = 50.6) -> Path:
    return Path(
        1, T0, entry_ref, 10, T0 + timedelta(hours=1), reason, exit_ref, T0 + timedelta(hours=1)
    )


SC = {s.name: s for s in DEFAULT_COST_SCENARIOS}


def test_costing_by_hand() -> None:
    xq = QuoteView(T0, 51.99, 52.01)  # exit spread 0.0384615%
    c = cost_path(plan(), path("eod", 52.0), 4, xq, SC["baseline"], date(2025, 3, 12))
    entry_fill = 50.6 * (1 + 0.0005 + 0.0005)  # 5 bps slippage + half of 0.1% spread
    exit_hs = (0.02 / 52.0) / 2
    exit_fill = 52.0 * (1 - 0.0005 - exit_hs)
    assert c.entry_fill == pytest.approx(entry_fill)
    assert c.exit_fill == pytest.approx(exit_fill)
    assert (c.fee_sec, c.fee_taf) == (0.01, 0.01)  # $207.83 x $27.80/M -> 0.0058 -> 0.01
    assert c.net_pnl == pytest.approx(4 * (exit_fill - entry_fill) - 0.02)
    assert c.gross_pnl - c.spread_cost - c.slippage_cost - 0.02 == pytest.approx(c.net_pnl)
    assert c.risk_usd == pytest.approx(4 * (50.525 - 48.99))
    assert c.r_multiple == pytest.approx(c.net_pnl / c.risk_usd)
    assert not c.cost_fallback


def test_stop_exits_use_stop_slippage_and_missing_quote_uses_fallback() -> None:
    normal = cost_path(plan(), path("eod", 49.5), 4, None, SC["baseline"], date(2025, 3, 12))
    stop = cost_path(plan(), path("stop", 49.5), 4, None, SC["baseline"], date(2025, 3, 12))
    assert normal.cost_fallback and normal.exit_spread_pct == 0.003
    assert stop.exit_fill < normal.exit_fill  # 10 bps vs 5 bps
    assert stop.slippage_cost == pytest.approx(4 * (0.0005 * 50.6 + 0.0010 * 49.5))


def test_scenarios_are_ordered_and_raw_prices_are_used() -> None:
    nets = [
        cost_path(plan(), path("eod", 52.0), 4, None, SC[n], date(2025, 3, 12)).net_pnl
        for n in ("optimistic", "baseline", "conservative")
    ]
    assert nets[0] > nets[1] > nets[2]
    # factor 0.1: bars are raw / 10; execution and accounting are in real dollars
    adj = cost_path(
        plan(factor=0.1),
        path("eod", 5.2, entry_ref=5.06),
        4,
        None,
        SC["baseline"],
        date(2025, 3, 12),
    )
    raw = cost_path(plan(), path("eod", 52.0), 4, None, SC["baseline"], date(2025, 3, 12))
    assert (adj.entry_raw, adj.exit_raw) == (pytest.approx(50.6), pytest.approx(52.0))
    assert adj.net_pnl == pytest.approx(raw.net_pnl)
    with pytest.raises(ValueError):
        cost_path(plan(), path("eod", 52.0), 0, None, SC["baseline"], date(2025, 3, 12))
    assert isinstance(SC["conservative"], CostScenario)
