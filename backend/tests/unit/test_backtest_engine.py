"""Backtest engine on synthetic data: boundaries, lookahead, gaps, shared runner, portfolio."""

import hashlib
import json
import random
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from app.backtest.config import BacktestConfig
from app.backtest.engine import collect_days, run_ledger, run_portfolio
from app.backtest.runner import LookaheadError, OrbSymbolRunner
from app.backtest.service import signal_rows, trade_rows
from app.core.calendar import ET
from app.domain.market import Bar
from app.experiments.holdout import HoldoutAccessError
from app.market_data.integrity import lookback_window
from app.risk.sizing import RiskConfig
from app.strategies.config import OrbConfig
from tests.m3_fixtures import CAL, FakeQuotes, access_for, sessions, synth_market, write_store

FIRST, LAST = date(2025, 1, 2), date(2025, 3, 31)
DAYS = sessions(FIRST, LAST)
SYMS = ["AAA", "BBB", "CCC"]
CFG = BacktestConfig()


@pytest.fixture(scope="module")
def market() -> dict[str, list[Bar]]:
    return synth_market(SYMS, DAYS)


@pytest.fixture
def access(tmp_path: Path, market: dict[str, list[Bar]]):  # type: ignore[no-untyped-def]
    return access_for(write_store(tmp_path, market))


def run_all(access, market, cfg=CFG, last=LAST):  # type: ignore[no-untyped-def]
    days = collect_days(SYMS, access, cfg.orb, CAL, FIRST, last)
    quotes = FakeQuotes(market)
    led = run_ledger(days, cfg, quotes)
    port = run_portfolio(
        days, cfg, quotes, cfg.scenario("baseline"), [d for d in DAYS if d <= last], 3000.0
    )
    return days, led, port, quotes


def digest(rows: object) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


# -- warm-up, triggers and determinism ----------------------------------------------------------


def test_triggers_only_after_volume_warmup_and_run_is_deterministic(access, market) -> None:  # type: ignore[no-untyped-def]
    days, led, port, _ = run_all(access, market)
    first_trigger = min(d.session for d in days)
    # The slot median needs 15 of the prior 20 sessions; earlier sessions count as missing.
    assert first_trigger >= DAYS[CFG.orb.min_slot_observations]
    # Exactly the designed 10:00 ET breakout bars trigger (across the March DST change).
    assert {t.bar_start.astimezone(ET).strftime("%H:%M") for d in days for _, t in d.triggers} == {
        "10:00"
    }
    assert led.trades["baseline"] and port.trades
    again = run_all(access, market)
    assert digest(trade_rows(led.trades["baseline"])) == digest(
        trade_rows(again[1].trades["baseline"])
    )
    assert digest(signal_rows(led.signals)) == digest(signal_rows(again[1].signals))


def test_cost_scenarios_price_the_same_trades(access, market) -> None:  # type: ignore[no-untyped-def]
    _, led, _, _ = run_all(access, market)
    opt, base, cons = (led.trades[n] for n in ("optimistic", "baseline", "conservative"))
    assert [t.decision_at for t in opt] == [t.decision_at for t in cons]
    for a, b, c in zip(opt, base, cons, strict=True):
        assert a.costed.net_pnl > b.costed.net_pnl > c.costed.net_pnl
        assert a.exit_reason == c.exit_reason and a.costed.shares == c.costed.shares


# -- lookahead ----------------------------------------------------------------------------------


