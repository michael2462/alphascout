"""Raw bars for mim-test-v1: SIP 1-minute and daily bars for the instruments, pulled once,
stored write-once month by month (minutes) and in one file (daily). Nothing here looks at a
return; the store is the immutable input of the gated steps.
"""

from collections.abc import Callable, Iterable, Sequence
from datetime import date
from typing import Any, Final

import pyarrow as pa

from app.market_data.alpaca import parse_ts
from app.shock.bars import SCHEMA as DAILY_SCHEMA
from app.shock.bars import session_of
from app.shock.store import ShockStore

PAGE_LIMIT: Final = 10_000
MINUTE_SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("ts", pa.timestamp("us", tz="UTC")),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        ("trade_count", pa.int64()),
        ("vwap", pa.float64()),
    ]
)
Pager = Callable[[str, dict[str, Any]], Iterable[dict[str, Any]]]


def months(start: date, end: date) -> list[tuple[int, int]]:
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _month_bounds(y: int, m: int) -> tuple[str, str]:
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    first = f"{y:04d}-{m:02d}-01T00:00:00Z"
    last = f"{ny:04d}-{nm:02d}-01T00:00:00Z"
    return first, last


def pull_minutes(
    store: ShockStore,
    pager: Pager,
    symbols: Sequence[str],
    start: date,
    end: date,
    log: Callable[[str], None] = print,
) -> None:
    for y, m in months(start, end):
        rel = f"bars/minute/{y:04d}-{m:02d}.parquet"
        if store.exists(rel):
            continue
        lo, hi = _month_bounds(y, m)
        rows: list[dict[str, Any]] = []
        for page in pager(
            "/v2/stocks/bars",
            {
                "symbols": ",".join(symbols),
                "timeframe": "1Min",
                "start": lo,
                "end": hi,
                "feed": "sip",
                "adjustment": "raw",
                "limit": PAGE_LIMIT,
            },
        ):
            for sym, bars in (page.get("bars") or {}).items():
                for b in bars:
                    ts = parse_ts(str(b["t"]))
                    if not (lo[:10] <= ts.date().isoformat() < hi[:10]):
                        continue  # the end bound is inclusive at Alpaca; keep months disjoint
                    rows.append(
                        {
                            "symbol": sym,
                            "ts": ts,
                            "open": float(b["o"]),
                            "high": float(b["h"]),
                            "low": float(b["l"]),
                            "close": float(b["c"]),
                            "volume": float(b["v"]),
                            "trade_count": int(b.get("n") or 0),
                            "vwap": float(b.get("vw") or 0.0),
                        }
                    )
        rows.sort(key=lambda r: (r["symbol"], r["ts"]))
        store.write_table(
            rel, pa.Table.from_pylist(rows, schema=MINUTE_SCHEMA), month=f"{y}-{m:02d}"
        )
        log(f"minutes {y:04d}-{m:02d}: {len(rows)} bars")


def pull_daily(
    store: ShockStore,
    pager: Pager,
    symbols: Sequence[str],
    start: date,
    end: date,
    rel: str = "bars/daily.parquet",
) -> None:
    if store.exists(rel):
        return
    rows: list[dict[str, Any]] = []
    for page in pager(
        "/v2/stocks/bars",
        {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": f"{start.isoformat()}T00:00:00-05:00",
            "end": f"{end.isoformat()}T23:59:59-04:00",
            "feed": "sip",
            "adjustment": "raw",
            "limit": PAGE_LIMIT,
        },
    ):
        for sym, bars in (page.get("bars") or {}).items():
            for b in bars:
                s = session_of(str(b["t"]))
                if not (start <= s <= end):
                    continue
                rows.append(
                    {
                        "symbol": sym,
                        "session": s,
                        "open": float(b["o"]),
                        "high": float(b["h"]),
                        "low": float(b["l"]),
                        "close": float(b["c"]),
                        "volume": float(b["v"]),
                        "trade_count": int(b.get("n") or 0),
                        "vwap": float(b.get("vw") or 0.0),
                        "adj": "raw",
                    }
                )
    rows.sort(key=lambda r: (r["symbol"], r["session"]))
    store.write_table(rel, pa.Table.from_pylist(rows, schema=DAILY_SCHEMA))
