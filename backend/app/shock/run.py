"""shock-test-v1 phase 1a CLI. Every step is write-once and resumable; the whole pipeline runs
under the heavy-job lock, one step at a time:

    python -m app.shock.run enumerate     # asset masters + corporate actions -> candidates_pass1
    python -m app.shock.run bars          # daily SIP bars for the pass-1 candidates
    python -m app.shock.run news          # universe-wide news, month by month (hours)
    python -m app.shock.run finalize      # add news-tagged symbols -> candidates; their bars; merge
    python -m app.shock.run filings       # CIK mapping and the EDGAR filing index
    python -m app.shock.run universe      # point-in-time universe
    python -m app.shock.run events        # shock table, then classification
    python -m app.shock.run coverage      # the report (counts only)
    python -m app.shock.run all           # the above in order
    python -m app.shock.run verify        # re-hash every stored file against the manifest
"""

import argparse
import json
import re
import sys
import time
from collections.abc import Iterator, Sequence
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
from app.shock import bars, config, coverage, events, filings, news, symbols, universe
from app.shock.store import ShockStore

NEWS_START = date(2017, 11, 15)  # 30 sessions of history before the first study session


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


# -- steps ------------------------------------------------------------------------------------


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
    assert settings.sec_user_agent, "SEC_USER_AGENT is not configured"
    sec = SecClient(settings.sec_user_agent.get_secret_value())
    if not store.exists("filings/cik_lookup.txt"):
        r = httpx.get(
            filings.LOOKUP_URL,
            headers={
                "User-Agent": settings.sec_user_agent.get_secret_value(),
                "Accept-Encoding": "gzip, deflate",
            },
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


STEPS = {
    "enumerate": cmd_enumerate,
    "bars": cmd_bars,
    "news": cmd_news,
    "finalize": cmd_finalize,
    "filings": cmd_filings,
    "universe": cmd_universe,
    "events": cmd_events,
    "coverage": cmd_coverage,
    "verify": cmd_verify,
}
ORDER = ("enumerate", "bars", "news", "finalize", "filings", "universe", "events", "coverage")


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="shock-test-v1 phase 1a")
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
