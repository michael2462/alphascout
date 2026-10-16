"""Phase 1 tables. Later milestones add trading, research and experiment tables."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Severity(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class CommandType(StrEnum):
    PAUSE = "pause"  # full bot pause: scheduled trading activity stops
    RESUME = "resume"
    STOP_NEW_TRADES = "stop_new_trades"  # existing positions still managed
    ALLOW_NEW_TRADES = "allow_new_trades"


class CommandStatus(StrEnum):
    PENDING = "pending"
    APPLIED = "applied"
    REJECTED = "rejected"


class Event(Base):
    """Append-only audit spine (spec section 45). UPDATE/DELETE are blocked by a trigger."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(server_default=func.now())
    type: Mapped[str] = mapped_column(String(100))
    severity: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(50))
    symbol: Mapped[str | None] = mapped_column(String(16))
    trade_intent_id: Mapped[str | None] = mapped_column(String(64))
    order_id: Mapped[str | None] = mapped_column(String(64))
    experiment_id: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(server_default="{}")

    __table_args__ = (
        CheckConstraint(
            "severity IN ('debug','info','warning','error','critical')", name="severity"
        ),
        Index("ix_events_ts", "ts"),
        Index("ix_events_type_ts", "type", "ts"),
        Index("ix_events_symbol_ts", "symbol", "ts"),
        Index("ix_events_trade_intent_id", "trade_intent_id"),
        Index("ix_events_order_id", "order_id"),
        Index("ix_events_experiment_id", "experiment_id"),
    )


class BotState(Base):
    """Single-row operational state, written only by the engine (the leader)."""

    __tablename__ = "bot_state"

    id: Mapped[int] = mapped_column(primary_key=True)
    paused: Mapped[bool] = mapped_column(server_default="false")
    new_entries_blocked: Mapped[bool] = mapped_column(server_default="false")
    reason: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    engine_instance_id: Mapped[str | None] = mapped_column(String(64))
    engine_heartbeat_at: Mapped[datetime | None]
    next_job_name: Mapped[str | None] = mapped_column(String(100))
    next_job_at: Mapped[datetime | None]

    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)


class Command(Base):
    """Operator commands: written by the api, applied by the engine."""

    __tablename__ = "commands"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    type: Mapped[str] = mapped_column(String(40))
    requested_by: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), server_default=CommandStatus.PENDING.value)
    processed_at: Mapped[datetime | None]
    result: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(
            "type IN ('pause','resume','stop_new_trades','allow_new_trades')", name="type"
        ),
        CheckConstraint("status IN ('pending','applied','rejected')", name="status"),
        Index("ix_commands_status_id", "status", "id"),
    )


class ConfigSnapshot(Base):
    """Immutable, content-addressed configuration. Runs and trades reference the hash."""

    __tablename__ = "config_snapshots"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    kind: Mapped[str] = mapped_column(String(50))
    git_sha: Mapped[str | None] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]]
