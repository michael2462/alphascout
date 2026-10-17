"""Phase 1 tables. Later milestones add trading, research and experiment tables."""

from datetime import date, datetime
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


class IngestionStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class BarIngestion(Base):
    """Manifest of historical bar downloads: what was requested, from which provider/feed,
    what was stored, and the data-quality outcome. Bars themselves live in Parquet."""

    __tablename__ = "bar_ingestions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str] = mapped_column(String(30))
    feed: Mapped[str] = mapped_column(String(10))
    timeframe_minutes: Mapped[int]
    adjustment: Mapped[str] = mapped_column(String(20))
    symbols: Mapped[dict[str, Any]]  # {"symbols": [...]}
    range_start: Mapped[datetime]
    range_end: Mapped[datetime]
    bars_written: Mapped[int] = mapped_column(server_default="0")
    bars_rejected: Mapped[int] = mapped_column(server_default="0")
    expected_bars: Mapped[int] = mapped_column(server_default="0")
    missing_bars: Mapped[int] = mapped_column(server_default="0")
    quality: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    universe_hash: Mapped[str | None] = mapped_column(String(64))  # set for universe backfills

    __table_args__ = (
        CheckConstraint("status IN ('running','succeeded','failed')", name="status"),
        Index("ix_bar_ingestions_created_at", "created_at"),
    )


class Universe(Base):
    """A frozen symbol universe. Every experimental variant reads the same row, identified by
    `content_hash`. A trigger rejects UPDATE/DELETE/TRUNCATE."""

    __tablename__ = "universes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(Text)
    generated_at: Mapped[datetime]
    as_of_session: Mapped[date]
    rules: Mapped[dict[str, Any]]
    members: Mapped[dict[str, Any]]  # {"members": [{rank, symbol, ...}, ...]}
    symbol_count: Mapped[int]
    symbols_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    funnel: Mapped[dict[str, Any]]
    excluded: Mapped[dict[str, Any]]  # reason -> [symbols]
    inputs: Mapped[dict[str, Any]]
    warning: Mapped[str] = mapped_column(Text)

    __table_args__ = (CheckConstraint("kind IN ('development')", name="kind"),)

    @property
    def symbols(self) -> list[str]:
        return [str(m["symbol"]) for m in self.members["members"]]


class MarketDataFreshness(Base):
    """Latest observation per probed series, written by the engine. Freshness itself is
    computed at read time from `latest_bar_start`, so a dead engine shows up as stale."""

    __tablename__ = "market_data_freshness"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    feed: Mapped[str] = mapped_column(String(10), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    timeframe_minutes: Mapped[int] = mapped_column(primary_key=True)
    latest_bar_start: Mapped[datetime | None]
    received_at: Mapped[datetime | None]
    checked_at: Mapped[datetime]
    error: Mapped[str | None] = mapped_column(Text)


class QuoteSnapshot(Base):
    """One cached quote lookup: the last valid two-sided quote at or before `at` within
    `max_age_s`, or status 'none'. Insert-only (a trigger rejects UPDATE/DELETE)."""

    __tablename__ = "quote_snapshots"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    feed: Mapped[str] = mapped_column(String(10), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(16), primary_key=True)
    at: Mapped[datetime] = mapped_column(primary_key=True)
    max_age_s: Mapped[int] = mapped_column(primary_key=True)
    quote_ts: Mapped[datetime | None]
    bid: Mapped[float | None]
    ask: Mapped[float | None]
    status: Mapped[str] = mapped_column(String(10))
    fetched_at: Mapped[datetime]

    __table_args__ = (CheckConstraint("status IN ('ok','none')", name="status"),)


class BacktestRun(Base):
    """One backtest or walk-forward run with full provenance. Immutable once finished."""

    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    universe_name: Mapped[str] = mapped_column(String(64))
    universe_hash: Mapped[str] = mapped_column(String(64))
    registry_hash: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    git_sha: Mapped[str] = mapped_column(String(40))
    git_dirty: Mapped[bool]
    code_hash: Mapped[str] = mapped_column(String(64))
    range_start: Mapped[date]
    range_end: Mapped[date]
    data_provenance: Mapped[dict[str, Any]]
    metrics: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    artifacts: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    results_hash: Mapped[str | None] = mapped_column(String(64))
    warning: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("status IN ('running','succeeded','failed')", name="status"),
        CheckConstraint("kind IN ('dev','walkforward')", name="kind"),
        Index("ix_backtest_runs_created_at", "created_at"),
    )
