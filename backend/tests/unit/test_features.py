"""features-v1 and features-test-v1: point-in-time safety, sector map, novelty, statistics."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from app.core.calendar import ET
from app.domain.market import Bar
from app.features.compute import (
    FeatureEngine,
    PointInTimeError,
    _Filing,
    _News,
    assert_point_in_time,
    cosine_tfidf,
)
from app.features.screen import (
    FAMILY,
    HYPOTHESES,
    Frame,
    block_bootstrap_diff,
    filter_view,
    holm,
    terciles,
)
from app.features.sectors import FALLBACK, sector_for_sic
from app.features.signals import Signal
from app.market_data.parquet_store import ParquetBarStore
from tests.m3_fixtures import CAL, access_for, sessions, synth_market, write_store

FIRST, LAST = date(2025, 1, 2), date(2025, 3, 31)
DAYS = sessions(FIRST, LAST)
SYMS = ["AAA", "BBB"]


def _signal(sym: str, day: date, decision_at: datetime) -> Signal:
    return Signal(
        symbol=sym, session=day, fold=1, decision_at=decision_at, entry_quote_ts=decision_at,
        entry_bid=99.9, entry_ask=100.0, stop_raw=98.0, factor=1.0, shares=3,
        exit_reason="eod", held_bars=10, risk_usd=6.0, gross_r=0.2, net_r=0.05,
    )  # fmt: skip


def _engine(tmp: Path, market: dict[str, list[Bar]]) -> FeatureEngine:
    store = write_store(tmp, market)
    return FeatureEngine(CAL, access_for(store), None, None, {"AAA": ("XLK", 3571)}, {"AAA": 1})  # type: ignore[arg-type]


def _decision(day: date, minutes: int) -> datetime:
    s = CAL.session(day)
    assert s is not None
    return s.open_utc + timedelta(minutes=minutes)


def test_features_are_point_in_time_and_future_mutation_cannot_change_them(tmp_path: Path) -> None:
    market = synth_market([*SYMS, "SPY", "XLK"], DAYS)
    day = DAYS[25]
    t = _decision(day, 45)  # the bar 10:10..10:15 ET closes at T
    sig = _signal("AAA", day, t)
    news = {
        "AAA": [
            _News(
                1,
                t - timedelta(hours=3),
                t - timedelta(hours=3),
                "AAA wins a large contract",
                ("AAA",),
            ),
            _News(
                2,
                t - timedelta(seconds=30),
                t - timedelta(seconds=30),
                "AAA inside the buffer",
                ("AAA",),
            ),
            _News(
                3, t - timedelta(hours=5), t + timedelta(hours=1), "AAA edited after T", ("AAA",)
            ),
            _News(
                4,
                t - timedelta(days=10),
                t - timedelta(days=10),
                "AAA wins a large contract again",
                ("AAA",),
            ),
            _News(
                5,
                t - timedelta(hours=2),
                t - timedelta(hours=2),
                "roundup",
                ("AAA", "B", "C", "D", "E"),
            ),
        ]
    }
    filings = {
        "AAA": [
            _Filing("8-K", "2.02,9.01", t - timedelta(hours=20)),
            _Filing("8-K", "7.01", t + timedelta(minutes=1)),
        ]
    }
    eng = _engine(tmp_path / "a", market)
    eng.prepare([sig], news=news, filings=filings)
    row = eng.compute(sig)
    assert row.max_source_ts <= t
    assert row.news_fresh and row.news_count == 1  # buffer, edited-after and roundup excluded
    assert row.novelty_sim is not None and row.novelty_new is False  # near-duplicate of item 4
    assert row.results_8k_24h is True and row.material_filing_24h is True
    assert row.open_rvol is not None and row.gap_pct is not None and row.gap_atr is not None
    assert row.spy_ret is not None and row.rel_strength is not None and row.benchmark == "XLK"
    assert row.cost_to_risk_r > 0 and row.minutes_since_open == 45
    assert_point_in_time([row])

    # Future mutation: change every bar after T (and the rest of the month). Features must not move.
    mutated = {
        s: [
            b
            if b.start < t
            else b.model_copy(
                update={
                    "open": b.open * 3,
                    "close": b.close * 3,
                    "high": b.high * 3,
                    "low": b.low * 3,
                    "volume": b.volume * 9,
                }
            )
            for b in bars
        ]
        for s, bars in market.items()
    }
    eng2 = _engine(tmp_path / "b", mutated)
    eng2.prepare([sig], news=news, filings=filings)
    row2 = eng2.compute(sig)
    assert row2.as_dict() == row.as_dict()

    # A decision time that is not a bar close is refused.
    with pytest.raises(PointInTimeError):
        eng.compute(_signal("AAA", day, t + timedelta(minutes=2)))


def test_sector_map_rules() -> None:
    assert sector_for_sic(3674) == "SMH" and sector_for_sic(3571) == "XLK"
    assert sector_for_sic(6798) == "XLRE" and sector_for_sic(6021) == "XLF"
    assert sector_for_sic(5331) == "XLP" and sector_for_sic(5961) == "XLY"
    assert sector_for_sic(2834) == "XLV" and sector_for_sic(2860) == "XLB"
    assert sector_for_sic(None) == FALLBACK and sector_for_sic(9999) == FALLBACK


def test_novelty_similarity() -> None:
    prior = ["Acme raises full-year guidance after strong quarter", "Analyst upgrades Acme"]
    assert cosine_tfidf("Acme raises full-year guidance after strong quarter", prior) > 0.9
    assert cosine_tfidf("Regulator opens probe into Acme battery fires", prior) < 0.5
    assert cosine_tfidf("anything", []) == 0.0


def test_statistics_helpers_behave() -> None:
    rng = np.random.default_rng(0)
    n = 4000
    sess = np.repeat(np.arange(80), 50)
    fav = np.tile(np.array([True] * 25 + [False] * 25), 80)
    r = rng.normal(0.0, 0.7, n) + np.where(fav, 0.3, 0.0)
    res = block_bootstrap_diff(r, sess, fav, ~fav, rng)
    assert 0.2 < res["diff"] < 0.4 and res["p_one_sided"] < 0.01
    assert res["ci95"][0] < res["diff"] < res["ci95"][1]
    null = block_bootstrap_diff(rng.normal(0, 0.7, n), sess, fav, ~fav, rng)
    assert null["ci95"][0] < 0 < null["ci95"][1]
    fv = filter_view(r, sess, fav, rng)
    assert fv["retention"] == 0.5 and fv["p_vs_matched_random"] < 0.01
    assert holm({"a": 0.01, "b": 0.04, "c": 0.5}) == {"a": 0.03, "b": 0.08, "c": 0.5}
    lo, hi = terciles([float(i) for i in range(1, 91)])
    assert 30 <= lo <= 31 and 60 <= hi <= 61
    assert set(FAMILY) <= set(HYPOTHESES) and "H7" not in FAMILY
    f = Frame(
        [{"session": date(2025, 1, 2), "net_r": 1.0}, {"session": date(2025, 1, 3), "net_r": -1.0}]
    )
    assert list(f.sessions()) == [0, 1] and list(f.r("net_r")) == [1.0, -1.0]


def test_premarket_store_is_separate(tmp_path: Path) -> None:
    from app.features.extended import ext_root, premarket_window

    root = ext_root(tmp_path)
    assert "research" in root.parts and root != tmp_path
    start, end = premarket_window(date(2025, 3, 4))
    assert start.astimezone(ET).hour == 4 and end.astimezone(ET).hour == 9
    assert start.tzinfo == UTC and ParquetBarStore(root).coverage() == []


def test_delayed_path_enters_one_bar_later_and_respects_the_limit() -> None:
    from app.backtest.config import BacktestConfig
    from app.backtest.fill_model import BAR, SymbolDay
    from app.features.latency import _delayed_path
    from app.strategies.config import OrbConfig
    from app.strategies.orb import EntryPlan, QuoteView, Rejection, Trigger, session_rules

    day = date(2025, 2, 10)
    s = CAL.session(day)
    assert s is not None
    rules = session_rules(s, OrbConfig())
    n = 78
    starts = [s.open_utc + i * BAR for i in range(n)]
    o = [100.0] * n
    h = [101.0] * n
    low = [99.5] * n
    c = [100.5] * n
    k = 4  # trigger bar; canonical entry at row 5, delayed entry at row 6
    o[5], o[6] = 100.6, 100.4
    low[20] = 90.0  # the stop is hit on row 20
    sd = SymbolDay("AAA", 1, day, rules, starts, o, h, low, c, [10_000] * n, [0.5] * n)
    t = Trigger(
        "AAA",
        day,
        starts[k],
        starts[k] + BAR,
        100.0,
        100.5,
        20_000,
        100.2,
        99.0,
        0.003,
        10_000.0,
        2.0,
    )
    plan = EntryPlan(
        t, 1.0, QuoteView(t.decision_at, 100.4, 100.5), 0.001, 100.6005, 98.99, 98.99, 100.5, 1.51
    )
    p = _delayed_path(sd, plan, k, BacktestConfig())
    assert not isinstance(p, Rejection)
    assert p.entry_row == 6 and p.entry_at == starts[6] and p.entry_ref == 100.4
    assert p.exit_row == 20 and p.exit_reason == "stop"
    o[6] = 100.7  # above the limit: the delayed order would not fill
    assert isinstance(_delayed_path(sd, plan, k, BacktestConfig()), Rejection)


def test_power_report_shapes_and_monotone_mde() -> None:
    from app.features.power import power_report

    rng = np.random.default_rng(3)
    days = [date(2025, 1, 2) + timedelta(days=i) for i in range(60)]
    sessions_, r = [], []
    for d in days:
        shock = rng.normal(0, 0.2)
        for _ in range(40):
            sessions_.append(d)
            r.append(float(rng.normal(-0.1 + shock, 0.65)))
    rep = power_report(r, sessions_, 0.88, draws=200)
    assert rep["observed"]["signals"] == 2400 and rep["observed"]["icc_session"] > 0
    mdes = [d["mde_kept_vs_vetoed_r"] for d in rep["designs"] if d["signals_per_session"] == 25]
    assert mdes == sorted(mdes, reverse=True) and all(m > 0 for m in mdes)
