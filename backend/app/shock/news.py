"""Universe-wide Benzinga news via Alpaca, one month per file (phase 1a, step 5).

Every item created in the window is stored with both timestamps. The text returned is the
item's latest version, so an item edited after a decision cutoff can never be trusted at that
cutoff: classification drops it and the coverage report counts how often that happens. The
pull walks UTC days (about 20 pages a day) and writes a month only when it is complete, so a
restart resumes at the first missing month with bounded memory.
"""

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import pyarrow as pa

from app.market_data.alpaca import parse_ts
from app.shock.store import ShockStore

PAGE_LIMIT: Final = 50
SCHEMA: Final = pa.schema(
    [
        ("id", pa.int64()),
        ("created_at", pa.timestamp("us", tz="UTC")),
        ("updated_at", pa.timestamp("us", tz="UTC")),
        ("headline", pa.string()),
        ("summary", pa.string()),
        ("author", pa.string()),
        ("source", pa.string()),
        ("url", pa.string()),
        ("symbols", pa.list_(pa.string())),
        ("n_symbols", pa.int32()),
    ]
)
Pager = Callable[[str, dict[str, Any]], Iterable[dict[str, Any]]]


def _row(raw: dict[str, Any]) -> dict[str, Any]:
    syms = [str(s) for s in (raw.get("symbols") or [])]
    return {
        "id": int(raw["id"]),
        "created_at": parse_ts(str(raw["created_at"])),
        "updated_at": parse_ts(str(raw["updated_at"])),
        "headline": str(raw.get("headline") or ""),
        "summary": str(raw.get("summary") or ""),
        "author": str(raw.get("author") or ""),
        "source": str(raw.get("source") or ""),
        "url": str(raw.get("url") or ""),
        "symbols": syms,
        "n_symbols": len(syms),
    }


def fetch_day(pager: Pager, day: date) -> list[dict[str, Any]]:
    start = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
    end = start + timedelta(days=1)
    params = {
        "start": start.isoformat().replace("+00:00", "Z"),
        "end": (end - timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
        "limit": PAGE_LIMIT,
        "sort": "asc",
        "include_content": "false",
    }
    out = []
    for page in pager("/v1beta1/news", params):
        for raw in page.get("news") or []:
            r = _row(raw)
            if start <= r["created_at"] < end:
                out.append(r)
    return out


def months(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def pull(
    store: ShockStore,
    pager: Pager,
    start: date,
    end: date,
    log: Callable[[str], None] = print,
) -> list[str]:
    files = []
    for y, m in months(start, end):
        rel = f"news/{y:04d}-{m:02d}.parquet"
        files.append(rel)
        if store.exists(rel):
            continue
        first = max(start, date(y, m, 1))
        nxt = date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1)
        last = min(end, nxt - timedelta(days=1))
        rows: list[dict[str, Any]] = []
        seen: set[int] = set()
        day = first
        while day <= last:
            for r in fetch_day(pager, day):
                if r["id"] not in seen:
                    seen.add(r["id"])
                    rows.append(r)
            day += timedelta(days=1)
        store.write_table(
            rel, pa.Table.from_pylist(rows, schema=SCHEMA), first=str(first), last=str(last)
        )
        log(f"news {y:04d}-{m:02d}: {len(rows)} items")
    return files
