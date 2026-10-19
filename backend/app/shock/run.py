"""shock-test-v1 CLI. Every step is write-once and resumable; the whole pipeline runs under
the heavy-job lock, one step at a time.

Phase 1a:
    python -m app.shock.run enumerate     # asset masters + corporate actions -> candidates_pass1
    python -m app.shock.run bars          # daily SIP bars for the pass-1 candidates
    python -m app.shock.run news          # universe-wide news, month by month (hours)
    python -m app.shock.run finalize      # add news-tagged symbols -> candidates; their bars; merge
    python -m app.shock.run filings       # CIK mapping and the EDGAR filing index
    python -m app.shock.run universe      # point-in-time universe
    python -m app.shock.run events        # shock table, then classification
    python -m app.shock.run coverage      # the report (counts only)
    python -m app.shock.run all           # the above in order

Phase 1b (each step separately approved in order):
    python -m app.shock.run ftd           # SEC fails-to-deliver files -> symbol/CUSIP/name table
    python -m app.shock.run cikmap2       # verified historical CIK mapping + their filing index
    python -m app.shock.run novelty       # news evidence per shock (novelty, coverage)
    python -m app.shock.run classify2     # INFO / NO_INFO / UNKNOWN under the 1b rule
    python -m app.shock.run cikreport     # coverage report before any outcome
    python -m app.shock.run freeze        # record protocol + code hashes (refuses after outcomes)
    python -m app.shock.run outcomes      # forward returns, costs, statistics (needs the freeze)
    python -m app.shock.run verify        # re-hash every stored file against the manifest
"""

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa

from app.config.settings import Settings, get_settings
from app.core.joblock import hold_heavy_job
from app.market_data.alpaca import DATA_BASE_URL, _AlpacaHttp
from app.market_data.provider import MarketDataError
from app.research.filings import SecClient
from app.shock import (
    bars,
    cikreport,
    classify2,
    config,
    coverage,
    events,
    filings,
    ftd,
    news,
    novelty,
    outcomes,
    symbols,
    universe,
)
from app.shock.store import ShockStore

NEWS_START = date(2017, 11, 15)  # 30 sessions of history before the first study session
DOC_1B = Path(__file__).resolve().parents[3] / "docs" / "SHOCK_TEST_V1.md"


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _alpaca(settings: Settings, base_url: str) -> _AlpacaHttp:
    assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
    return _AlpacaHttp(
        httpx.Client(base_url=base_url, timeout=60.0),
        settings.alpaca_api_key_id.get_secret_value(),
        settings.alpaca_api_secret_key.get_secret_value(),
        6,
        time.sleep,
    )


