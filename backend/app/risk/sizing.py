"""Position sizing and portfolio limits. Pure: no I/O, no clock."""

import math
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RiskConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    initial_capital: Decimal = Field(default=Decimal("3000"), ge=1000, le=5000)
    risk_per_trade: float = Field(default=0.0025, gt=0, le=0.02)  # of start-of-day equity
    max_positions: int = Field(default=2, ge=1)
    max_entries_per_day: int = Field(default=2, ge=1)
    max_volume_participation: float = Field(default=0.01, gt=0, le=1)  # of signal-bar volume
    daily_loss_limit: float = Field(default=0.01, gt=0)  # realized + marked, of SOD equity
    account_model: Literal["cash_t1"] = "cash_t1"


def size_position(
    equity: float,
    risk_per_share: float,
    est_entry: float,
    signal_volume_raw: float,
    cash_available: float | None,
    cfg: RiskConfig,
) -> int:
    """Shares for one entry, in raw (as-traded) units; 0 means rejected.

    floor(risk_per_trade * equity / risk_per_share), capped by the per-slot cash
    (equity / max_positions), settled cash (cash_t1) when given, and the participation cap on
    the signal bar's volume. The stop is never moved to make a position larger.
    """
    if risk_per_share <= 0 or est_entry <= 0:
        return 0
    by_risk = math.floor(cfg.risk_per_trade * equity / risk_per_share)
    by_slot = math.floor(equity / cfg.max_positions / est_entry)
    by_liquidity = math.floor(cfg.max_volume_participation * signal_volume_raw)
    caps = [by_risk, by_slot, by_liquidity]
    if cash_available is not None:
        caps.append(math.floor(cash_available / est_entry))
    return max(0, min(caps))
