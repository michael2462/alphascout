"""The deterministic research gate. Claude's validated answer is mapped to pass / reject /
insufficient_data by fixed rules; anything that is not a clean, cited `pass` blocks the trade.
Shared by the backtest (Strategy B) and prospective shadow logging."""

from dataclasses import dataclass, field
from typing import Any

from app.research.config import ResearchConfig
from app.research.validate import Validation
from app.strategies.research_gate import INSUFFICIENT, PASS, REJECT

NO_RESEARCH_ITEMS = "no_research_items"
MODEL_PASS = "model_pass"  # noqa: S105 - a gate reason, not a secret
MODEL_REJECT = "model_reject"
MODEL_INSUFFICIENT = "model_insufficient"
BLOCKING_FLAG = "blocking_flag"
NO_RESEARCH_CITATION = "no_research_citation"
RESEARCH_ITEM_PREFIXES = ("N", "F")


@dataclass(frozen=True)
class GateDecision:
    gate: str  # PASS | REJECT | INSUFFICIENT
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)


def no_research_decision() -> GateDecision:
    """Fail closed without calling Claude: no qualifying news or filing evidence."""
    return GateDecision(INSUFFICIENT, NO_RESEARCH_ITEMS, {"called": False})


def gate_from_validation(v: Validation, cfg: ResearchConfig) -> GateDecision:
    out = v.output
    meta: dict[str, Any] = {"called": True, "validation_errors": list(v.errors)}
    if out is not None:
        meta.update(
            verdict=out.verdict,
            catalyst=out.catalyst.type,
            risk_flags=sorted({f.flag for f in out.risk_flags}),
            confidence=out.confidence,
            recognized_subject=out.recognized_subject,
            claims=len(out.claims),
        )
    if not v.ok:
        return GateDecision(INSUFFICIENT, f"validation:{v.reason}", meta)
    assert out is not None
    cites_research = any(
        e.startswith(RESEARCH_ITEM_PREFIXES) for c in out.claims for e in c.evidence_ids
    )
    meta["cites_research"] = cites_research
    if cfg.research_citation_required and out.verdict != "insufficient_data" and not cites_research:
        return GateDecision(INSUFFICIENT, NO_RESEARCH_CITATION, meta)
    if out.verdict == "insufficient_data":
        return GateDecision(INSUFFICIENT, MODEL_INSUFFICIENT, meta)
    if out.verdict == "reject":
        return GateDecision(REJECT, MODEL_REJECT, meta)
    if set(meta["risk_flags"]) & set(cfg.blocking_flags):
        return GateDecision(REJECT, BLOCKING_FLAG, meta)
    return GateDecision(PASS, MODEL_PASS, meta)
