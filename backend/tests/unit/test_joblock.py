"""Heavy-job lock: one job at a time, stale locks taken over, bounded DuckDB connections."""

import json
import os
from pathlib import Path

import pytest

from app.core.joblock import JobLockHeld, acquire, heavy_job, lock_path, release
from app.market_data.parquet_store import DUCKDB_MEMORY_LIMIT, DUCKDB_THREADS, _connect


def test_lock_is_exclusive_while_held_and_released_after(tmp_path: Path) -> None:
    with heavy_job("a", tmp_path):
        holder = json.loads(lock_path(tmp_path).read_text(encoding="utf-8"))
        assert holder["job"] == "a" and holder["pid"] == os.getpid()
        # The same process re-acquiring is allowed (re-entrant for CLIs that nest helpers).
        p = acquire("a-again", tmp_path)
        release(p)
    assert not lock_path(tmp_path).exists()


def test_live_foreign_lock_refuses_and_stale_lock_is_taken_over(tmp_path: Path) -> None:
    path = lock_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # A lock owned by a process that no longer exists is stale.
    path.write_text(
        json.dumps({"job": "old", "pid": 2_147_483_000, "started_at": "x"}), encoding="utf-8"
    )
    p = acquire("new", tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["job"] == "new"
    release(p)
    # A lock owned by a live foreign process (simulated with our parent pid) is honoured.
    live = os.getppid()
    if live > 0 and live != os.getpid():
        path.write_text(
            json.dumps({"job": "other", "pid": live, "started_at": "x"}), encoding="utf-8"
        )
        with pytest.raises(JobLockHeld, match="other"):
            acquire("mine", tmp_path)
        path.unlink()


def test_duckdb_connections_are_bounded() -> None:
    with _connect() as con:
        limit = con.execute("SELECT current_setting('memory_limit')").fetchone()
        threads = con.execute("SELECT current_setting('threads')").fetchone()
        order = con.execute("SELECT current_setting('preserve_insertion_order')").fetchone()
    # DuckDB reports "1GB" as about 953.6 MiB.
    assert limit and DUCKDB_MEMORY_LIMIT == "1GB"
    value, unit = limit[0].split()
    assert unit.upper().startswith("MIB") and 900 <= float(value) <= 1100
    assert threads and int(threads[0]) == DUCKDB_THREADS
    assert order and str(order[0]).lower() == "false"