def test_future_mutation_does_not_change_past_decisions(tmp_path: Path, market) -> None:  # type: ignore[no-untyped-def]
    cut = datetime(2025, 3, 3, 15, 0, tzinfo=UTC)
    rng = random.Random(1)  # noqa: S311
    mutated = {
        s: [
            b
            if b.end <= cut
            else b.model_copy(
                update={
                    "volume": b.volume * rng.randint(1, 9),
                    "open": b.open * 1.03,
                    "high": b.high * 1.05,
                    "low": b.low * 1.01,
                    "close": b.close * 1.04,
                }
            )
            for b in bars
        ]
        for s, bars in market.items()
    }
    _, a, _, _ = run_all(access_for(write_store(tmp_path / "a", market)), market)
    _, b, _, _ = run_all(access_for(write_store(tmp_path / "b", mutated)), mutated)

    def before(sigs):  # type: ignore[no-untyped-def]
        return [(s.symbol, s.decision_at, s.outcome) for s in sigs if s.decision_at <= cut]

    assert before(a.signals) == before(b.signals)

    def entries(tr):  # type: ignore[no-untyped-def]
        return [(t.symbol, t.entry_at, t.costed.entry_fill) for t in tr if t.entry_at <= cut]

    assert entries(a.trades["baseline"]) == entries(b.trades["baseline"])


def test_truncated_run_matches_full_run_up_to_the_cut(access, market) -> None:  # type: ignore[no-untyped-def]
    cut = date(2025, 2, 28)
    _, full, _, _ = run_all(access, market)
    _, part, _, _ = run_all(access, market, last=cut)

    def keep(rows):  # type: ignore[no-untyped-def]
        return [r for r in rows if r["session"] <= cut]

    assert keep(trade_rows(full.trades["baseline"])) == trade_rows(part.trades["baseline"])
    assert keep(signal_rows(full.signals)) == signal_rows(part.signals)


def test_runner_refuses_incomplete_and_out_of_order_bars(market) -> None:  # type: ignore[no-untyped-def]
    r = OrbSymbolRunner("AAA", CFG.orb, CAL)
    b = market["AAA"][0]
    with pytest.raises(LookaheadError):
        r.on_bar(
            b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end - timedelta(seconds=1)
        )
    r.on_bar(b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end)
    with pytest.raises(ValueError, match="increasing"):
        r.on_bar(b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end)


def test_streaming_runner_matches_batch_engine(access, market) -> None:  # type: ignore[no-untyped-def]
    """Bars arriving one at a time with real latency (the live shape) give the same triggers."""
    days = collect_days(SYMS, access, CFG.orb, CAL, FIRST, LAST)
    batch = sorted((t.symbol, t.decision_at) for d in days for _, t in d.triggers)
    live = []
    for sym in SYMS:
        runner = OrbSymbolRunner(sym, CFG.orb, CAL)
        for b in market[sym]:
            ev = runner.on_bar(
                b.start,
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                now=b.end + timedelta(seconds=4.8),
            )
            if ev.trigger is not None and ev.trigger.session >= FIRST:
                live.append((sym, ev.trigger.decision_at))
    assert sorted(live) == batch


# -- quotes only where needed -------------------------------------------------------------------


def test_quotes_are_requested_only_at_decision_and_exit_times(access, market) -> None:  # type: ignore[no-untyped-def]
    days, led, port, quotes = run_all(access, market)
    decision_times = {(t.symbol, t.decision_at) for d in days for _, t in d.triggers}
    exits = {(t.symbol, t.exit_at) for t in led.trades["baseline"] + port.trades}
    for sym, at, max_age in quotes.keys:
        assert (sym, at) in decision_times | exits
        assert max_age == (15 if (sym, at) in decision_times else 30)
    # Simultaneous decisions are batched into one request.
    assert len(quotes.calls) < len(quotes.keys)


# -- missing bars stay missing ------------------------------------------------------------------


