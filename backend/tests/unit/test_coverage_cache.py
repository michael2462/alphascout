"""CoverageCache: requests never wait on a rescan after the first load."""

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.api.main import CoverageCache
from app.market_data.parquet_store import CoverageRow, ParquetBarStore

T = datetime(2026, 10, 15, 13, 30, tzinfo=UTC)


def row(n: int) -> CoverageRow:
    return CoverageRow("alpaca", "sip", 5, "split", "AAPL", T, T, n, T)


class SlowStore(ParquetBarStore):
    def __init__(self) -> None:
        super().__init__(Path("unused"))
        self.calls = 0
        self.release = threading.Event()

    def coverage(self) -> list[CoverageRow]:
        self.calls += 1
        if self.calls > 1:
            self.release.wait(5)  # a slow rescan
        return [row(self.calls)]


def test_stale_value_is_served_while_refreshing() -> None:
    store = SlowStore()
    cache = CoverageCache(store, ttl_s=0.0)
    assert cache.get()[0].rows == 1  # first load blocks once

    started = time.monotonic()
    assert cache.get()[0].rows == 1  # stale, returned at once; refresh starts in background
    assert cache.get()[0].rows == 1  # still stale; no second refresh thread
    assert time.monotonic() - started < 0.5

    store.release.set()
    deadline = time.monotonic() + 5
    while cache.get()[0].rows == 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert cache.get()[0].rows == 2
    assert store.calls <= 3


def test_unreadable_store_reports_no_data() -> None:
    class Broken(ParquetBarStore):
        def coverage(self) -> list[CoverageRow]:
            raise OSError("disk gone")

    assert CoverageCache(Broken(Path("unused"))).get() == []
