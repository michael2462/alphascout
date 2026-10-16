"""Audit event writer: every important event goes to the append-only `events` table and to
the structured log, with the same searchable identifiers."""

from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Event, Severity
from app.db.repositories import EventRepository
from app.obs.logging import get_logger, redact_value

_log = get_logger("audit")


def record_event(
    session: Session,
    type: str,
    severity: Severity,
    source: str,
    *,
    message: str | None = None,
    symbol: str | None = None,
    trade_intent_id: str | None = None,
    order_id: str | None = None,
    experiment_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> Event:
    safe_payload: dict[str, Any] = redact_value(payload or {})
    ev = EventRepository(session).append(
        type,
        severity,
        source,
        message=message,
        symbol=symbol,
        trade_intent_id=trade_intent_id,
        order_id=order_id,
        experiment_id=experiment_id,
        payload=safe_payload,
    )
    _log.log(
        _LEVELS[severity],
        type,
        source=source,
        message=message,
        symbol=symbol,
        trade_intent_id=trade_intent_id,
        order_id=order_id,
        experiment_id=experiment_id,
        payload=safe_payload,
        event_id=ev.id,
    )
    return ev


_LEVELS = {
    Severity.DEBUG: 10,
    Severity.INFO: 20,
    Severity.WARNING: 30,
    Severity.ERROR: 40,
    Severity.CRITICAL: 50,
}