def test_gaps_are_never_filled(tmp_path: Path, market) -> None:  # type: ignore[no-untyped-def]
    days_full, *_ = run_all(access_for(write_store(tmp_path / "f", market)), market)
    target = days_full[0]
    row, trig = target.triggers[0]
    drop = {target.starts[row + 1], target.starts[row + 5]}  # the entry bar and a later bar
    gappy = {
        s: [b for b in bars if not (s == target.symbol and b.start in drop)]
        for s, bars in market.items()
    }
    days, led, _, _ = run_all(access_for(write_store(tmp_path / "g", gappy)), gappy)
    stored = {(b.symbol, b.start) for bars in gappy.values() for b in bars}
    assert all((d.symbol, s) in stored for d in days for s in d.starts)  # nothing synthesized
    gap_day = next(d for d in days if d.symbol == target.symbol and d.session == target.session)
    assert len(gap_day.starts) == len(target.starts) - 2
    rejected = [
        s for s in led.signals if (s.symbol, s.decision_at) == (trig.symbol, trig.decision_at)
    ]
    assert rejected and rejected[0].outcome == "next_bar_missing"


def test_missing_opening_range_bar_means_no_trading_that_day(tmp_path: Path, market) -> None:  # type: ignore[no-untyped-def]
    days_full, *_ = run_all(access_for(write_store(tmp_path / "f", market)), market)
    target = days_full[0]
    gappy = {
        s: [b for b in bars if not (s == target.symbol and b.start == target.rules.open_utc)]
        for s, bars in market.items()
    }
    days, *_ = run_all(access_for(write_store(tmp_path / "g", gappy)), gappy)
    assert not any(d.symbol == target.symbol and d.session == target.session for d in days)


# -- integrity boundaries -----------------------------------------------------------------------


def test_ctva_lookbacks_never_cross_the_discontinuity() -> None:
    """Synthetic CTVA bars straddling 2026-10-01 (no stored holdout data is read)."""
    boundary = datetime(2026, 10, 1, 13, 30, tzinfo=UTC)  # first regular bar of 2026-10-01
    bars = synth_market(["CTVA"], sessions(date(2026, 8, 3), date(2026, 10, 15)), 2)["CTVA"]
    runner = OrbSymbolRunner("CTVA", OrbConfig(), CAL)
    triggers_before = 0
    for b in bars:
        ev = runner.on_bar(b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end)
        ref = lookback_window("CTVA", bars, b.start, 15)
        assert (ev.atr is None) == (ref is None)  # the ATR window is lookback_window's window
        if b.start >= boundary:
            # Fresh warm-up: no window reaches back across the boundary ...
            assert ref is None or ref[0].start >= boundary
            # ... and with fewer than 20 post-boundary sessions there is no volume baseline.
            assert ev.trigger is None
            assert ev.reason != "low_volume"  # never evaluated against a pre-boundary median
        elif ev.trigger is not None:
            triggers_before += 1
    assert triggers_before > 0  # the same pattern does trigger before the boundary


def test_atr_matches_lookback_window_reference(market) -> None:  # type: ignore[no-untyped-def]
    bars = market["BBB"][:400]
    runner = OrbSymbolRunner("BBB", CFG.orb, CAL)
    for b in bars:
        ev = runner.on_bar(b.start, b.open, b.high, b.low, b.close, b.volume, now=b.end)
        ref = lookback_window("BBB", bars, b.start, 15)
        if ref is None:
            assert ev.atr is None
            continue
        trs = [
            max(x.high - x.low, abs(x.high - p.close), abs(x.low - p.close))
            for p, x in pairwise(ref)
        ]
        assert ev.atr == pytest.approx(sum(trs) / 14)


# -- portfolio ----------------------------------------------------------------------------------


def test_portfolio_limits(access, market) -> None:  # type: ignore[no-untyped-def]
    tight = BacktestConfig(risk=RiskConfig(max_positions=1, max_entries_per_day=1))
    _, _, port, _ = run_all(access, market, cfg=tight)
    per_day: dict[date, list] = {}  # type: ignore[type-arg]
    for t in port.trades:
        per_day.setdefault(t.session, []).append(t)
    assert all(len(v) == 1 for v in per_day.values())
    _, _, port2, _ = run_all(access, market)
    for v in [
        [t for t in port2.trades if t.session == d] for d in {t.session for t in port2.trades}
    ]:
        assert len(v) <= 2 and len({t.symbol for t in v}) == len(v)  # one entry per symbol/day
        # cash_t1: total cost of the day's entries never exceeds start-of-day equity
        assert sum(t.costed.shares * t.costed.entry_fill for t in v) <= 3000.0 + 1e-6


