"""Stocks in Play selection (orb-sip-v1): deterministic ranking, point-in-time volumes, the
gate as an exact subset of Strategy A, and the study's statistics."""

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from app.backtest.config import BacktestConfig
from app.backtest.engine import collect_days, run_ledger
from app.domain.market import Bar
from app.experiments.sip import (
    PRIMARY,
    SENSITIVITY,
    Row,
    _block_diff,
    build_volumes,
    contrasts,
    holm,
    selection_table,
)
from app.strategies.research_gate import PASS, REJECT, StaticGate
from app.strategies.selection import SelectionConfig, rank_in_play, select_in_play
from tests.m3_fixtures import CAL, FakeQuotes, access_for, sessions, synth_market, write_store

FIRST, LAST = date(2025, 1, 2), date(2025, 3, 31)
DAYS = sessions(FIRST, LAST)
SYMS = ["AAA", "BBB", "CCC"]


def test_ranking_is_deterministic_and_respects_min_rvol_and_top_n() -> None:
    cfg = SelectionConfig(top_n=2, min_rvol=1.0)
    rvols = {"A": 3.0, "B": 1.5, "C": 1.5, "D": 0.9, "E": None}
    assert rank_in_play(rvols, cfg) == {"A": 1, "B": 2, "C": 3, "D": None, "E": None}
    assert select_in_play(rvols, cfg) == {"A", "B"}  # tie broken by symbol, D below min, E unknown
    assert PRIMARY.top_n == 20 and PRIMARY.lookback_sessions == 14 and PRIMARY.min_rvol == 1.0
    assert PRIMARY.method == "open_rvol_1bar" and PRIMARY.config_hash != SENSITIVITY[0].config_hash
    assert {c.config_hash for c in SENSITIVITY} and all(
        c.config_hash != PRIMARY.config_hash for c in SENSITIVITY
    )


def _volumes(tmp: Path, market: dict[str, list[Bar]]):  # type: ignore[no-untyped-def]
    store = write_store(tmp, market)
    return build_volumes(access_for(store), CAL, SYMS, DAYS[20], LAST, 14)


def test_selection_is_point_in_time(tmp_path: Path) -> None:
    market = synth_market(SYMS, DAYS)
    day = DAYS[30]
    s = CAL.session(day)
    assert s is not None
    rows = selection_table(_volumes(tmp_path / "a", market), CAL, [day], PRIMARY)
    assert {r.symbol for r in rows} == set(SYMS)
    assert all(r.max_source_ts == s.open_utc + timedelta(minutes=5) for r in rows)
    assert all(r.rvol is not None and r.lookback_mean is not None for r in rows)
    # Mutating every bar after 09:35 ET of that day (and all later days) changes nothing.
    cut = s.open_utc + timedelta(minutes=5)
    mutated = {
        sym: [
            b
            if b.start < cut
            else b.model_copy(
                update={
                    "volume": b.volume * 7,
                    "open": b.open * 2,
                    "high": b.high * 2,
                    "low": b.low * 2,
                    "close": b.close * 2,
                }
            )
            for b in bars
        ]
        for sym, bars in market.items()
    }
    rows2 = selection_table(_volumes(tmp_path / "b", mutated), CAL, [day], PRIMARY)
    assert [(r.symbol, r.rvol, r.rank, r.selected) for r in rows] == [
        (r.symbol, r.rvol, r.rank, r.selected) for r in rows2
    ]
    # The 09:30 bar of the decision day itself is used (it is complete at 09:35).
    boosted = {
        sym: [
            b.model_copy(update={"volume": b.volume * 50})
            if (sym == "CCC" and b.start == s.open_utc)
            else b
            for b in bars
        ]
        for sym, bars in market.items()
    }
    rows3 = selection_table(_volumes(tmp_path / "c", boosted), CAL, [day], SelectionConfig(top_n=1))
    assert [r.symbol for r in rows3 if r.selected] == ["CCC"]


def test_selection_gate_yields_an_exact_subset_of_strategy_a(tmp_path: Path) -> None:
    market = synth_market(SYMS, DAYS)
    store = write_store(tmp_path, market)
    access = access_for(store)
    cfg = BacktestConfig()
    days = collect_days(SYMS, access, cfg.orb, CAL, FIRST, LAST)
    a = run_ledger(days, cfg, FakeQuotes(market))
    rows = selection_table(
        build_volumes(access, CAL, SYMS, FIRST, LAST, 14),
        CAL,
        DAYS,
        # Synthetic volume is constant (rvol == 1), so the threshold is lifted to test the
        # subset property itself.
        SelectionConfig(top_n=1, min_rvol=0.0),
    )
    decisions = {(r.symbol, r.session): (PASS if r.selected else REJECT) for r in rows}
    s1 = run_ledger(days, cfg, FakeQuotes(market), gate=StaticGate(decisions))
    a_keys = {(t.symbol, t.session): t.flat() for t in a.trades["baseline"]}
    s1_keys = {(t.symbol, t.session): t.flat() for t in s1.trades["baseline"]}
    assert s1_keys and set(s1_keys) <= set(a_keys)
    assert all(s1_keys[k] == a_keys[k] for k in s1_keys)  # identical trades where kept
    assert all(decisions[k] == PASS for k in s1_keys)
    assert sum(decisions[k] == PASS for k in a_keys) == len(s1_keys)


def test_contrasts_and_holm_on_synthetic_data() -> None:
    rng = np.random.default_rng(5)
    rows, keep = [], []
    for i in range(120):
        d = date(2025, 4, 1) + timedelta(days=i)
        for j in range(30):
            sel = j < 8
            r = float(rng.normal(0.3 if sel else -0.1, 0.6))
            rows.append(Row(f"S{j}", d, 1 if i < 60 else 4, r, r - 0.1))
            keep.append(sel)
    keep_arr = np.array(keep)
    liq = rng.random(len(rows))
    res = contrasts(rows, keep_arr, liq, "net_r", 1)
    assert res["retention"] == pytest.approx(8 / 30, abs=1e-4)  # stored at 5 dp
    assert (
        res["C1_kept_vs_vetoed"]["diff"] > 0.3 and res["C1_kept_vs_vetoed"]["p_one_sided"] < 0.001
    )
    assert res["C2_vs_random_matched"]["p_one_sided"] < 0.001
    assert res["C3_vs_liquidity_matched"]["p_one_sided"] < 0.001
    null = _block_diff(
        rng.normal(0, 1, 600),
        np.repeat(np.arange(20), 30),
        np.tile([True] * 15 + [False] * 15, 20),
        np.tile([False] * 15 + [True] * 15, 20),
        rng,
    )
    assert null["ci95"][0] < 0 < null["ci95"][1]
    assert holm({"C1": 0.01, "C2": 0.02, "C3": 0.5}) == {"C1": 0.03, "C2": 0.04, "C3": 0.5}
