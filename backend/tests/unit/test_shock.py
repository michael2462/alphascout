"""shock-test-v1 phase 1a: write-once store, symbol enumeration, CIK name mapping, bar
sessions, point-in-time universe and shock rules, information windows, and the absence of any
forward-looking column."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from app.experiments.holdout import DEV_START, HOLDOUT_START
from app.shock import config as C
from app.shock import coverage, events, filings, symbols, universe
from app.shock.bars import SCHEMA, fetch_chunk, session_of
from app.shock.news import months
from app.shock.store import ShockStore, WriteOnceError


def test_protocol_window_precedes_development_data_and_holdout() -> None:
    assert C.STUDY_END < DEV_START < HOLDOUT_START
    assert C.WARMUP_START < C.STUDY_START <= C.SCREENING_END < C.STUDY_END
    assert len(C.protocol_hash()) == 64 and C.protocol()["forward_returns"].startswith("none")


def test_store_is_write_once_and_hashed(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    t = pa.table({"a": [1, 2, 3]})
    store.write_table("x/a.parquet", t, note="first")
    with pytest.raises(WriteOnceError):
        store.write_table("x/a.parquet", t)
    m = store.manifest()["files"]["x/a.parquet"]
    assert m["rows"] == 3 and len(m["sha256"]) == 64 and m["note"] == "first"
    assert store.exists("x/a.parquet") and store.verify() == []
    store.path("x/a.parquet").write_bytes(b"tampered")
    assert store.verify() == ["x/a.parquet"]


def test_symbol_enumeration_filters_and_merges() -> None:
    active = [
        {
            "symbol": "AAPL",
            "name": "Apple Inc. Common Stock",
            "exchange": "NASDAQ",
            "tradable": True,
        },
        {"symbol": "ABC.W", "name": "Some Warrant", "exchange": "NYSE", "tradable": True},
        {"symbol": "SPY", "name": "SPDR S&P 500 ETF Trust", "exchange": "ARCA", "tradable": True},
        {"symbol": "STLFF", "name": "Foreign Co", "exchange": "OTC", "tradable": True},
    ]
    inactive = [
        {"symbol": "SIVB", "name": "SVB Financial Group", "exchange": "NASDAQ", "tradable": False},
        {"symbol": "AAPL", "name": "Apple old record", "exchange": "NASDAQ", "tradable": False},
    ]
    merged = symbols.merge(
        symbols.from_assets(active, "active"),
        symbols.from_assets(inactive, "inactive"),
        symbols.from_symbols({"BBBY", "SIVB"}, "corporate_actions"),
    )
    assert merged["AAPL"].status == "active" and merged["AAPL"].name == "Apple Inc. Common Stock"
    assert merged["AAPL"].sources == {"assets_active", "assets_inactive"}
    assert (
        merged["SIVB"].sources == {"assets_inactive", "corporate_actions"}
        and merged["SIVB"].eligible
    )
    assert merged["BBBY"].name is None and merged["BBBY"].eligible  # unknown name: kept, flagged
    assert (
        not merged["ABC.W"].eligible and not merged["SPY"].eligible and not merged["STLFF"].eligible
    )
    t = symbols.to_table(merged)
    assert t.num_rows == 6 and set(t.column_names) >= {"symbol", "sources", "eligible", "listed"}
    ca = {
        "cash_mergers": [{"acquirer_symbol": "X", "target_symbol": "Y"}],
        "name_changes": [{"old_symbol": "A", "new_symbol": "B"}],
    }
    assert symbols.corporate_action_symbols(ca) == {
        "cash_mergers": {"X", "Y"},
        "name_changes": {"A", "B"},
    }
    nameless = symbols.from_symbols({"AAAGX", "ABDAX", "AAWW", "GOOGL", "ACQR", "ABCDK"}, "ca_x")
    assert {s for s, c in nameless.items() if c.eligible} == {"AAWW", "ACQR", "ABCDK"}


def test_cik_name_mapping_is_exact_and_marks_ambiguity() -> None:
    text = "\n".join(
        [
            "SVB FINANCIAL GROUP:0000719739:",
            "ACTIVISION BLIZZARD, INC.:0000718877:",
            "RAVEN INDUSTRIES INC:0000082166:",
            "RAVEN INDUSTRIES INC/CA/:0001060981:",
            "BED BATH & BEYOND INC:0000886158:",
            "APPLE INC:0000320193:",
        ]
    )
    lookup = filings.load_lookup(text)
    assert lookup["SVB FINANCIAL"] == {719739} and lookup["RAVEN INDUSTRIES"] == {82166, 1060981}
    assert (
        filings.normalize_name("The Bed Bath & Beyond, Inc. Common Stock") == "BED BATH AND BEYOND"
    )
    assert (
        filings.normalize_name("Activision Blizzard, Inc Class A Ordinary Shares")
        == "ACTIVISION BLIZZARD"
    )
    rows = filings.map_symbols(
        [
            ("AAPL", "Apple Inc."),
            ("SIVB", "SVB Financial Group"),
            ("RAVN", "Raven Industries, Inc."),
            ("ZZZZ", None),
            ("QQQQ", "Nobody Corp"),
        ],
        {"AAPL": 320193},
        lookup,
    )
    by = {r["symbol"]: (r["cik"], r["method"]) for r in rows}
    assert by["AAPL"] == (320193, "current_ticker")
    assert by["SIVB"] == (719739, "name_exact")
    assert by["RAVN"] == (None, "name_ambiguous")
    assert by["ZZZZ"] == (None, "no_name") and by["QQQQ"] == (None, "none")


def test_daily_bar_session_label_and_chunk_filter() -> None:
    assert session_of("2016-01-04T05:00:00Z") == date(2016, 1, 4)
    assert session_of("2024-07-01T04:00:00Z") == date(2024, 7, 1)
    pages = [
        {
            "bars": {
                "AAA": [
                    {
                        "t": "2024-06-28T04:00:00Z",
                        "o": 1,
                        "h": 2,
                        "l": 0.5,
                        "c": 1.5,
                        "v": 100,
                        "n": 3,
                        "vw": 1.2,
                    },
                    {
                        "t": "2024-07-01T04:00:00Z",
                        "o": 1,
                        "h": 2,
                        "l": 0.5,
                        "c": 1.5,
                        "v": 100,
                        "n": 3,
                        "vw": 1.2,
                    },
                    {
                        "t": "2024-07-02T04:00:00Z",
                        "o": 1,
                        "h": 2,
                        "l": 0.5,
                        "c": 1.5,
                        "v": 100,
                        "n": 3,
                        "vw": 1.2,
                    },
                ]
            }
        }
    ]
    rows = fetch_chunk(
        lambda path, params: iter(pages), ["AAA"], date(2024, 7, 1), date(2024, 7, 1), "raw"
    )
    assert [r["session"] for r in rows] == [date(2024, 7, 1)] and rows[0]["adj"] == "raw"
    pa.Table.from_pylist(rows, schema=SCHEMA)
    assert months(date(2017, 11, 15), date(2018, 2, 3)) == [
        (2017, 11),
        (2017, 12),
        (2018, 1),
        (2018, 2),
    ]


def _daily(
    symbol: str, sessions: list[date], closes: list[float], volume: float, adj: str
) -> list[dict[str, Any]]:
    return [
        {
            "symbol": symbol,
            "session": d,
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": volume,
            "trade_count": 1,
            "vwap": c,
            "adj": adj,
        }
        for d, c in zip(sessions, closes, strict=True)
    ]


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_universe_membership_segments_and_shocks_are_point_in_time(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    days = _weekdays(C.STUDY_START - timedelta(days=140), 200)  # ~100 warm-up sessions
    flat = [10.0] * 200
    # AAA: steady $10, 1M shares a day -> $10M ADV, member once 60 prior bars exist.
    # BBB: $3 stock -> never a member (price floor). CCC: a 40-day hole -> two segments.
    # DDD: like AAA but with one +12% day (ATR ~1-2%) -> a positive shock; one -10% day -> negative.
    ddd = list(flat)
    ddd[120] = 11.2
    ddd[121:] = [11.2] * (200 - 121)
    ddd[160] = 11.2 * 0.9
    ddd[161:] = [11.2 * 0.9] * (200 - 161)
    ccc_days = days[:80] + days[110:]
    rows = []
    for adj in ("raw", "split"):
        rows += _daily("AAA", days, flat, 1_000_000, adj)
        rows += _daily("BBB", days, [3.0] * 200, 5_000_000, adj)
        rows += _daily("CCC", ccc_days, [10.0] * len(ccc_days), 1_000_000, adj)
        rows += _daily("DDD", days, ddd, 1_000_000, adj)
    store.write_table("bars/daily.parquet", pa.Table.from_pylist(rows, schema=SCHEMA))
    store.write_table(
        "symbols/candidates.parquet",
        pa.table(
            {
                "symbol": ["AAA", "BBB", "CCC", "DDD"],
                "eligible": [True] * 4,
                "status": ["active", "active", None, "inactive"],
            }
        ),
    )
    universe.build(store)
    u = store.read_table("universe/daily_universe.parquet").to_pylist()
    by = {(r["symbol"], r["session"]): r for r in u}
    assert not any(r["member"] for r in u if r["symbol"] == "BBB")
    aaa = [r for r in u if r["symbol"] == "AAA"]
    first_member = next(r for r in aaa if r["member"])
    assert first_member["prior_bars"] == C.MIN_PRIOR_BARS and first_member[
        "adv20"
    ] == pytest.approx(1e7)
    assert first_member["liquidity_tier"] == "mid"
    ccc = [r for r in u if r["symbol"] == "CCC"]
    assert {r["segment"] for r in ccc} == {0, 1}
    assert by[("CCC", days[110])]["prior_bars"] == 0  # warm-up restarts after the hole
    assert all(
        r["member"] is False
        for r in ccc
        if r["segment"] == 1 and r["prior_bars"] < C.MIN_PRIOR_BARS
    )

    events.build_shocks(store)
    sh = store.read_table("events/shocks.parquet").to_pylist()
    assert {(r["symbol"], r["session"], r["sign"]) for r in sh} == {
        ("DDD", days[120], 1),
        ("DDD", days[160], -1),
    }
    pos = next(r for r in sh if r["sign"] == 1)
    assert pos["ret_cc"] == pytest.approx(0.12) and pos["ret_atr"] > C.SHOCK_ATR_MULTIPLE
    events.assert_no_forward_columns(list(sh[0]))
    with pytest.raises(AssertionError):
        events.assert_no_forward_columns(["symbol", "fwd_ret_1"])

    # Mutating every bar after the shock session changes neither membership nor the shock row.
    store2 = ShockStore(tmp_path, "s2")
    cut = days[120]
    mutated = [
        dict(r, close=r["close"] * 3, volume=r["volume"] * 9) if r["session"] > cut else r
        for r in rows
    ]
    store2.write_table("bars/daily.parquet", pa.Table.from_pylist(mutated, schema=SCHEMA))
    store2.write_table(
        "symbols/candidates.parquet",
        pa.table(
            {
                "symbol": ["AAA", "BBB", "CCC", "DDD"],
                "eligible": [True] * 4,
                "status": ["active"] * 4,
            }
        ),
    )
    universe.build(store2)
    events.build_shocks(store2)
    u2 = {
        (r["symbol"], r["session"]): r
        for r in store2.read_table("universe/daily_universe.parquet").to_pylist()
    }
    for k, r in by.items():
        if k[1] <= cut:
            assert (r["member"], r["segment"], r["adv20"]) == (
                u2[k]["member"],
                u2[k]["segment"],
                u2[k]["adv20"],
            )
    sh2 = [r for r in store2.read_table("events/shocks.parquet").to_pylist() if r["session"] <= cut]
    assert [(r["symbol"], r["session"], r["ret_cc"]) for r in sh2] == [
        (pos["symbol"], pos["session"], pos["ret_cc"])
    ]


def test_information_windows_and_classification(tmp_path: Path) -> None:
    sessions = [date(2024, 3, 1), date(2024, 3, 4), date(2024, 3, 5)]
    w = events.windows(sessions).to_pylist()
    assert w[0]["win_start"] is None
    assert w[1]["win_start"] == datetime(2024, 3, 1, 21, 0, tzinfo=UTC)  # 16:00 EST
    assert w[1]["win_end"] == datetime(2024, 3, 4, 21, 0, tzinfo=UTC)
    store = ShockStore(tmp_path, "s")
    base = {
        "segment": 0,
        "year": 2024,
        "half": "confirmation",
        "ret_cc": 0.1,
        "gap_open": 0.05,
        "intraday": 0.04,
        "atr_pct": 0.02,
        "ret_atr": 5.0,
        "dollar_volume_ratio": 3.0,
        "prev_close_raw": 20.0,
        "adv20": 2e7,
        "liquidity_tier": "mid",
    }
    store.write_table(
        "events/shocks.parquet",
        pa.Table.from_pylist(
            [
                {"symbol": "AAA", "session": date(2024, 3, 4), "sign": 1, **base},
                {"symbol": "BBB", "session": date(2024, 3, 4), "sign": 1, **base},
                {"symbol": "CCC", "session": date(2024, 3, 5), "sign": -1, **base},
            ]
        ),
    )
    store.write_table(
        "filings/cik_map.parquet",
        pa.table(
            {
                "symbol": ["AAA", "BBB"],
                "cik": [1, 2],
                "method": ["current_ticker", "name_exact"],
                "name_norm": ["A", "B"],
            }
        ),
    )
    store.write_table(
        "filings/index.parquet",
        pa.Table.from_pylist(
            [
                {
                    "cik": 1,
                    "accession": "x1",
                    "form": "8-K",
                    "items": "2.02,9.01",
                    "filing_date": date(2024, 3, 4),
                    "acceptance_raw": "",
                    "acceptance_at": datetime(2024, 3, 4, 12, 0, tzinfo=UTC),
                },
                {
                    "cik": 2,
                    "accession": "x2",
                    "form": "8-K",
                    "items": "9.01",
                    "filing_date": date(2024, 3, 4),
                    "acceptance_raw": "",
                    "acceptance_at": datetime(2024, 3, 4, 12, 0, tzinfo=UTC),
                },
                {
                    "cik": 2,
                    "accession": "x3",
                    "form": "8-K",
                    "items": "8.01",
                    "filing_date": date(2024, 3, 4),
                    "acceptance_raw": "",
                    "acceptance_at": datetime(2024, 3, 4, 21, 30, tzinfo=UTC),
                },  # after cutoff
            ]
        ),
    )
    store.write_table(
        "news/2024-03.parquet",
        pa.Table.from_pylist(
            [
                {
                    "id": 1,
                    "created_at": datetime(2024, 3, 5, 13, 0, tzinfo=UTC),
                    "updated_at": datetime(2024, 3, 5, 13, 0, tzinfo=UTC),
                    "headline": "CCC cuts guidance",
                    "summary": "",
                    "author": "",
                    "source": "benzinga",
                    "url": "",
                    "symbols": ["CCC"],
                    "n_symbols": 1,
                },
                {
                    "id": 2,
                    "created_at": datetime(2024, 3, 4, 13, 0, tzinfo=UTC),
                    "updated_at": datetime(2024, 3, 6, 13, 0, tzinfo=UTC),
                    "headline": "BBB edited later",
                    "summary": "",
                    "author": "",
                    "source": "benzinga",
                    "url": "",
                    "symbols": ["BBB"],
                    "n_symbols": 1,
                },
                {
                    "id": 3,
                    "created_at": datetime(2024, 3, 4, 14, 0, tzinfo=UTC),
                    "updated_at": datetime(2024, 3, 4, 14, 0, tzinfo=UTC),
                    "headline": "market roundup",
                    "summary": "",
                    "author": "",
                    "source": "benzinga",
                    "url": "",
                    "symbols": ["AAA", "BBB", "CCC", "DDD", "EEE"],
                    "n_symbols": 5,
                },
            ]
        ),
    )
    events.classify(store, sessions)
    c = {r["symbol"]: r for r in store.read_table("events/shocks_classified.parquet").to_pylist()}
    assert (
        c["AAA"]["info_8k"]
        and c["AAA"]["earnings_8k"]
        and c["AAA"]["info"]
        and c["AAA"]["n_news"] == 1
    )
    assert not c["AAA"]["info_news"]  # the 5-symbol roundup is not specific
    assert (
        not c["BBB"]["info_8k"] and c["BBB"]["n_8k"] == 1
    )  # 9.01 only; the 8.01 came after cutoff
    assert (
        not c["BBB"]["info_news"]
        and c["BBB"]["n_news_edited_after_cutoff"] == 1
        and not c["BBB"]["info"]
    )
    assert c["CCC"]["info_news"] and c["CCC"]["info"] and c["CCC"]["cik"] is None
    events.assert_no_forward_columns(list(c["AAA"]))


def test_coverage_report_runs_on_a_complete_synthetic_store(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    days = _weekdays(C.STUDY_START - timedelta(days=140), 200)
    closes = [10.0] * 200
    closes[150:] = [11.5] * 50  # one +15% day for AAA
    rows = []
    for adj in ("raw", "split"):
        rows += _daily("AAA", days, closes, 1_000_000, adj)
        rows += _daily("BBB", days[:120], [20.0] * 120, 2_000_000, adj)  # ends early
    store.write_table("bars/daily.parquet", pa.Table.from_pylist(rows, schema=SCHEMA))
    cands = symbols.merge(
        symbols.from_assets(
            [{"symbol": "AAA", "name": "Aaa Inc", "exchange": "NYSE", "tradable": True}], "active"
        ),
        symbols.from_symbols({"BBB"}, "ca_cash_mergers"),
    )
    store.write_table("symbols/candidates.parquet", symbols.to_table(cands))
    store.write_table(
        "filings/cik_map.parquet",
        pa.table(
            {
                "symbol": ["AAA", "BBB"],
                "cik": [1, None],
                "method": ["current_ticker", "no_name"],
                "name_norm": ["AAA", ""],
            }
        ),
    )
    store.write_table(
        "filings/fetch_log.parquet", pa.table({"cik": [1], "found": [True], "filings": [1]})
    )
    store.write_table(
        "filings/index.parquet",
        pa.Table.from_pylist(
            [
                {
                    "cik": 1,
                    "accession": "x1",
                    "form": "8-K",
                    "items": "2.02,9.01",
                    "filing_date": days[150],
                    "acceptance_raw": "",
                    "acceptance_at": datetime.combine(days[150], datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=12),
                },
            ]
        ),
    )
    store.write_table(
        "news/all.parquet",
        pa.Table.from_pylist(
            [
                {
                    "id": 1,
                    "created_at": datetime.combine(days[150], datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=13),
                    "updated_at": datetime.combine(days[150], datetime.min.time(), tzinfo=UTC)
                    + timedelta(hours=13, seconds=5),
                    "headline": "AAA beats",
                    "summary": "",
                    "author": "",
                    "source": "benzinga",
                    "url": "",
                    "symbols": ["AAA"],
                    "n_symbols": 1,
                },
            ]
        ),
    )
    universe.build(store)
    events.build_shocks(store)
    events.classify(store, days)
    rep = coverage.report(store, days)
    assert rep["protocol_sha256"] == C.protocol_hash()
    assert rep["universe"]["by_year"] and rep["shocks"]["by_year_sign"][0]["n"] == 1
    assert rep["classification"]["by_half_sign"][0]["info"] == 1
    assert (
        rep["news"]["by_year"][0]["items"] == 1
        and rep["filings"]["eight_k_by_year"][0]["with_2_02"] == 1
    )
    assert rep["cik_mapping"]["eligible_by_method"]
    md = coverage.render(rep)
    assert "No column of any table" in md and "## Classification" in md
