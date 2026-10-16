"""Thin repositories. Callers own the transaction (session.commit())."""

import hashlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import (
    BotState,
    Command,
    CommandStatus,
    CommandType,
    ConfigSnapshot,
    Event,
    Severity,
)


class EventRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def append(
        self,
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
        ev = Event(
            type=type,
            severity=severity.value,
            source=source,
            message=message,
            symbol=symbol,
            trade_intent_id=trade_intent_id,
            order_id=order_id,
            experiment_id=experiment_id,
            payload=payload or {},
        )
        self.s.add(ev)
        self.s.flush()
        return ev

    def recent(self, limit: int = 50) -> list[Event]:
        return list(self.s.scalars(select(Event).order_by(Event.id.desc()).limit(limit)))


class BotStateRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def get_or_create(self) -> BotState:
        self.s.execute(insert(BotState).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
        state = self.s.get(BotState, 1, populate_existing=True)
        assert state is not None
        return state

    def get(self) -> BotState | None:
        return self.s.get(BotState, 1, populate_existing=True)


class CommandRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def create(self, type: CommandType, requested_by: str, reason: str | None = None) -> Command:
        cmd = Command(type=type.value, requested_by=requested_by, reason=reason)
        self.s.add(cmd)
        self.s.flush()
        return cmd

    def claim_pending(self, limit: int = 20) -> list[Command]:
        """Pending commands in order, row-locked so concurrent consumers cannot double-apply."""
        stmt = (
            select(Command)
            .where(Command.status == CommandStatus.PENDING.value)
            .order_by(Command.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(self.s.scalars(stmt))

    def mark(self, cmd: Command, status: CommandStatus, at: datetime, result: str) -> None:
        cmd.status = status.value
        cmd.processed_at = at
        cmd.result = result

    def get(self, command_id: int) -> Command | None:
        return self.s.get(Command, command_id, populate_existing=True)


def canonical_hash(payload: dict[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class ConfigSnapshotRepository:
    def __init__(self, session: Session) -> None:
        self.s = session

    def put(self, kind: str, payload: dict[str, Any], git_sha: str | None = None) -> str:
        """Store a snapshot (idempotent) and return its content hash."""
        h = canonical_hash(payload)
        self.s.execute(
            insert(ConfigSnapshot)
            .values(hash=h, kind=kind, payload=payload, git_sha=git_sha)
            .on_conflict_do_nothing(index_elements=["hash"])
        )
        return h

    def get(self, h: str) -> ConfigSnapshot | None:
        return self.s.get(ConfigSnapshot, h)
