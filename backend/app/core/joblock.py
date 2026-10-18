"""One heavy job at a time.

Backtests, backfills, feature builds and research runs each read millions of bars through
DuckDB; run together on a memory-starved host they fail with allocation errors mid-way (three
jobs did on 2026-10-18). A lock file under the data directory serialises them: a second job
refuses to start, naming the holder, instead of competing. A lock whose owning process is gone
is stale and is taken over.
"""

import atexit
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

LOCK_NAME = ".heavy_job.lock"


class JobLockHeld(RuntimeError):
    pass


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def lock_path(data_dir: Path) -> Path:
    return Path(data_dir) / LOCK_NAME


def acquire(name: str, data_dir: Path) -> Path:
    path = lock_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            holder = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            holder = {}
        pid = int(holder.get("pid") or 0)
        if pid != os.getpid() and _alive(pid):
            raise JobLockHeld(
                f"another heavy job is running: {holder.get('job')} (pid {pid}, since "
                f"{holder.get('started_at')}); wait for it or stop it first"
            )
        path.unlink(missing_ok=True)  # stale: the owner is gone
    payload = {"job": name, "pid": os.getpid(), "started_at": datetime.now(UTC).isoformat()}
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    return path


def release(path: Path) -> None:
    try:
        holder = json.loads(path.read_text(encoding="utf-8"))
        if int(holder.get("pid") or 0) == os.getpid():
            path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


@contextmanager
def heavy_job(name: str, data_dir: Path) -> Iterator[None]:
    path = acquire(name, data_dir)
    try:
        yield
    finally:
        release(path)


def hold_heavy_job(name: str, data_dir: Path) -> None:
    """Acquire for the rest of the process (CLIs); released at interpreter exit."""
    path = acquire(name, data_dir)
    atexit.register(release, path)