def _pager(http: _AlpacaHttp) -> bars.Pager:
    def pager(path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        return http.paginate(path, params)

    return pager


def _sec_ua(settings: Settings) -> str:
    assert settings.sec_user_agent, "SEC_USER_AGENT is not configured"
    return settings.sec_user_agent.get_secret_value()


def _sec_bytes(settings: Settings) -> Callable[[str], bytes]:
    """Paced binary GET with the SEC user agent (retries on 403/429/5xx)."""
    client = httpx.Client(timeout=120.0, follow_redirects=True)
    headers = {"User-Agent": _sec_ua(settings), "Accept-Encoding": "gzip, deflate"}
    last = [0.0]

    def get(url: str) -> bytes:
        for attempt in range(5):
            wait = 0.15 - (time.monotonic() - last[0])
            if wait > 0:
                time.sleep(wait)
            last[0] = time.monotonic()
            r = client.get(url, headers=headers)
            if r.status_code == 200:
                return r.content
            if r.status_code in (403, 429) or r.status_code >= 500:
                time.sleep(min(2.0**attempt, 30.0))
                continue
            break
        raise RuntimeError(f"SEC request failed ({r.status_code}) for {url}")

    return get


# -- phase 1a steps ---------------------------------------------------------------------------


def cmd_enumerate(store: ShockStore, settings: Settings) -> None:
    if store.exists("symbols/candidates_pass1.parquet"):
        return
    trade = _alpaca(settings, settings.alpaca_base_url)
    data = _alpaca(settings, DATA_BASE_URL)
    groups = []
    for status in ("active", "inactive"):
        rel = f"symbols/assets_{status}.json"
        if not store.exists(rel):
            body = trade.get_any("/v2/assets", {"status": status, "asset_class": "us_equity"})
            store.write_json(rel, body, endpoint="/v2/assets")
        groups.append(
            symbols.from_assets(json.loads(store.path(rel).read_text(encoding="utf-8")), status)
        )
    rel = "symbols/corporate_actions.json"
    if not store.exists(rel):
        payload: dict[str, list[dict[str, Any]]] = {}
        start = config.WARMUP_START
        while start <= config.STUDY_END:
            end = min(start + timedelta(days=89), config.STUDY_END)
            for page in data.paginate(
                "/v1/corporate-actions", {"start": str(start), "end": str(end), "limit": 1000}
            ):
                for kind, rows in (page.get("corporate_actions") or {}).items():
                    payload.setdefault(kind, []).extend(rows or [])
            start = end + timedelta(days=1)
        store.write_json(rel, payload, endpoint="/v1/corporate-actions")
    ca = json.loads(store.path(rel).read_text(encoding="utf-8"))
    for kind, syms in symbols.corporate_action_symbols(ca).items():
        groups.append(symbols.from_symbols(syms, f"ca_{kind}"))
    table = symbols.to_table(symbols.merge(*groups))
    store.write_table("symbols/candidates_pass1.parquet", table)
    _log(
        f"enumerate: {table.num_rows} candidates, "
        f"{sum(table.column('eligible').to_pylist())} eligible"
    )


def _eligible(store: ShockStore, rel: str) -> list[str]:
    t = store.read_table(rel)
    return [
        s
        for s, e in zip(
            t.column("symbol").to_pylist(), t.column("eligible").to_pylist(), strict=True
        )
        if e
    ]


def cmd_bars(store: ShockStore, settings: Settings) -> None:
    pager = _pager(_alpaca(settings, DATA_BASE_URL))
    syms = _eligible(store, "symbols/candidates_pass1.parquet")
    bars.pull(store, pager, syms, config.WARMUP_START, config.STUDY_END, _log)


def cmd_news(store: ShockStore, settings: Settings) -> None:
    pager = _pager(_alpaca(settings, DATA_BASE_URL))
    news.pull(store, pager, NEWS_START, config.STUDY_END, _log)


def cmd_finalize(store: ShockStore, settings: Settings) -> None:
    """Candidates = pass 1 + symbols tagged in news; pull the extra symbols' bars; merge."""
    if not store.exists("symbols/candidates.parquet"):
        con = store.connect()
        pattern = (store.root / "news" / "*.parquet").as_posix()
        tagged = {
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT unnest(symbols) FROM read_parquet('{pattern}') "
                "WHERE n_symbols <= 10"
            ).fetchall()
        }
        con.close()
        plain = re.compile(config.PLAIN_SYMBOL)
        p1 = store.read_table("symbols/candidates_pass1.parquet").to_pylist()
        base = {
            r["symbol"]: symbols.Candidate(
                r["symbol"], r["name"], r["exchange"], set(r["sources"]), r["status"], r["tradable"]
            )
            for r in p1
        }
        extra = symbols.from_symbols({s for s in tagged if plain.match(s)}, "news_tags")
        merged = symbols.merge(base, extra)
        for s in tagged & set(base):
            merged[s].sources.add("news_tags")
        store.write_table("symbols/candidates.parquet", symbols.to_table(merged))
        _log(
            f"finalize: {len(merged)} candidates "
            f"({len(extra) - len(set(extra) & set(base))} news-only)"
        )
    pass1 = set(_eligible(store, "symbols/candidates_pass1.parquet"))
    extra_syms = [s for s in _eligible(store, "symbols/candidates.parquet") if s not in pass1]
    if extra_syms:
        pager = _pager(_alpaca(settings, DATA_BASE_URL))
        bars.pull(
            store, pager, extra_syms, config.WARMUP_START, config.STUDY_END, _log, prefix="news"
        )
    bars.merge(store)
    _log("finalize: bars merged")


