"""Read-only research endpoints: configuration and spend, stored gates, and one gate with its
exact bundle, Claude's structured answer and the call record (tokens, cost, latency, model)."""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config.settings import Settings
from app.db.models import ResearchBundle, ResearchCall, ResearchGate
from app.research import pricing
from app.research.config import BUNDLE_SPEC, ResearchConfig


class ResearchStatusOut(BaseModel):
    research_configured: bool
    filings_configured: bool
    model: str
    effort: str
    config_hash: str
    prompt_sha256: str
    schema_sha256: str
    bundle_spec: str
    prices: list[dict[str, Any]]
    spend_by_scope: dict[str, str]
    gates: dict[str, dict[str, int]]  # mode -> gate -> count (current config)
    latest_prospective_session: date | None


class GateOut(BaseModel):
    symbol: str
    session: date
    mode: str
    contaminated: bool
    gate: str
    reason: str
    verdict: str | None
    catalyst: str | None
    confidence: str | None
    recognized_subject: bool | None
    model_served: str | None
    cost_usd: str | None
    latency_ms: int | None
    created_at: datetime


class GateDetailOut(GateOut):
    config_hash: str
    bundle_hash: str
    bundle: dict[str, Any]
    answer: dict[str, Any] | None
    validation_errors: list[str]
    call: dict[str, Any] | None


def research_status(s: Session, settings: Settings) -> ResearchStatusOut:
    cfg = ResearchConfig(model=settings.research_model)
    snap = cfg.snapshot()
    spend = dict(
        s.execute(
            select(ResearchCall.budget_scope, func.sum(ResearchCall.cost_usd)).group_by(
                ResearchCall.budget_scope
            )
        ).all()
    )
    counts: dict[str, dict[str, int]] = {}
    for mode, gate, n in s.execute(
        select(ResearchGate.mode, ResearchGate.gate, func.count())
        .where(ResearchGate.config_hash == cfg.config_hash)
        .group_by(ResearchGate.mode, ResearchGate.gate)
    ):
        counts.setdefault(mode, {})[gate] = n
    latest = s.scalar(
        select(func.max(ResearchGate.session)).where(ResearchGate.mode == "prospective")
    )
    return ResearchStatusOut(
        research_configured=settings.research_configured,
        filings_configured=settings.filings_configured,
        model=cfg.model,
        effort=cfg.effort,
        config_hash=cfg.config_hash,
        prompt_sha256=snap["prompt_sha256"],
        schema_sha256=snap["schema_sha256"],
        bundle_spec=BUNDLE_SPEC,
        prices=pricing.table(),
        spend_by_scope={k: str(Decimal(v or 0)) for k, v in sorted(spend.items())},
        gates=counts,
        latest_prospective_session=latest,
    )


def _gate_out(g: ResearchGate, call: ResearchCall | None) -> dict[str, Any]:
    m = g.metadata_ or {}
    return {
        "symbol": g.symbol,
        "session": g.session,
        "mode": g.mode,
        "contaminated": g.contaminated,
        "gate": g.gate,
        "reason": g.reason,
        "verdict": m.get("verdict"),
        "catalyst": m.get("catalyst"),
        "confidence": m.get("confidence"),
        "recognized_subject": m.get("recognized_subject"),
        "model_served": call.model_served if call else None,
        "cost_usd": str(call.cost_usd) if call else None,
        "latency_ms": call.latency_ms if call else None,
        "created_at": g.created_at,
    }


def list_gates(s: Session, mode: str | None, session: date | None, limit: int) -> list[GateOut]:
    q = select(ResearchGate, ResearchCall).outerjoin(
        ResearchCall, ResearchCall.id == ResearchGate.call_id
    )
    if mode:
        q = q.where(ResearchGate.mode == mode)
    if session:
        q = q.where(ResearchGate.session == session)
    q = q.order_by(ResearchGate.session.desc(), ResearchGate.symbol).limit(limit)
    return [GateOut(**_gate_out(g, c)) for g, c in s.execute(q).all()]


def gate_detail(s: Session, symbol: str, session: date) -> GateDetailOut | None:
    row = s.execute(
        select(ResearchGate, ResearchCall)
        .outerjoin(ResearchCall, ResearchCall.id == ResearchGate.call_id)
        .where(ResearchGate.symbol == symbol, ResearchGate.session == session)
        .order_by(ResearchGate.created_at.desc())
    ).first()
    if row is None:
        return None
    g, c = row
    bundle = s.get(ResearchBundle, (symbol, session, BUNDLE_SPEC))
    answer = None
    if c is not None and c.response:
        text = "".join(
            b.get("text", "") for b in c.response.get("content", []) if b.get("type") == "text"
        )
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {"unparsed": text[:2000]}
    call = None
    if c is not None:
        call = {
            "id": c.id,
            "model_requested": c.model_requested,
            "model_served": c.model_served,
            "request_id": c.request_id,
            "mode": c.mode,
            "status": c.status,
            "stop_reason": c.stop_reason,
            "input_tokens": c.input_tokens,
            "output_tokens": c.output_tokens,
            "cache_read_tokens": c.cache_read_tokens,
            "cache_write_tokens": c.cache_write_tokens,
            "cost_usd": str(c.cost_usd),
            "price_version": c.price_version,
            "latency_ms": c.latency_ms,
            "created_at": c.created_at.isoformat(),
        }
    return GateDetailOut(
        **_gate_out(g, c),
        config_hash=g.config_hash,
        bundle_hash=g.bundle_hash,
        bundle=bundle.payload if bundle else {},
        answer=answer,
        validation_errors=list((g.metadata_ or {}).get("validation_errors", [])),
        call=call,
    )
