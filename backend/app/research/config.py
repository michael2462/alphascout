"""Research gate configuration. Everything that can change a verdict is in `ResearchConfig` and
its hash: model, effort, token cap, bundle spec, prompt and schema files (by content hash), the
anonymizer version and the deterministic gate rules."""

import hashlib
from datetime import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.repositories import canonical_hash

PROMPT_DIR = Path(__file__).parent / "prompt"
BUNDLE_SPEC = "orb-gate-bundle-v2"  # v2: mask-v2 (bundles are cached by spec)
ANONYMIZER_VERSION = "mask-v2"


def file_sha256(name: str) -> str:
    return hashlib.sha256((PROMPT_DIR / name).read_bytes()).hexdigest()


class ResearchConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = "orb-gate-v2"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high"] = "medium"
    # Adaptive thinking counts toward max_tokens; a truncated answer fails closed, so the cap
    # is generous (only tokens actually produced are billed).
    max_tokens: int = Field(default=16_000, ge=1_000)
    cutoff_et: time = time(8, 0)
    availability_buffer_s: int = 120
    news_lookback_h: int = 72
    news_max_items: int = 12
    news_headline_chars: int = 200
    news_summary_chars: int = 600
    roundup_min_tickers: int = 5
    filings_lookback_days: int = 30
    filings_max_items: int = 6
    context_symbols: tuple[str, ...] = ("SPY", "QQQ")
    context_sessions: int = 20
    # Deterministic override: a model "pass" with any of these flags becomes "reject".
    blocking_flags: tuple[str, ...] = (
        "offering_or_dilution",
        "trading_halt",
        "mna_pinned",
        "going_concern",
    )
    # v2 (veto mode): a pass or reject must cite at least one SUBJECT-specific news or filing
    # item, so every verdict rests on reviewed research evidence, never on price data alone.
    research_citation_required: bool = True
    prompt_file: str = "orb_gate_v2.md"
    schema_file: str = "orb_gate_v1.schema.json"
    probe_prompt_file: str = "orb_probe_v1.md"
    probe_schema_file: str = "orb_probe_v1.schema.json"

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.model_dump(mode="json"),
            "bundle_spec": BUNDLE_SPEC,
            "anonymizer": ANONYMIZER_VERSION,
            "prompt_sha256": file_sha256(self.prompt_file),
            "schema_sha256": file_sha256(self.schema_file),
        }

    @property
    def config_hash(self) -> str:
        return canonical_hash(self.snapshot())

    def probe_snapshot(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "effort": self.effort,
            "max_tokens": self.max_tokens,
            "bundle_spec": BUNDLE_SPEC,
            "anonymizer": ANONYMIZER_VERSION,
            "prompt_sha256": file_sha256(self.probe_prompt_file),
            "schema_sha256": file_sha256(self.probe_schema_file),
        }

    @property
    def probe_hash(self) -> str:
        return canonical_hash(self.probe_snapshot())


# Frozen prompt versions. v1 (approve mode) is kept for comparison only; v2 (veto mode) is the
# current gate. Their hashes are recorded in docs/M4_PLAN.md when frozen.
V1 = ResearchConfig(
    name="orb-gate-v1", prompt_file="orb_gate_v1.md", research_citation_required=False
)
V2 = ResearchConfig()
VERSIONS = {"v1": V1, "v2": V2}
