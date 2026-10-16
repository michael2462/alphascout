"""Deterministic identifiers for idempotency (spec section 22).

The same trading intent always maps to the same id, so retries, reconnects and restarts can
detect that an intent was already acted upon instead of creating a duplicate position.
"""

import hashlib
from datetime import UTC, date, datetime
from typing import Literal

from app.core.clock import require_aware

OrderRole = Literal["entry", "stop", "exit", "flatten"]


def trade_intent_id(
    strategy_version: str,
    variant: str,
    symbol: str,
    session_date: date,
    signal_bar_ts: datetime,
) -> str:
    ts = require_aware(signal_bar_ts).astimezone(UTC).isoformat()
    key = "|".join(
        [strategy_version, variant, symbol.strip().upper(), session_date.isoformat(), ts]
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def client_order_id(intent_id: str, role: OrderRole, attempt: int = 0) -> str:
    """Broker client_order_id derived from the intent.

    `attempt` is bumped only after the previous attempt is confirmed terminal at the broker,
    never blindly.
    """
    digest = hashlib.sha256(f"{intent_id}|{role}|{attempt}".encode()).hexdigest()[:32]
    return f"as-{digest}"
