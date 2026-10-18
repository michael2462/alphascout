"""Historical bar storage: Parquet files, queried with DuckDB (no bars in Postgres).

Layout (hive-style, one file per symbol-year):
    {root}/bars/provider=alpaca/feed=sip/tf=5/adj=split/symbol=AAPL/2025.parquet

Writes merge with existing data (dedupe on bar start, newest fetch wins), then replace the file
atomically, so a crash mid-write never leaves a truncated file and re-running a backfill is
idempotent.
"""

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from app.core.clock import require_aware
from app.domain.market import Adjustment, Bar, Feed

# Every connection is bounded. DuckDB's default lets each connection claim 80% of RAM; several
# processes doing that on one host failed on small allocations (2026-10-18). Results do not
# depend on these settings: every query here is sorted explicitly.
DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2


def _connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads={DUCKDB_THREADS}")
    con.execute("SET preserve_insertion_order=false")
    return con


_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")

SCHEMA = pa.schema(
    [
        ("start", pa.timestamp("us", tz="UTC")),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.int64()),
        ("trade_count", pa.int64()),
        ("vwap", pa.float64()),
        ("received_at", pa.timestamp("us", tz="UTC")),
    ]
)


@dataclass(frozen=True, slots=True)
class SeriesKey:
    provider: str
    feed: Feed
    timeframe_minutes: int
    adjustment: Adjustment
    symbol: str

    def __post_init__(self) -> None:
        if not _SYMBOL.match(self.symbol):
            raise ValueError(f"invalid symbol for storage: {self.symbol!r}")
        if not re.match(r"^[a-z0-9_]+$", self.provider):
            raise ValueError(f"invalid provider name: {self.provider!r}")

    def directory(self, root: Path) -> Path:
        return (
            root
            / "bars"
            / f"provider={self.provider}"
            / f"feed={self.feed.value}"
            / f"tf={self.timeframe_minutes}"
            / f"adj={self.adjustment.value}"
            / f"symbol={self.symbol}"
        )


@dataclass(frozen=True, slots=True)
class CoverageRow:
    provider: str
    feed: str
    timeframe_minutes: int
    adjustment: str
    symbol: str
    first_start: datetime
    last_start: datetime
    rows: int
    received_at: datetime  # newest fetch time across the series


class ParquetBarStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, key: SeriesKey, bars: Iterable[Bar], received_at: datetime) -> int:
        """Merge bars into storage. Returns the number of rows written (after dedupe)."""
        received_at = require_aware(received_at).astimezone(UTC)
        by_year: dict[int, list[Bar]] = {}
        for b in bars:
            if b.symbol != key.symbol or b.timeframe_minutes != key.timeframe_minutes:
                raise ValueError("bar does not belong to this series")
            by_year.setdefault(b.start.year, []).append(b)

        written = 0
        directory = key.directory(self.root)
        directory.mkdir(parents=True, exist_ok=True)
        for year, items in by_year.items():
            path = directory / f"{year}.parquet"
            new = _to_table(items, received_at)
            if path.exists():
                merged = pa.concat_tables([pq.read_table(path, schema=SCHEMA), new])
            else:
                merged = new
            merged = _dedupe_keep_latest(merged)
            tmp = path.with_suffix(".parquet.tmp")
            pq.write_table(merged, tmp, compression="zstd")
            os.replace(tmp, path)
            written += new.num_rows
        return written

    def read(self, key: SeriesKey, start: datetime, end: datetime) -> list[Bar]:
        """Bars with start in [start, end), ascending."""
        directory = key.directory(self.root)
        if not any(directory.glob("*.parquet")):
            return []
        glob = (directory / "*.parquet").as_posix()
        with _connect() as con:
            con.execute("SET TimeZone='UTC'")
            table = con.execute(
                "SELECT start, open, high, low, close, volume, trade_count, vwap "
                "FROM read_parquet(?) WHERE start >= ? AND start < ? ORDER BY start",
                [glob, require_aware(start), require_aware(end)],
            ).to_arrow_table()
        return [
            Bar(symbol=key.symbol, timeframe_minutes=key.timeframe_minutes, **row)
            for row in table_rows(table)
        ]

    def starts(self, key: SeriesKey, start: datetime, end: datetime) -> list[datetime]:
        """Stored bar starts in [start, end), ascending: cheap input for gap reports."""
        directory = key.directory(self.root)
        if not any(directory.glob("*.parquet")):
            return []
        glob = (directory / "*.parquet").as_posix()
        with _connect() as con:
            con.execute("SET TimeZone='UTC'")
            table = con.execute(
                "SELECT start FROM read_parquet(?) WHERE start >= ? AND start < ? ORDER BY start",
                [glob, require_aware(start), require_aware(end)],
            ).to_arrow_table()
        return [v.astimezone(UTC) for v in table.column("start").to_pylist()]

    def coverage(self) -> list[CoverageRow]:
        files = list((self.root / "bars").glob("**/*.parquet"))
        if not files:
            return []
        glob = (self.root / "bars" / "**" / "*.parquet").as_posix()
        with _connect() as con:
            con.execute("SET TimeZone='UTC'")
            table = con.execute(
                "SELECT provider, feed, tf::INTEGER AS tf, adj, symbol, "
                "min(start) AS first_start, max(start) AS last_start, count(*) AS n, "
                "max(received_at) AS received_at "
                "FROM read_parquet(?, hive_partitioning=true) "
                "GROUP BY ALL ORDER BY provider, feed, tf, adj, symbol",
                [glob],
            ).to_arrow_table()
        return [
            CoverageRow(
                provider=str(r["provider"]),
                feed=str(r["feed"]),
                timeframe_minutes=int(r["tf"]),  # type: ignore[call-overload]
                adjustment=str(r["adj"]),
                symbol=str(r["symbol"]),
                first_start=r["first_start"].astimezone(UTC),  # type: ignore[attr-defined]
                last_start=r["last_start"].astimezone(UTC),  # type: ignore[attr-defined]
                rows=int(r["n"]),  # type: ignore[call-overload]
                received_at=r["received_at"].astimezone(UTC),  # type: ignore[attr-defined]
            )
            for r in table_rows(table)
        ]


def table_rows(table: pa.Table) -> list[dict[str, object]]:
    """Arrow -> Python rows. Going through Arrow yields UTC-aware datetimes without pytz."""
    rows: list[dict[str, object]] = table.to_pylist()
    return rows


def _to_table(bars: list[Bar], received_at: datetime) -> pa.Table:
    return pa.Table.from_pylist(
        [
            {
                "start": b.start,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "trade_count": b.trade_count,
                "vwap": b.vwap,
                "received_at": received_at,
            }
            for b in bars
        ],
        schema=SCHEMA,
    )


def _dedupe_keep_latest(table: pa.Table) -> pa.Table:
    """One row per bar start; the most recently received version wins."""
    with _connect() as con:
        con.register("t", table)
        result: pa.Table = con.execute(
            "SELECT * EXCLUDE (rn) FROM ("
            "  SELECT *, row_number() OVER (PARTITION BY start ORDER BY received_at DESC) AS rn"
            "  FROM t) WHERE rn = 1 ORDER BY start"
        ).to_arrow_table()
    return result.cast(SCHEMA)