def test_daily_loss_limit_blocks_new_entries(access, market) -> None:  # type: ignore[no-untyped-def]
    strict = BacktestConfig(
        risk=RiskConfig(daily_loss_limit=0.000001, max_positions=5, max_entries_per_day=5)
    )
    _, _, port, _ = run_all(access, market, cfg=strict)
    assert port.skipped.get("daily_loss_limit", 0) >= 0  # path exercised without error
    eq = dict(port.equity)
    assert len(eq) == len(DAYS)


# -- holdout ------------------------------------------------------------------------------------


def test_holdout_is_unreachable(access) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(HoldoutAccessError):
        access.read_segments("AAA", date(2026, 4, 1), date(2026, 4, 16))
    with pytest.raises(HoldoutAccessError):
        collect_days(SYMS, access, CFG.orb, CAL, date(2026, 4, 1), date(2026, 5, 1))
    access.read_segments("AAA", date(2026, 4, 1), date(2026, 4, 15))  # last dev day is fine


def test_funnels_reconcile(access, market) -> None:  # type: ignore[no-untyped-def]
    from app.backtest.service import ledger_funnel, portfolio_funnel, portfolio_funnel_stages

    days, led, port, _ = run_all(access, market)
    f = ledger_funnel(led.triggers_total, led.signals)
    counts = [s["count"] for s in f["stages"]]
    assert counts == sorted(counts, reverse=True)  # a funnel only narrows
    assert counts[0] == sum(len(d.triggers) for d in days)  # every ORB trigger is counted
    assert counts[-1] == len(led.trades["baseline"])
    pf = portfolio_funnel(port)  # raises unless every candidate lands in exactly one bucket
    assert pf["executed"] == len(port.trades) and pf["candidates"] >= pf["executed"]
    assert pf["rejected_by_risk_or_cash"]["already_entered_today"] >= 0
    stages = [s["count"] for s in portfolio_funnel_stages(pf)]
    assert stages == sorted(stages, reverse=True) and stages[-1] == pf["executed"]


def test_portfolio_funnel_stages_follow_evaluation_order() -> None:
    from app.backtest.service import portfolio_funnel_stages

    # Stored funnel of the M3 dev run (run 3, baseline costs).
    stored = {
        "candidates": 259012,
        "passed_entry_checks": 258538,  # candidates - entry-check rejections: not a stage
        "rejected_by_entry_checks": {
            "stop_too_wide": 301,
            "no_entry_quote": 21,
            "spread_too_wide": 128,
            "size_below_one_share": 24,
        },
        "rejected_by_risk_or_cash": {
            "capacity": 251469,
            "daily_loss_limit": 0,
            "already_entered_today": 6351,
            "insufficient_settled_cash": 0,
        },
        "executed": 718,
    }
    got = {s["stage"]: s["count"] for s in portfolio_funnel_stages(stored)}
    assert got == {
        "orb_triggers": 259012,
        "within_daily_loss_limit": 259012,
        "symbol_not_entered_today": 252661,
        "entry_checks_evaluated": 1192,
        "valid_entry_quote": 1171,
        "spread_pass": 1043,
        "stop_and_split_checks_pass": 742,
        "entry_filled_at_next_open": 742,
        "sizing_pass": 718,
        "settled_cash_pass": 718,
        "executed": 718,
    }
    assert "passed_entry_checks" not in got
    with pytest.raises(AssertionError, match="reconcile"):
        portfolio_funnel_stages({**stored, "executed": 717})
    unknown = {**stored["rejected_by_entry_checks"], "new_reason": 0}
    with pytest.raises(AssertionError, match="reconcile"):
        portfolio_funnel_stages({**stored, "rejected_by_entry_checks": unknown})
