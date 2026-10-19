"""shock-test-v1 phase 1b: dated costs, the fails-to-deliver CIK remedy, point-in-time news
evidence, the three-way class, trade construction, the statistics and the freeze gate."""

import io
import json
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from app.shock import classify2, costs, events, ftd, novelty, outcomes
from app.shock import config as C
from app.shock import protocol1b as P
from app.shock.bars import SCHEMA
from app.shock.store import ShockStore

UTC_ = UTC


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _daily(
    symbol: str, sessions: list[date], opens: list[float], closes: list[float]
) -> list[dict]:
    return [
        {
            "symbol": symbol,
            "session": d,
            "open": o,
            "high": max(o, c) * 1.01,
            "low": min(o, c) * 0.99,
            "close": c,
            "volume": 1e6,
            "trade_count": 1,
            "vwap": c,
            "adj": "split",
        }
        for d, o, c in zip(sessions, opens, closes, strict=True)
    ]


# -- costs --------------------------------------------------------------------------------------


def test_fees_are_dated_and_refuse_unverified_dates() -> None:
    f = costs.sell_fee_fraction(date(2018, 3, 1), 50.0, 1000.0)
    assert f == pytest.approx(23.10 / 1e6 + 20 * 0.000119 / 1000.0)
    assert costs.sell_fee_fraction(date(2021, 6, 1), 50.0, 1000.0) == pytest.approx(
        5.10 / 1e6 + 20 * 0.000119 / 1000.0
    )
    assert costs.sell_fee_fraction(date(2023, 6, 1), 10.0, 1000.0) == pytest.approx(
        8.00 / 1e6 + 100 * 0.000145 / 1000.0
    )
    # the TAF cap binds for very low prices
    assert costs.sell_fee_fraction(date(2024, 6, 3), 0.01, 1000.0) == pytest.approx(
        27.80 / 1e6 + 8.30 / 1000.0
    )
    for bad in (date(2017, 1, 3), date(2026, 1, 2)):
        with pytest.raises(costs.FeeScheduleError):
            costs.sell_fee_fraction(bad, 50.0, 1000.0)


def test_protocol_1b_is_complete_and_hashes_code(tmp_path: Path) -> None:
    p = P.protocol()
    for key in (
        "fees",
        "classification_rule",
        "cik_mapping_rule",
        "novelty",
        "matching",
        "bootstrap_draws",
        "verdict_rule",
        "horizons",
        "exclusions",
        "sensitivities",
        "phase_1a_protocol_sha256",
    ):
        assert key in p, key
    assert p["phase_1a_protocol_sha256"] == C.protocol_hash()
    assert P.protocol_hash() == P.protocol_hash()
    (tmp_path / "a.py").write_bytes(b"x = 1\r\n")
    h1 = P.code_hash(tmp_path)
    (tmp_path / "a.py").write_bytes(b"x = 1\n")
    assert P.code_hash(tmp_path) == h1  # line endings do not matter
    (tmp_path / "a.py").write_bytes(b"x = 2\n")
    assert P.code_hash(tmp_path) != h1


# -- fails-to-deliver remedy ------------------------------------------------------------------


