"""Daily SIP bars for the candidate symbols, pulled once and stored write-once in chunks.

Two adjustments are pulled: `raw` (the price actually printed, used for the $5 floor and
dollar volume) and `split` (used for returns and ATR; dividends are not backed out, so no
price is revised by a later event). Each chunk of symbols is one parquet file written as soon
as its pages are in, so a resumed pull skips finished chunks and memory stays bounded.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Final

import pyarrow as pa

from app.core.calendar import ET
from app.market_data.alpaca import parse_ts
from app.market_data.provider import MarketDataError
from app.shock.store import ShockStore

CHUNK: Final = 100
PAGE_LIMIT: Final = 10_000
ADJUSTMENTS: Final = ("raw", "split")

SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("session", pa.date32()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        ("trade_count", pa.int64()),
        ("vwap", pa.float64()),
        ("adj", pa.string()),
    ]
)

Pager = Callable[[str, dict[str, Any]], Iterable[dict[str, Any]]]


def session_of(ts: str) -> date:
    """Alpaca labels a daily bar midnight ET of its session."""
    return parse_ts(ts).astimezone(ET).date()


def _rows(symbol: str, bars: Sequence[dict[str, Any]], adj: str) -> list[dict[str, Any]]:
    return [
        {
            "symbol": symbol,
            "session": session_of(str(b["t"])),
            "open": float(b["o"]),
            "high": float(b["h"]),
            "low": float(b["l"]),
            "close": float(b["c"]),
            "volume": float(b["v"]),
            "trade_count": int(b.get("n") or 0),
            "vwap": float(b.get("vw") or 0.0),
            "adj": adj,
        }
        for b in bars
    ]


def fetch_chunk(
    pager: Pager, symbols: Sequence[str], start: date, end: date, adj: str
) -> list[dict[str, Any]]:
    """All daily bars for `symbols` with sessions in [start, end], one adjustment."""
    params = {
        "symbols": ",".join(symbols),
        "timeframe": "1Day",
        "start": datetime.combine(start, datetime.min.time(), tzinfo=ET).isoformat(),
        # Alpaca's end is inclusive; the next midnight ET excludes the following session.
        "end": datetime.combine(
            end + timedelta(days=1), datetime.min.time(), tzinfo=ET
        ).isoformat(),
        "limit": PAGE_LIMIT,
        "adjustment": adj,
        "feed": "sip",
        "sort": "asc",
    }
    out: list[dict[str, Any]] = []
    for page in pager("/v2/stocks/bars", params):
        for sym, bars in (page.get("bars") or {}).items():
            out.extend(_rows(str(sym), bars, adj))
    return [r for r in out if start <= r["session"] <= end]


def _fetch_tolerant(
    pager: Pager, chunk: Sequence[str], start: date, end: date, adj: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """A chunk whose request is rejected (an unknown symbol makes Alpaca answer 400) is
    re-fetched symbol by symbol; the rejected symbols are returned, not silently dropped."""
    try:
        return fetch_chunk(pager, chunk, start, end, adj), []
    except MarketDataError:
        rows: list[dict[str, Any]] = []
        failed = []
        for sym in chunk:
            try:
                rows.extend(fetch_chunk(pager, [sym], start, end, adj))
            except MarketDataError:
                failed.append(sym)
        return rows, failed


def pull(
    store: ShockStore,
    pager: Pager,
    symbols: Sequence[str],
    start: date,
    end: date,
    log: Callable[[str], None] = print,
    prefix: str = "",
) -> list[str]:
    """Pull every chunk not yet stored. Returns the chunk files (existing and new)."""
    files = []
    syms = sorted(set(symbols))
    for i in range(0, len(syms), CHUNK):
        chunk = syms[i : i + CHUNK]
        for adj in ADJUSTMENTS:
            rel = f"bars/chunks/{prefix}{adj}_{i // CHUNK:04d}.parquet"
            files.append(rel)
            if store.exists(rel):
                continue
            rows, failed = _fetch_tolerant(pager, chunk, start, end, adj)
            table = pa.Table.from_pylist(rows, schema=SCHEMA)
            store.write_table(
                rel, table, symbols=len(chunk), first_symbol=chunk[0], rejected_symbols=failed
            )
            log(
                f"bars {prefix}{adj} chunk {i // CHUNK} ({chunk[0]}..{chunk[-1]}): {len(rows)} rows"
                + (f", {len(failed)} rejected" if failed else "")
            )
    return files


def merge(store: ShockStore, rel: str = "bars/daily.parquet") -> None:
    """One sorted parquet from the chunks (bounded DuckDB; spills to the store's temp dir)."""
    if store.exists(rel):
        return
    con = store.connect()
    pattern = (store.root / "bars" / "chunks" / "*.parquet").as_posix()
    out = store.path(rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{pattern}') ORDER BY adj, symbol, session) "
        f"TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"source": "bars/chunks/*.parquet"})