def cmd_filings(store: ShockStore, settings: Settings) -> None:
    sec = SecClient(_sec_ua(settings))
    if not store.exists("filings/cik_lookup.txt"):
        r = httpx.get(
            filings.LOOKUP_URL,
            headers={"User-Agent": _sec_ua(settings), "Accept-Encoding": "gzip, deflate"},
            timeout=120,
        )
        r.raise_for_status()
        store.write_text("filings/cik_lookup.txt", r.text, url=filings.LOOKUP_URL)
    if not store.exists("filings/company_tickers.json"):
        store.write_json(
            "filings/company_tickers.json",
            sec.get_json(filings.TICKERS_URL),
            url=filings.TICKERS_URL,
        )
    if not store.exists("filings/cik_map.parquet"):
        lookup = filings.load_lookup(
            store.path("filings/cik_lookup.txt").read_text(encoding="utf-8")
        )
        current = filings.current_map(
            json.loads(store.path("filings/company_tickers.json").read_text(encoding="utf-8"))
        )
        cand = store.read_table("symbols/candidates.parquet").to_pylist()
        rows = filings.map_symbols(
            [(c["symbol"], c["name"]) for c in cand if c["eligible"]], current, lookup
        )
        store.write_table("filings/cik_map.parquet", pa.Table.from_pylist(rows))
        by: dict[str, int] = {}
        for row in rows:
            by[row["method"]] = by.get(row["method"], 0) + 1
        _log(f"filings: cik mapping {by}")
    if not store.exists("filings/index.parquet"):
        m = store.read_table("filings/cik_map.parquet").to_pylist()
        ciks = sorted({int(r["cik"]) for r in m if r["cik"] is not None})
        index, fetched = filings.pull_index(sec, ciks, config.WARMUP_START, _log)
        store.write_table("filings/index.parquet", index, ciks=len(ciks))
        store.write_table("filings/fetch_log.parquet", fetched)
        _log(f"filings: {index.num_rows} filings for {len(ciks)} CIKs")


def cmd_universe(store: ShockStore, settings: Settings) -> None:
    universe.build(store)
    _log("universe built")


def cmd_events(store: ShockStore, settings: Settings) -> None:
    events.build_shocks(store)
    events.classify(store, universe.sessions(store))
    _log("events built and classified")


def cmd_coverage(store: ShockStore, settings: Settings) -> None:
    rep = coverage.report(store, universe.sessions(store))
    rep["manifest_files"] = len(store.manifest()["files"])
    rep["manifest_mismatches"] = store.verify()
    n = 1
    while store.exists(f"coverage/coverage_{n}.json"):
        n += 1
    store.write_json(f"coverage/coverage_{n}.json", rep)
    store.write_text(f"coverage/COVERAGE_{n}.md", coverage.render(rep))
    _log(f"coverage report {n} written; manifest mismatches: {rep['manifest_mismatches']}")


def cmd_verify(store: ShockStore, settings: Settings) -> None:
    bad = store.verify()
    print(json.dumps({"files": len(store.manifest()["files"]), "mismatches": bad}))
    if bad:
        sys.exit(1)


# -- phase 1b steps ---------------------------------------------------------------------------


def cmd_ftd(store: ShockStore, settings: Settings) -> None:
    get = _sec_bytes(settings)
    if not store.exists("filings/ftd/index.html"):
        store.write_bytes("filings/ftd/index.html", get(ftd.INDEX_URL), url=ftd.INDEX_URL)
    urls = ftd.parse_index(store.path("filings/ftd/index.html").read_text(encoding="utf-8"))
    names = ftd.file_names(config.WARMUP_START, config.STUDY_END)
    missing = ftd.pull(store, get, names, urls, _log)
    if not store.exists("filings/ftd_pull_log.json"):
        store.write_json(
            "filings/ftd_pull_log.json",
            {"requested": names, "missing_from_archive_page": missing, "urls": urls},
        )
    ftd.build_names(store)
    _log(f"ftd: {len(names) - len(missing)} files ({len(missing)} missing), names table ready")


def _member_spans(store: ShockStore) -> dict[str, tuple[date, date]]:
    con = store.connect()
    uni = store.path("universe/daily_universe.parquet").as_posix()
    rows = con.execute(
        f"""SELECT symbol, min(session), max(session) FROM read_parquet('{uni}')
            WHERE in_study AND member GROUP BY 1"""
    ).fetchall()
    con.close()
    return {r[0]: (r[1], r[2]) for r in rows}


