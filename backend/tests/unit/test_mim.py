"""mim-test-v1: protocol window, dated fees, the session table from minute bars (regular
session, early closes, late entry bars), trade arithmetic for both exits and both directions,
the freeze gate, the verdict rules and the analysis on a synthetic store."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from app.core.calendar import ET
from app.experiments.holdout import DEV_START
from app.mim import costs, data, outcomes
from app.mim import protocol as P
from app.mim import sessions as S
from app.shock.bars import SCHEMA as DAILY_SCHEMA
from app.shock.store import ShockStore


def test_protocol_window_and_dated_fees() -> None:
    assert P.END < DEV_START and P.START < P.SCREENING_END < P.END
    p = P.protocol()
    for key in ("signals", "exits", "cost_sets", "fees", "stop_rules", "account_rules", "arms"):
        assert key in p
    assert P.protocol_hash() == P.protocol_hash()
    assert costs.sell_fee_fraction(date(2016, 1, 15), 200.0, 3000.0) == pytest.approx(
        18.40 / 1e6 + 15 * 0.000119 / 3000.0
    )
    assert costs.sell_fee_fraction(date(2016, 3, 1), 200.0, 3000.0) == pytest.approx(
        21.80 / 1e6 + 15 * 0.000119 / 3000.0
    )
    assert costs.sell_fee_fraction(date(2017, 8, 1), 200.0, 3000.0) == pytest.approx(
        23.10 / 1e6 + 15 * 0.000119 / 3000.0
    )
    with pytest.raises(costs.FeeScheduleError):
        costs.sell_fee_fraction(date(2015, 12, 31), 200.0, 3000.0)
    assert data.months(date(2016, 11, 15), date(2017, 2, 1)) == [
        (2016, 11),
        (2016, 12),
        (2017, 1),
        (2017, 2),
    ]


def test_trade_arithmetic_both_directions_and_exits() -> None:
    day = date(2019, 7, 2)
    touch, base = P.COST_SETS["touch"], P.COST_SETS["baseline"]
    g, n, f = outcomes.trade(1, 100.0, 101.0, True, touch, day)
    entry_fill = 100.0 * (1 + 1.5e-4)
    assert g == pytest.approx(0.01)
    assert f == pytest.approx(costs.sell_fee_fraction(day, 101.0, P.NOTIONAL_USD))
    assert n == pytest.approx(101.0 / entry_fill - 1 - f)
    g, n, f = outcomes.trade(-1, 100.0, 99.0, False, base, day)
    entry_fill = 100.0 * (1 - 5.5e-4)
    exit_fill = 99.0 * (1 + 5.5e-4)
    assert g == pytest.approx(0.01)
    assert f == pytest.approx(costs.sell_fee_fraction(day, entry_fill, P.NOTIONAL_USD))
    assert n == pytest.approx(1 - exit_fill / entry_fill - f)
    assert n < g


# -- synthetic store ----------------------------------------------------------------------------


def _minute_rows(
    symbol: str,
    day: date,
    base: float,
    slope: float,
    last_hm: int = 959,
    skip: frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    rows = []
    for hm in [540, *range(570, last_hm + 1), 965]:  # one pre-market and one post-market bar
        if hm in skip:
            continue
        k = hm - 570
        px = base * (1 + slope * k)
        ts = datetime(day.year, day.month, day.day, hm // 60, hm % 60, tzinfo=ET).astimezone(UTC)
        rows.append(
            {
                "symbol": symbol,
                "ts": ts,
                "open": px,
                "high": px * 1.0001,
                "low": px * 0.9999,
                "close": px * 1.00001,
                "volume": 1000.0,
                "trade_count": 5,
                "vwap": px,
            }
        )
    return rows


def _daily_row(symbol: str, day: date, o: float, c: float) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "session": day,
        "open": o,
        "high": max(o, c) * 1.001,
        "low": min(o, c) * 0.999,
        "close": c,
        "volume": 1e6,
        "trade_count": 1,
        "vwap": c,
        "adj": "raw",
    }


def _synthetic_store(tmp_path: Path, days: list[date], skip_1530: date | None = None) -> ShockStore:
    store = ShockStore(tmp_path, "m")
    minutes: list[dict[str, Any]] = []
    daily: list[dict[str, Any]] = []
    prev = {"SPY": 100.0, "QQQ": 200.0}
    for i, day in enumerate(days):
        for sym, slope in (("SPY", 2e-5), ("QQQ", -2e-5)):
            base = prev[sym] * (1 + 0.001 if slope > 0 else 1 - 0.001)
            last_hm = 779 if day == date(2019, 7, 3) else 959  # early close: bars to 12:59
            skip = frozenset({930}) if day == skip_1530 else frozenset()
            minutes += _minute_rows(sym, day, base, slope, last_hm, skip)
            close = base * (1 + slope * (last_hm - 570)) * 1.00005  # auction prints a bit higher
            daily.append(_daily_row(sym, day, base, close))
            prev[sym] = close
        if i == 0:
            continue
    store.write_table(
        "bars/minute/all.parquet", pa.Table.from_pylist(minutes, schema=data.MINUTE_SCHEMA)
    )
    store.write_table("bars/daily.parquet", pa.Table.from_pylist(daily, schema=DAILY_SCHEMA))
    return store


def test_session_table_filters_and_flags(tmp_path: Path) -> None:
    days = [date(2019, 7, 1), date(2019, 7, 2), date(2019, 7, 3), date(2019, 7, 5)]
    store = _synthetic_store(tmp_path, days, skip_1530=date(2019, 7, 5))
    S.build(store)
    rows = {(r["symbol"], r["session"]): r for r in store.read_table(S.REL).to_pylist()}
    first = rows[("SPY", date(2019, 7, 1))]
    assert first["prior_close"] is None and not first["eligible"]
    normal = rows[("SPY", date(2019, 7, 2))]
    assert normal["eligible"] and not normal["early_close"] and not normal["entry_late"]
    assert normal["regular_bars"] == 390 and normal["entry_hm"] == 930
    assert normal["sig_gao"] == pytest.approx(normal["p_0959"] / normal["prior_close"] - 1)
    assert normal["sig_gao"] > 0 and normal["sig_baltussen"] > 0
    assert rows[("QQQ", date(2019, 7, 2))]["sig_gao"] < 0
    early = rows[("SPY", date(2019, 7, 3))]
    assert early["early_close"] and not early["eligible"]
    late = rows[("SPY", date(2019, 7, 5))]
    assert late["eligible"] and late["entry_late"] and late["entry_hm"] == 931
    assert late["half"] == "screening"


def test_freeze_gate_and_trades(tmp_path: Path) -> None:
    days = [date(2019, 7, 1), date(2019, 7, 2), date(2019, 7, 5)]
    store = _synthetic_store(tmp_path, days)
    with pytest.raises(outcomes.FreezeError):
        outcomes.build_trades(store)
    fz = outcomes.freeze(store)
    assert fz["protocol_sha256"] == P.protocol_hash() and fz["store_mismatches"] == []
    with pytest.raises(outcomes.FreezeError):
        outcomes.freeze(store)  # already frozen, and the session table now follows
    outcomes.build_trades(store)
    t = {
        (r["symbol"], r["session"], r["signal"]): r
        for r in store.read_table(outcomes.TRADES_REL).to_pylist()
    }
    long_ = t[("SPY", date(2019, 7, 2), "gao")]
    assert long_["direction"] == 1 and long_["eligible"]
    g, n, _ = outcomes.trade(
        1, long_["entry_open"], long_["auction_close"], True, P.COST_SETS["touch"], date(2019, 7, 2)
    )
    assert long_["gross_moc"] == pytest.approx(g) and long_["net_moc_touch"] == pytest.approx(n)
    assert long_["net_moc_touch"] > long_["net_last_baseline"]
    assert long_["auction_minus_last_bps"] == pytest.approx(0.5, abs=0.2)
    short = t[("QQQ", date(2019, 7, 2), "baltussen")]
    assert short["direction"] == -1 and short["gross_moc"] > 0  # falling path, short wins gross
    assert not t[("SPY", date(2019, 7, 1), "gao")]["eligible"]
    assert t[("SPY", date(2019, 7, 1), "gao")]["direction"] == 0


def test_verdict_rules() -> None:
    good = {"p_holm": 0.01, "net_touch_bps": 2.0, "net_baseline_bps": 0.5, "gross_bps": 6.0}
    weak = {"p_holm": 0.4, "net_touch_bps": 0.5, "net_baseline_bps": -3.0, "gross_bps": 2.0}
    v = outcomes.verdict({"SPY:gao": {"screening": good, "confirmation": good}})
    assert v["verdict"] == "supported" and v["supported_tests"] == ["SPY:gao"]
    assert v["stop_rule_1_gross_below_5bps_everywhere"] is False
    v = outcomes.verdict({"SPY:gao": {"screening": good, "confirmation": weak}})
    assert v["verdict"] == "screen_only" and v["stop_rule_1_gross_below_5bps_everywhere"] is True
    base_neg = {**good, "net_baseline_bps": -0.1}
    v = outcomes.verdict({"SPY:gao": {"screening": good, "confirmation": base_neg}})
    assert v["verdict"] == "both_halves_but_not_net_positive"
    v = outcomes.verdict({"SPY:gao": {"screening": weak, "confirmation": weak}})
    assert v["verdict"] == "not_supported"


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_analyse_and_render_on_a_synthetic_store(tmp_path: Path) -> None:
    days = _weekdays(date(2019, 3, 4), 30) + _weekdays(date(2021, 3, 1), 30)
    store = _synthetic_store(tmp_path, days)
    outcomes.freeze(store)
    outcomes.build_trades(store)
    res = outcomes.analyse(store)
    assert set(res["halves"]) == {"screening", "confirmation"}
    sc = res["halves"]["screening"]["tests"]["SPY:gao"]
    assert sc["arms"]["long_short"]["n"] > 0 and sc["arms"]["long_only"]["n"] > 0
    assert "p_holm_primary" in sc and "net_moc_touch" in sc["arms"]["long_short"]
    assert "oos_r2_with_screening_slope" in res["halves"]["confirmation"]["tests"]["SPY:gao"]
    assert res["verdict"]["verdict"] in {
        "supported",
        "screen_only",
        "confirm_only",
        "both_halves_but_not_net_positive",
        "not_supported",
    }
    md = outcomes.render(res)
    assert "Verdict" in md and "screening" in md and "By year" in md
