"""Download the pinned Kronos-small and Tokenizer-base checkpoints into tools/kronos/.hf (ignored).

Prints the resolved revisions, local paths and sha256 of every weight file so they can be recorded
in the kronos-test-v1 protocol. Nothing else is downloaded.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

from huggingface_hub import HfApi, snapshot_download  # noqa: E402

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".hf"
PINS = {
    # model files were added 2025-06-30 (ac5c409); only README commits since. Pin the head seen 2026-10-20.
    "NeoQuasar/Kronos-small": "901c26c1332695a2a8f243eb2f37243a37bea320",
    # tokenizer: pinned to the revision resolved at fetch time (recorded below).
    "NeoQuasar/Kronos-Tokenizer-base": None,
}
PATTERNS = ["*.json", "*.safetensors", "*.md"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    api = HfApi()
    record: dict[str, dict[str, object]] = {}
    for repo, rev in PINS.items():
        resolved = rev or api.model_info(repo).sha
        local = Path(
            snapshot_download(repo, revision=resolved, cache_dir=str(CACHE), allow_patterns=PATTERNS)
        )
        files = {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)} for p in sorted(local.iterdir()) if p.is_file()}
        record[repo] = {"revision": resolved, "path": str(local), "files": files}
        print(repo, resolved, local)
        for name, meta in files.items():
            print(f"  {name:22s} {meta['bytes']:>12,d}  {meta['sha256']}")
    (HERE / ".hf" / "pins.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
