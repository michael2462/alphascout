"""Write-once, hashed storage under `data/research/shock/`.

Every file is written exactly once and its sha256, row count and write time are appended to
`manifest.json`. A second write to the same path is an error, so a rebuild cannot silently
replace raw data: the caller must choose a new directory. DuckDB connections are bounded like
the bar store's (memory limit, two threads, spill to a local temp directory).
"""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

DUCKDB_MEMORY_LIMIT: Final = "1GB"
DUCKDB_THREADS: Final = 2


class WriteOnceError(FileExistsError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class ShockStore:
    def __init__(self, data_dir: Path, name: str = "shock") -> None:
        self.root = Path(data_dir) / "research" / name
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"

    # -- manifest -----------------------------------------------------------------------------

    def manifest(self) -> dict[str, Any]:
        if not self.manifest_path.exists():
            return {"files": {}}
        loaded: dict[str, Any] = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        return loaded

    def _record(self, rel: str, path: Path, rows: int | None, extra: dict[str, Any]) -> None:
        m = self.manifest()
        if rel in m["files"]:
            raise WriteOnceError(f"{rel} is already recorded in the manifest")
        m["files"][rel] = {
            "sha256": sha256_file(path),
            "bytes": path.stat().st_size,
            "rows": rows,
            "written_at": datetime.now(UTC).isoformat(),
            **extra,
        }
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(m, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.manifest_path)

    def set_meta(self, key: str, value: Any) -> None:
        m = self.manifest()
        m.setdefault("meta", {})[key] = value
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(m, indent=2, sort_keys=True, default=str), encoding="utf-8")
        tmp.replace(self.manifest_path)

    # -- files --------------------------------------------------------------------------------

    def path(self, rel: str) -> Path:
        return self.root / rel

    def exists(self, rel: str) -> bool:
        return rel in self.manifest()["files"] and self.path(rel).exists()

    def write_table(self, rel: str, table: pa.Table, **extra: Any) -> Path:
        path = self.path(rel)
        if path.exists() or rel in self.manifest()["files"]:
            raise WriteOnceError(f"{rel} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        pq.write_table(table, tmp, compression="zstd")
        tmp.replace(path)
        self._record(rel, path, table.num_rows, extra)
        return path

    def write_json(self, rel: str, payload: Any, **extra: Any) -> Path:
        path = self.path(rel)
        if path.exists() or rel in self.manifest()["files"]:
            raise WriteOnceError(f"{rel} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True, default=str), encoding="utf-8")
        tmp.replace(path)
        rows = len(payload) if isinstance(payload, list | dict) else None
        self._record(rel, path, rows, extra)
        return path

    def write_bytes(self, rel: str, blob: bytes, **extra: Any) -> Path:
        path = self.path(rel)
        if path.exists() or rel in self.manifest()["files"]:
            raise WriteOnceError(f"{rel} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)
        self._record(rel, path, None, extra)
        return path

    def write_text(self, rel: str, text: str, **extra: Any) -> Path:
        path = self.path(rel)
        if path.exists() or rel in self.manifest()["files"]:
            raise WriteOnceError(f"{rel} already exists")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self._record(rel, path, None, extra)
        return path

    def retract(self, rel: str, why: str) -> None:
        """Remove a recorded file and log the correction (sha256, time, reason) in the
        manifest. The only sanctioned way to replace a derived file; raw data is never
        retracted after anything was derived from it."""
        m = self.manifest()
        info = m["files"].pop(rel)
        self.path(rel).unlink(missing_ok=True)
        m.setdefault("meta", {}).setdefault("corrections", []).append(
            {
                "at": datetime.now(UTC).isoformat(),
                "file": rel,
                "sha256_removed": info["sha256"],
                "why": why,
            }
        )
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(m, indent=2, sort_keys=True, default=str), encoding="utf-8")
        tmp.replace(self.manifest_path)

    def read_table(self, rel: str) -> pa.Table:
        return pq.read_table(self.path(rel))

    def verify(self) -> list[str]:
        """Paths whose current sha256 differs from the manifest (or that are missing)."""
        bad = []
        for rel, info in self.manifest()["files"].items():
            p = self.path(rel)
            if not p.exists() or sha256_file(p) != info["sha256"]:
                bad.append(rel)
        return bad

    # -- duckdb -------------------------------------------------------------------------------

    def connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
        con.execute(f"SET threads={DUCKDB_THREADS}")
        con.execute("SET preserve_insertion_order=false")
        tmp = self.root / ".duckdb_tmp"
        tmp.mkdir(exist_ok=True)
        con.execute(f"SET temp_directory='{tmp.as_posix()}'")
        return con
