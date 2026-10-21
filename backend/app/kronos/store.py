"""The kronos-test-v1 store: the write-once, hashed research store under
`data/research/kronos`, plus registration of files produced by the GPU runner (which runs in
another environment and cannot write the manifest itself)."""

from pathlib import Path
from typing import Any

from app.shock.store import ShockStore, WriteOnceError, sha256_file


class KronosStore(ShockStore):
    def __init__(self, data_dir: Path) -> None:
        super().__init__(data_dir, "kronos")

    def record_external(self, rel: str, **extra: Any) -> dict[str, Any]:
        """Record a file the runner wrote (sha256, size). Refuses if already recorded."""
        path = self.path(rel)
        if not path.exists():
            raise FileNotFoundError(rel)
        if rel in self.manifest()["files"]:
            raise WriteOnceError(f"{rel} is already recorded in the manifest")
        self._record(rel, path, None, {"source": "tools/kronos/run_forecasts.py", **extra})
        return {"rel": rel, "sha256": sha256_file(path)}