def _ftd_zip(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        body = "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE\n"
        body += "\n".join(lines) + "\nTrailer record count 2\n"
        z.writestr("cnsfails201801a.txt", body)
    return buf.getvalue()


def test_ftd_parse_normalize_and_issuer_groups() -> None:
    rows = ftd.parse(
        _ftd_zip(
            [
                "20180102|655664100|JWN|877|NORDSTROM|47.38",
                "20180103|487836108|K|14667|KELLOGG CO|67.98",
                "garbage line",
            ]
        )
    )
    assert rows == [
        (date(2018, 1, 2), "655664100", "JWN", "NORDSTROM"),
        (date(2018, 1, 3), "487836108", "K", "KELLOGG CO"),
    ]
    assert ftd.file_names(date(2017, 11, 15), date(2018, 1, 2)) == [
        "cnsfails201711a",
        "cnsfails201711b",
        "cnsfails201712a",
        "cnsfails201712b",
        "cnsfails201801a",
        "cnsfails201801b",
    ]
    html = (
        '<a href="/files/data/fails-deliver-data/cnsfails201910b.zip">b</a>'
        '<a href="/files/data/fails-deliver-data/cnsfails201910a_0.zip">a</a>'
        "<a href='https://www.sec.gov/files/node/add/data_distribution/cnsfails202003a.zip'>x</a>"
    )
    assert ftd.parse_index(html) == {
        "cnsfails201910b": "https://www.sec.gov/files/data/fails-deliver-data/cnsfails201910b.zip",
        "cnsfails201910a": "https://www.sec.gov/files/data/fails-deliver-data/cnsfails201910a_0.zip",
        "cnsfails202003a": "https://www.sec.gov/files/node/add/data_distribution/cnsfails202003a.zip",
    }
    assert ftd.normalize_description("KELLOGG CO") == "KELLOGG"
    assert ftd.description_variants("SEMA4 HLDGS") == ["SEMA4 HLDGS", "SEMA4"]
    assert ftd.description_variants("AMERICAN FIN TR") == [
        "AMERICAN FIN TR",
        "AMERICAN FIN TRUST",
        "AMERICAN FINANCIAL TR",
        "AMERICAN FINANCIAL TRUST",
        "AMERICAN FINANCE TR",
        "AMERICAN FINANCE TRUST",
    ]
    assert ftd.description_variants("FOOT LOCKER INC COM USD0 01") == ["FOOT LOCKER"]
    assert ftd.description_variants("EQUITY COMWLTH COM SH BEN INT")[-1] == "EQUITY COMMONWEALTH"
    idx3 = ftd.NameIndex(
        {"HEARTLAND FINANCIAL USA": {5}, "INTERPUBLIC GROUP OF": {6}, "VECTOR": {7}}
    )
    assert ftd.match_description("HEARTLAND FINANCIAL USA INC", idx3)[:2] == ({5}, "exact")
    assert ftd.match_description("INTERPUBLIC", idx3)[:2] == ({6}, "exact")
    assert ftd.normalize_filer_name("Interpublic Group of Companies, Inc.") == "INTERPUBLIC"
    assert ftd.is_non_common("FIRST TR DYNAMIC EUROPE EQUITY FD")
    assert ftd.is_non_common("HUNTINGTON BANCSHS INC DEP")
    assert not ftd.is_non_common("INVESTORS REAL ESTATE TR COM N")
    assert not ftd.is_non_common("UNITED STATES STEEL CORP")
    idx2 = ftd.NameIndex({"AMERICAN FINANCE TRUST": {9}, "INVESTORS REAL ESTATE TRUST": {8}})
    assert ftd.match_description("AMERICAN FIN TR", idx2) == (
        {9},
        "exact",
        "AMERICAN FINANCE TRUST",
    )
    # truncated, cut mid-token: prefix after dropping the fragment
    assert ftd.match_description("INVESTORS REAL ESTATE TR COM N", idx2)[:2] == ({8}, "prefix")
    # GROUP is a corporate suffix in the shared normaliser, on both the FTD and the EDGAR side
    assert ftd.normalize_description("MERCEDES BENZ GROUP AG COMMON ") == "MERCEDES BENZ"
    assert ftd.normalize_description("ACME HLDGS INC CL A COM (DE)") == "ACME HLDGS"
    assert ftd.is_truncated("MERCEDES BENZ GROUP AG COMMON ") and not ftd.is_truncated("NORDSTROM")
    index = ftd.NameIndex(
        {"NORDSTROM": {1}, "MERCEDES BENZ GROUP": {2}, "MERCEDES BENZ GROUP FINANCE": {3}}
    )
    assert ftd.match_name("NORDSTROM", False, index) == ({1}, "exact")
    # the index strips GROUP on the EDGAR side too, so only the FINANCE entity keeps the prefix
    assert ftd.match_name("MERCEDES BENZ GRO", True, index) == ({3}, "prefix")
    assert ftd.match_description("MERCEDES BENZ GROUP AG COMMON ", index)[:2] == ({2}, "exact")
    assert ftd.match_name("MERCEDES BENZ GRO", False, index) == (set(), "none")
    assert ftd.match_name("", False, index) == (set(), "none")
    recs = [
        {
            "cusip": "111111100",
            "description": "OLD CO",
            "first_date": date(2016, 1, 4),
            "last_date": date(2017, 3, 1),
        },
        {
            "cusip": "222222100",
            "description": "NEW CO",
            "first_date": date(2018, 2, 1),
            "last_date": date(2020, 1, 1),
        },
        {
            "cusip": "222222209",
            "description": "NEW CO INC",
            "first_date": date(2020, 1, 2),
            "last_date": date(2021, 1, 1),
        },
    ]
    groups = ftd.issuer_groups(recs, date(2018, 1, 2), date(2021, 6, 30))
    assert [g.cusip6 for g in groups] == ["222222"]
    assert groups[0].description == "NEW CO INC" and groups[0].descriptions == [
        "NEW CO",
        "NEW CO INC",
    ]
    assert groups[0].first == date(2018, 2, 1) and groups[0].last == date(2021, 1, 1)


def _submissions(
    name: str,
    forms: list[tuple[str, date]],
    tickers: list[str] | None = None,
    former: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "tickers": tickers or [],
        "formerNames": [{"name": n} for n in former or []],
        "filings": {
            "recent": {
                "accessionNumber": [f"000-{i}" for i in range(len(forms))],
                "form": [f for f, _ in forms],
                "items": ["" for _ in forms],
                "filingDate": [d.isoformat() for _, d in forms],
                "acceptanceDateTime": [f"{d.isoformat()}T16:30:00.000Z" for _, d in forms],
            },
            "files": [],
        },
    }


def test_ftd_remap_accepts_only_filer_confirmed_identities() -> None:
    span = (date(2018, 1, 2), date(2019, 12, 31))
    spans = {"JWN": span, "ZZZ": span, "DUP": span, "NON": span, "NEW": span, "PFD": span}
    recs = {
        "PFD": [
            {
                "cusip": "555555200",
                "description": "SOME BANK DEP SHS PFD",
                "first_date": date(2018, 1, 2),
                "last_date": date(2019, 12, 1),
            }
        ],
        "JWN": [
            {
                "cusip": "655664100",
                "description": "NORDSTROM",
                "first_date": date(2018, 1, 2),
                "last_date": date(2019, 12, 1),
            }
        ],
        "ZZZ": [
            {
                "cusip": "999999100",
                "description": "ZETA ZOO",
                "first_date": date(2018, 1, 2),
                "last_date": date(2019, 12, 1),
            }
        ],
        "DUP": [
            {
                "cusip": "444444100",
                "description": "DUPLICATE NAME",
                "first_date": date(2018, 1, 2),
                "last_date": date(2019, 12, 1),
            }
        ],
        "NON": [
            {
                "cusip": "333333100",
                "description": "NOBODY KNOWS",
                "first_date": date(2018, 1, 2),
                "last_date": date(2019, 12, 1),
            }
        ],
    }
    index = ftd.NameIndex({"NORDSTROM": {1}, "ZETA ZOO": {2}, "DUPLICATE NAME": {3, 4}})
    bodies = {
        1: _submissions("NORDSTROM INC", [("8-K", date(2018, 5, 1)), ("10-K", date(2019, 2, 1))]),
        2: _submissions("ZETA ZOO CORP", [("10-K", date(2010, 2, 1))]),  # no activity in span
        3: _submissions("DUPLICATE NAME INC", [("10-Q", date(2018, 8, 1))], tickers=["OTHER"]),
        4: _submissions("DUPLICATE NAME INC", [("10-Q", date(2018, 8, 1))], tickers=["DUP"]),
    }
    calls: list[int] = []

    def fetch(cik: int) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        calls.append(cik)
        body = bodies.get(cik)
        if body is None:
            return None
        return ftd.fetch_submissions(_Fetcher(body), cik, date(2017, 7, 3))

    maps, logs, idx = ftd.remap(spans, recs, index, fetch, log=lambda s: None)
    by = {m["symbol"]: m for m in maps}
    assert by["JWN"]["cik"] == 1 and by["JWN"]["method"] == "ftd_name_verified"
    assert by["JWN"]["valid_from"] is None  # a single issuer group covers the whole span
    assert json.loads(by["JWN"]["evidence"])["filings_in_span"] == 2
    assert by["ZZZ"]["cik"] is None and by["ZZZ"]["method"] == "ftd_name_unverified"
    assert by["DUP"]["cik"] == 4  # two filers pass; the one whose ticker list names DUP wins
    assert by["NON"]["method"] == "ftd_no_name_match"
    assert by["NEW"]["method"] == "ftd_no_record"
    assert by["PFD"]["method"] == "ftd_non_common" and by["PFD"]["cik"] is None
    assert {r["cik"] for r in idx} == {1, 4}  # filings kept only for verified CIKs
    decisions = {(r["symbol"], r["cik"]): r["decision"] for r in logs}
    assert decisions[("ZZZ", 2)] == "fail" and decisions[("JWN", 1)] == "pass"
    assert sorted(set(calls)) == [1, 2, 3, 4]


class _Fetcher:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body

    def get_json(self, url: str) -> Any:
        return self.body


# -- news evidence ------------------------------------------------------------------------------


def test_news_evidence_is_point_in_time() -> None:
    win_end = datetime(2024, 3, 4, 21, 0, tzinfo=UTC_)
    win_start = win_end - timedelta(days=3)
    t = lambda days, hours=0: win_end + timedelta(days=days, hours=hours)  # noqa: E731
    items = [
        (t(-10), t(-10), 1, "Acme wins large defense contract"),  # prior
        (t(-400), t(-400), 1, "Acme old story"),  # outside both windows
        (t(-1), t(-1), 2, "Acme wins large defense contract"),  # fresh, repeats prior
        (t(-1, 2), t(-1, 2), 1, "Acme chief executive resigns"),  # fresh, novel
        (t(-1, 3), t(5), 1, "Acme edited later"),  # edited after the cutoff: unverifiable
        (t(-1, 4), t(-1, 4), 8, "Sector roundup"),  # too many symbols for specific
        (t(1), t(1), 1, "Acme after the cutoff"),  # future: ignored
    ]
    ev = novelty.evidence(items, win_start, win_end)
    assert ev["n_specific"] == 2 and ev["n_specific_unverifiable"] == 1
    assert ev["n_prior_headlines"] == 1
    assert ev["n_novel"] == 1 and ev["min_novelty_sim"] < P.NOVELTY_NEW_BELOW
    assert ev["news_covered"] and ev["n_items_coverage_window"] == 4
    assert ev["max_source_ts"] <= win_end
    assert ev["first_specific_at"] == t(-1)
    none = novelty.evidence([(t(-400), t(-400), 1, "Acme old story")], win_start, win_end)
    assert not none["news_covered"] and none["n_specific"] == 0 and none["min_novelty_sim"] is None


def test_news_evidence_build_on_a_synthetic_store(tmp_path: Path) -> None:
    from app.shock.news import SCHEMA as NEWS_SCHEMA

    store = ShockStore(tmp_path, "s")
    sessions = [date(2024, 3, 1), date(2024, 3, 4), date(2024, 3, 5)]
    cutoff = datetime(2024, 3, 4, 21, 0, tzinfo=UTC_)
    items = [
        {
            "id": 1,
            "created_at": cutoff - timedelta(days=9),
            "updated_at": cutoff - timedelta(days=9),
            "headline": "Acme wins contract",
            "summary": "",
            "author": "",
            "source": "",
            "url": "",
            "symbols": ["AAA"],
            "n_symbols": 1,
        },
        {
            "id": 2,
            "created_at": cutoff - timedelta(hours=2),
            "updated_at": cutoff - timedelta(hours=2),
            "headline": "Acme announces merger with Beta",
            "summary": "",
            "author": "",
            "source": "",
            "url": "",
            "symbols": ["AAA", "BBB"],
            "n_symbols": 2,
        },
        {
            "id": 3,
            "created_at": cutoff + timedelta(hours=1),
            "updated_at": cutoff + timedelta(hours=1),
            "headline": "Acme after the close",
            "summary": "",
            "author": "",
            "source": "",
            "url": "",
            "symbols": ["AAA"],
            "n_symbols": 1,
        },
    ]
    store.write_table("news/2024-03.parquet", pa.Table.from_pylist(items, schema=NEWS_SCHEMA))
    store.write_table(
        "events/shocks.parquet", pa.Table.from_pylist([_shock_row("AAA", date(2024, 3, 4))])
    )
    novelty.build(store, sessions, log=lambda s: None)
    row = store.read_table("events/news_evidence.parquet").to_pylist()[0]
    assert row["n_specific"] == 1 and row["n_novel"] == 1 and row["n_prior_headlines"] == 1
    assert row["news_covered"] and row["max_source_ts"] <= cutoff
    assert row["first_specific_at"] == cutoff - timedelta(hours=2)


# -- three-way classification -----------------------------------------------------------------


def _shock_row(symbol: str, session: date, **kw: Any) -> dict[str, Any]:
    base = {
        "symbol": symbol,
        "session": session,
        "segment": 0,
        "year": session.year,
        "half": "confirmation",
        "sign": 1,
        "ret_cc": 0.1,
        "gap_open": 0.05,
        "intraday": 0.04,
        "atr_pct": 0.02,
        "ret_atr": 5.0,
        "dollar_volume_ratio": 3.0,
        "prev_close_raw": 20.0,
        "adv20": 2e7,
        "liquidity_tier": "mid",
        "cik": None,
        "cik_method": "no_name",
        "n_8k": 0,
        "n_8k_info": 0,
        "earnings_8k": False,
        "items_8k": None,
        "n_news": 0,
        "n_news_specific": 0,
        "n_news_edited_after_cutoff": 0,
        "n_news_info": 0,
        "info_8k": False,
        "info_news": False,
        "info": False,
    }
    return {**base, **kw}


def _evidence_row(symbol: str, session: date, **kw: Any) -> dict[str, Any]:
    base = {
        "symbol": symbol,
        "session": session,
        "n_specific": 0,
        "n_specific_unverifiable": 0,
        "n_prior_headlines": 0,
        "min_novelty_sim": None,
        "n_novel": 0,
        "n_novel_low": 0,
        "n_novel_high": 0,
        "news_covered": True,
        "n_items_coverage_window": 1,
        "first_specific_at": None,
        "max_source_ts": None,
    }
    return {**base, **kw}


def test_classify2_three_way_rule_and_mapping_validity(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    sessions = [date(2024, 3, 1), date(2024, 3, 4), date(2024, 3, 5)]
    d = date(2024, 3, 4)
    store.write_table(
        "events/shocks_classified.parquet",
        pa.Table.from_pylist(
            [_shock_row(s, d) for s in ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")]
        ),
    )
    store.write_table(
        "filings/cik_map_2.parquet",
        pa.Table.from_pylist(
            [
                {
                    "symbol": "AAA",
                    "cik": 1,
                    "method": "current_ticker",
                    "name_norm": "A",
                    "cusip6": None,
                    "valid_from": None,
                    "valid_to": None,
                    "evidence": "{}",
                },
                {
                    "symbol": "BBB",
                    "cik": 2,
                    "method": "ftd_name_verified",
                    "name_norm": "B",
                    "cusip6": "222222",
                    "valid_from": date(2018, 1, 1),
                    "valid_to": date(2020, 1, 1),
                    "evidence": "{}",
                },
                {
                    "symbol": "DDD",
                    "cik": 4,
                    "method": "name_exact",
                    "name_norm": "D",
                    "cusip6": None,
                    "valid_from": None,
                    "valid_to": None,
                    "evidence": "{}",
                },
                {
                    "symbol": "EEE",
                    "cik": 5,
                    "method": "name_exact",
                    "name_norm": "E",
                    "cusip6": None,
                    "valid_from": None,
                    "valid_to": None,
                    "evidence": "{}",
                },
                {
                    "symbol": "FFF",
                    "cik": 6,
                    "method": "name_exact",
                    "name_norm": "F",
                    "cusip6": None,
                    "valid_from": None,
                    "valid_to": None,
                    "evidence": "{}",
                },
            ],
            schema=ftd.MAP_SCHEMA,
        ),
    )
    acc = datetime(2024, 3, 4, 12, 0, tzinfo=UTC_)
    idx_rows = [
        {
            "cik": 1,
            "accession": "a1",
            "form": "8-K",
            "items": "2.02,9.01",
            "filing_date": d,
            "acceptance_raw": "",
            "acceptance_at": acc,
        },
        {
            "cik": 2,
            "accession": "a2",
            "form": "8-K",
            "items": "8.01",
            "filing_date": d,
            "acceptance_raw": "",
            "acceptance_at": acc,
        },  # mapping not valid in 2024: invisible
    ]
    from app.shock.filings import INDEX_SCHEMA

    store.write_table("filings/index.parquet", pa.Table.from_pylist(idx_rows, schema=INDEX_SCHEMA))
    store.write_table("filings/index_2.parquet", pa.Table.from_pylist([], schema=INDEX_SCHEMA))
    store.write_table(
        "events/news_evidence.parquet",
        pa.Table.from_pylist(
            [
                _evidence_row("AAA", d),
                _evidence_row(
                    "BBB",
                    d,
                    n_specific=1,
                    n_novel=1,
                    n_novel_low=0,
                    n_novel_high=1,
                    min_novelty_sim=0.4,
                ),
                _evidence_row(
                    "CCC", d, n_specific=1, n_novel=0, n_novel_high=1, min_novelty_sim=0.6
                ),
                _evidence_row("DDD", d),
                _evidence_row("EEE", d, n_specific_unverifiable=1),
                _evidence_row("FFF", d, news_covered=False, n_items_coverage_window=0),
            ],
            schema=novelty.SCHEMA,
        ),
    )
    classify2.build(store, sessions)
    rows = {
        r["symbol"]: r for r in store.read_table("events/shocks_classified_2.parquet").to_pylist()
    }
    assert rows["AAA"]["info_class"] == "INFO" and rows["AAA"]["earnings_info"] is True
    assert rows["BBB"]["cik_1b"] is None and rows["BBB"]["info_8k_1b"] is False
    assert rows["BBB"]["info_class"] == "INFO" and rows["BBB"]["info_class_low"] == "UNKNOWN"
    assert rows["CCC"]["info_class"] == "UNKNOWN"  # unmapped and nothing novel
    assert rows["CCC"]["info_class_high"] == "INFO" and rows["CCC"]["info_class_1a"] == "INFO"
    assert rows["DDD"]["info_class"] == "NO_INFO"
    assert rows["EEE"]["info_class"] == "UNKNOWN"  # specific item edited after the cutoff
    assert rows["FFF"]["info_class"] == "UNKNOWN"  # no Benzinga coverage of the symbol
    events.assert_no_forward_columns(list(rows["AAA"]))


# -- trades and the freeze gate ---------------------------------------------------------------


def _trade_store(tmp_path: Path) -> tuple[ShockStore, list[date]]:
    store = ShockStore(tmp_path, "s")
    days = _weekdays(date(2019, 3, 1), 20)
    opens = [10.0 + i for i in range(20)]
    closes = [o + 0.5 for o in opens]
    store.write_table(
        "bars/daily.parquet",
        pa.Table.from_pylist(_daily("AAA", days, opens, closes), schema=SCHEMA),
    )
    store.write_table(
        "universe/daily_universe.parquet",
        pa.Table.from_pylist(
            [
                {"symbol": "AAA", "session": s, "segment": 0, "in_study": True, "member": True}
                for s in days
            ]
        ),
    )
    rows = [
        _shock_row("AAA", days[5], half="screening", info_class="INFO"),
        _shock_row("AAA", days[16], half="screening", info_class="NO_INFO"),  # no 5 sessions left
        _shock_row("AAA", days[6], half="screening", sign=-1, info_class="NO_INFO"),
    ]
    for r in rows:
        r.update(
            {
                "info_class_low": r["info_class"],
                "info_class_high": r["info_class"],
                "info_class_1a": r["info_class"],
                "earnings_info": False,
                "cik_1b": 1,
            }
        )
    store.write_table("events/shocks_classified_2.parquet", pa.Table.from_pylist(rows))
    return store, days


def test_trades_need_the_freeze_and_apply_dated_costs(tmp_path: Path) -> None:
    store, days = _trade_store(tmp_path)
    with pytest.raises(outcomes.FreezeError):
        outcomes.build_trades(store, days)
    fz = outcomes.freeze(store)
    assert fz["protocol_sha256"] == P.protocol_hash() and fz["store_mismatches"] == []
    with pytest.raises(outcomes.FreezeError):
        outcomes.freeze(store)
    outcomes.build_trades(store, days)
    t = {(r["session"], r["sign"]): r for r in store.read_table(outcomes.TRADES_REL).to_pylist()}
    r = t[(days[5], 1)]
    assert r["tradable"] and r["exclusion"] is None
    cost_in = P.SPREAD_BPS_BY_TIER["mid"] / 2 / 1e4 + P.SLIPPAGE_BPS / 1e4
    entry = (10.0 + 6) * (1 + cost_in)
    exit1 = (10.0 + 6 + 0.5) * (1 - cost_in)
    fee = costs.sell_fee_fraction(days[6], exit1, P.NOTIONAL_USD)
    assert r["entry_fill"] == pytest.approx(entry)
    assert r["gross_r_1"] == pytest.approx(16.5 / 16 - 1)
    assert r["net_r_1"] == pytest.approx(exit1 / entry - 1 - fee)
    assert r["session_5"] == days[10] and r["gross_r_5"] == pytest.approx(20.5 / 16 - 1)
    assert r["net_r_1"] < r["gross_r_1"]
    assert t[(days[16], 1)]["tradable"] is False
    assert t[(days[16], 1)]["exclusion"] == "after_last_full_window"
    assert t[(days[6], -1)]["tradable"] is True  # tabulated, same arithmetic
    # tampering with the recorded hash is detected
    path = store.path(outcomes.FREEZE_REL)
    fz2 = json.loads(path.read_text(encoding="utf-8"))
    fz2["code_sha256"] = "0" * 64
    path.write_text(json.dumps(fz2), encoding="utf-8")
    with pytest.raises(outcomes.FreezeError):
        outcomes.check_frozen(store)


def test_store_retract_logs_the_correction(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    store.write_json("x/a.json", {"a": 1})
    sha = store.manifest()["files"]["x/a.json"]["sha256"]
    store.retract("x/a.json", "rule improved before any outcome")
    assert not store.exists("x/a.json") and not store.path("x/a.json").exists()
    corr = store.manifest()["meta"]["corrections"]
    assert corr[-1]["sha256_removed"] == sha and corr[-1]["file"] == "x/a.json"
    store.write_json("x/a.json", {"a": 2})  # the path is free again, and recorded again
    assert store.verify() == []


def test_freeze_refuses_once_outcomes_exist(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    store.write_json("outcomes/anything.json", {"x": 1})
    with pytest.raises(outcomes.FreezeError):
        outcomes.freeze(store)


# -- statistics ---------------------------------------------------------------------------------


def test_block_bootstrap_contrasts_and_verdict() -> None:
    rng = np.random.default_rng(1)
    n = 3000
    sess = rng.integers(0, 100, n)
    strata = rng.integers(0, 6, n)
    a = rng.random(n) < 0.5
    b = ~a
    r = rng.normal(0, 0.03, n)
    null = outcomes.matched_diff(r, sess, a, b, strata, seed=3)
    assert abs(null["point"]) < 0.004 and 0.002 < null["p_one_sided"] < 0.998  # ~3.5 SE
    assert null["ci95"][0] < 0 < null["ci95"][1]
    assert null["strata_used"] == 6 and null["n_a"] == int(a.sum())
    shifted = outcomes.matched_diff(r + 0.01 * a, sess, a, b, strata, seed=3)
    assert shifted["point"] == pytest.approx(null["point"] + 0.01, abs=1e-9)
    assert shifted["p_one_sided"] < 0.01
    un = outcomes.block_diff(r + 0.01 * a, sess, a, b, seed=3)
    assert un["p_one_sided"] < 0.01 and un["n_a"] + un["n_b"] == n
    m = outcomes.block_mean(np.full(n, 0.002), sess, a, seed=3)
    assert m["point"] == pytest.approx(0.002) and m["p_one_sided"] == 0.0
    assert outcomes.holm({"1": 0.01, "3": 0.04, "5": 0.5}) == {"1": 0.03, "3": 0.08, "5": 0.5}
    ok = {"p_holm": 0.01, "info_mean_net": 0.002}
    bad = {"p_holm": 0.2, "info_mean_net": 0.002}
    neg = {"p_holm": 0.01, "info_mean_net": -0.001}
    s = {"1": ok, "3": ok, "5": bad}
    assert outcomes.verdict({"screening": s, "confirmation": {"1": bad, "3": ok, "5": ok}}) == {
        "horizons_supported": [3],
        "verdict": "supported",
    }
    assert (
        outcomes.verdict({"screening": s, "confirmation": {"1": bad, "3": neg, "5": bad}})[
            "verdict"
        ]
        == "screen_only"
    )
    assert (
        outcomes.verdict(
            {
                "screening": {"1": bad, "3": bad, "5": bad},
                "confirmation": {"1": bad, "3": bad, "5": bad},
            }
        )["verdict"]
        == "not_supported"
    )


def test_analyse_and_render_on_a_synthetic_frozen_store(tmp_path: Path) -> None:
    store = ShockStore(tmp_path, "s")
    outcomes.freeze(store)
    rng = np.random.default_rng(7)
    days = _weekdays(date(2019, 1, 2), 60) + _weekdays(date(2022, 1, 3), 60)
    rows = []
    for i, s in enumerate(days):
        for j in range(4):
            cls = ["INFO", "NO_INFO", "UNKNOWN", "INFO"][j]
            g = {h: float(rng.normal(0.002 if cls == "INFO" else 0.0, 0.03)) for h in P.HORIZONS}
            rows.append(
                {
                    "symbol": f"S{j}",
                    "session": s,
                    "sign": 1 if i % 7 else -1,
                    "half": "screening" if s.year == 2019 else "confirmation",
                    "liquidity_tier": ["large", "mid", "small"][j % 3],
                    "ret_atr": float(2 + rng.random() * 3),
                    "atr_pct": 0.03,
                    "cost_to_risk": float(rng.random()),
                    "info_class": cls,
                    "info_class_low": cls,
                    "info_class_high": cls,
                    "info_class_1a": "INFO" if cls != "NO_INFO" else "NO_INFO",
                    "earnings_info": cls == "INFO" and j == 3,
                    "tradable": True,
                    "exclusion": None,
                    **{f"gross_r_{h}": g[h] for h in P.HORIZONS},
                    **{f"net_r_{h}": g[h] - 0.0015 for h in P.HORIZONS},
                }
            )
    store.write_table(outcomes.TRADES_REL, pa.Table.from_pylist(rows))
    res = outcomes.analyse(store)
    assert set(res["halves"]) == {"screening", "confirmation"}
    sc = res["halves"]["screening"]["horizons"]["1"]
    assert sc["arms"]["INFO"]["n"] > 0 and sc["arms"]["UNKNOWN"]["n"] > 0
    assert sc["arms"]["INFO"]["mean_cost"] == pytest.approx(0.0015)
    assert "p_holm_primary_net" in sc and set(sc["sensitivity"]) == {
        "classification_1a",
        "novelty_0.3",
        "novelty_0.7",
    }
    assert res["verdict"]["verdict"] in {
        "supported",
        "screen_only",
        "confirm_only",
        "not_supported",
    }
    assert res["negative_shocks_tabulated"]["screening"]["INFO"]["n"] > 0
    md = outcomes.render(res)
    assert "Verdict" in md and "screening" in md and "Negative shocks" in md
