"""Pilot / shadow reporting from stored calls and gates (no API calls)."""

import statistics
from collections import Counter
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import ResearchCall, ResearchGate


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def scope_report(
    sessions: sessionmaker[Session],
    scope: str,
    config_hash: str,
    keys: list[tuple[str, Any]] | None = None,
) -> dict[str, Any]:
    with sessions() as s:
        calls = s.scalars(select(ResearchCall).where(ResearchCall.budget_scope == scope)).all()
        gates_q = select(ResearchGate).where(ResearchGate.config_hash == config_hash)
        gates = [
            g for g in s.scalars(gates_q) if keys is None or (g.symbol, g.session) in set(keys)
        ]
    by_purpose: dict[str, list[ResearchCall]] = {}
    for c in calls:
        by_purpose.setdefault(c.purpose, []).append(c)
    out: dict[str, Any] = {
        "scope": scope,
        "spent_usd": str(sum((c.cost_usd for c in calls), Decimal(0))),
    }
    for purpose, cs in sorted(by_purpose.items()):
        ok = [c for c in cs if c.status == "ok"]
        out[purpose] = {
            "calls": len(cs),
            "errors": len(cs) - len(ok),
            "cost_usd": str(sum((c.cost_usd for c in cs), Decimal(0))),
            "cost_per_call_mean": round(statistics.fmean(float(c.cost_usd) for c in ok), 5)
            if ok
            else None,
            "cost_per_call_p90": _pct([float(c.cost_usd) for c in ok], 0.9),
            "input_tokens_mean": round(statistics.fmean(c.input_tokens for c in ok))
            if ok
            else None,
            "cache_read_tokens_mean": round(statistics.fmean(c.cache_read_tokens for c in ok))
            if ok
            else None,
            "cache_write_tokens_mean": round(statistics.fmean(c.cache_write_tokens for c in ok))
            if ok
            else None,
            "output_tokens_mean": round(statistics.fmean(c.output_tokens for c in ok))
            if ok
            else None,
            "output_tokens_p90": _pct([float(c.output_tokens) for c in ok], 0.9),
            "latency_ms_p50": _pct([float(c.latency_ms) for c in ok if c.latency_ms], 0.5),
            "latency_ms_p90": _pct([float(c.latency_ms) for c in ok if c.latency_ms], 0.9),
            "latency_ms_max": max((c.latency_ms or 0 for c in ok), default=None),
            "models_served": dict(Counter(c.model_served for c in ok)),
            "stop_reasons": dict(Counter(c.stop_reason for c in ok)),
        }
    out["gates"] = {
        "symbol_days": len(gates),
        "gate": dict(Counter(g.gate for g in gates)),
        "reason": dict(Counter(g.reason for g in gates)),
        "called": sum(bool(g.metadata_.get("called")) for g in gates),
        "validation_failures": sum(g.reason.startswith("validation:") for g in gates),
        "recognized_subject": sum(bool(g.metadata_.get("recognized_subject")) for g in gates),
        "verdict": dict(
            Counter(g.metadata_.get("verdict") for g in gates if g.metadata_.get("called"))
        ),
        "catalyst": dict(
            Counter(g.metadata_.get("catalyst") for g in gates if g.metadata_.get("called"))
        ),
        "confidence": dict(
            Counter(g.metadata_.get("confidence") for g in gates if g.metadata_.get("called"))
        ),
        "contaminated": sum(g.contaminated for g in gates),
    }
    return out


def projection(report: dict[str, Any], symbol_days: int) -> dict[str, Any]:
    """Projected cost of gating `symbol_days` symbol-days from the pilot's measured rates."""
    g = report["gates"]
    n = g["symbol_days"] or 1
    call_rate = g["called"] / n
    per_call = report.get("gate", {}).get("cost_per_call_mean") or 0.0
    calls = round(symbol_days * call_rate)
    sync = calls * per_call
    return {
        "symbol_days": symbol_days,
        "call_rate": round(call_rate, 3),
        "expected_calls": calls,
        "cost_per_call_sync_usd": per_call,
        "projected_sync_usd": round(sync, 2),
        "projected_batch_usd": round(sync * 0.5, 2),
    }