def cmd_cikmap2(store: ShockStore, settings: Settings) -> None:
    if store.exists("filings/cik_map_2.parquet"):
        return
    spans = _member_spans(store)
    old = store.read_table("filings/cik_map.parquet").to_pylist()
    unmapped = {r["symbol"] for r in old if r["cik"] is None and r["symbol"] in spans}
    _log(f"cikmap2: {len(unmapped)} unmapped symbols with member sessions")
    names = store.read_table("filings/ftd_names.parquet").to_pylist()
    by_sym: dict[str, list[dict[str, Any]]] = {}
    for r in names:
        if r["symbol"] in unmapped:
            by_sym.setdefault(r["symbol"], []).append(r)
    lookup = filings.load_lookup(store.path("filings/cik_lookup.txt").read_text(encoding="utf-8"))
    index = ftd.NameIndex(lookup)
    sec = SecClient(_sec_ua(settings))

    def fetch(cik: int) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        return ftd.fetch_submissions(sec, cik, config.WARMUP_START)

    maps, logs, idx_rows = ftd.remap({s: spans[s] for s in unmapped}, by_sym, index, fetch, _log)
    kept = [
        {
            "symbol": r["symbol"],
            "cik": r["cik"],
            "method": r["method"],
            "name_norm": r["name_norm"],
            "cusip6": None,
            "valid_from": None,
            "valid_to": None,
            "evidence": "{}",
        }
        for r in old
        if r["symbol"] not in unmapped
    ]
    store.write_table(
        "filings/cik_map_2.parquet", pa.Table.from_pylist(kept + maps, schema=ftd.MAP_SCHEMA)
    )
    store.write_table(
        "filings/cik_remap_log.parquet", pa.Table.from_pylist(logs, schema=ftd.LOG_SCHEMA)
    )
    store.write_table(
        "filings/index_2.parquet", pa.Table.from_pylist(idx_rows, schema=filings.INDEX_SCHEMA)
    )
    by: dict[str, int] = {}
    for r in maps:
        by[r["method"]] = by.get(r["method"], 0) + 1
    _log(f"cikmap2: {by}; {len(idx_rows)} filing rows for the verified CIKs")


def cmd_novelty(store: ShockStore, settings: Settings) -> None:
    novelty.build(store, universe.sessions(store), log=_log)
    _log("novelty: news evidence built")


def cmd_classify2(store: ShockStore, settings: Settings) -> None:
    classify2.build(store, universe.sessions(store))
    _log("classify2: three-way classification built")


def cmd_cikreport(store: ShockStore, settings: Settings) -> None:
    rep = cikreport.report(store)
    n = 1
    while store.exists(f"coverage/cik_report_{n}.json"):
        n += 1
    store.write_json(f"coverage/cik_report_{n}.json", rep)
    store.write_text(f"coverage/CIK_REPORT_{n}.md", cikreport.render(rep))
    _log(f"cik report {n} written")


def cmd_freeze(store: ShockStore, settings: Settings) -> None:
    payload = outcomes.freeze(store, DOC_1B if DOC_1B.exists() else None)
    _log(
        f"frozen: protocol {payload['protocol_sha256'][:16]} code {payload['code_sha256'][:16]} "
        f"mismatches {payload['store_mismatches']}"
    )


def cmd_outcomes(store: ShockStore, settings: Settings) -> None:
    sessions = universe.sessions(store)
    outcomes.build_trades(store, sessions)
    _log("outcomes: trades built")
    res = outcomes.analyse(store)
    n = 1
    while store.exists(f"outcomes/results_1b_{n}.json"):
        n += 1
    store.write_json(f"outcomes/results_1b_{n}.json", res)
    store.write_text(f"outcomes/RESULTS_1B_{n}.md", outcomes.render(res))
    _log(f"outcomes: results {n} written; verdict {res['verdict']['verdict']}")


STEPS = {
    "enumerate": cmd_enumerate,
    "bars": cmd_bars,
    "news": cmd_news,
    "finalize": cmd_finalize,
    "filings": cmd_filings,
    "universe": cmd_universe,
    "events": cmd_events,
    "coverage": cmd_coverage,
    "ftd": cmd_ftd,
    "cikmap2": cmd_cikmap2,
    "novelty": cmd_novelty,
    "classify2": cmd_classify2,
    "cikreport": cmd_cikreport,
    "freeze": cmd_freeze,
    "outcomes": cmd_outcomes,
    "verify": cmd_verify,
}
ORDER = ("enumerate", "bars", "news", "finalize", "filings", "universe", "events", "coverage")


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="shock-test-v1")
    p.add_argument("step", choices=[*STEPS, "all"])
    p.add_argument("--data-dir", type=Path, default=None)
    p.add_argument("--store", default="shock", help="store name under data/research/")
    args = p.parse_args(argv)
    settings = get_settings()
    data_dir = args.data_dir or Path(settings.data_dir)
    store = ShockStore(data_dir, args.store)
    store.set_meta("protocol", config.protocol())
    store.set_meta("protocol_sha256", config.protocol_hash())
    hold_heavy_job(f"shock:{args.step}", data_dir)
    steps = ORDER if args.step == "all" else (args.step,)
    for step in steps:
        _log(f"== {step} ==")
        try:
            STEPS[step](store, settings)
        except MarketDataError as exc:
            _log(f"{step} failed: {exc}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
