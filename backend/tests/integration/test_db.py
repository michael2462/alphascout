"""Database integration: migrations, append-only audit log, singleton state, commands, snapshots."""

from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models import CommandStatus, CommandType, Severity
from app.db.repositories import (
    BotStateRepository,
    CommandRepository,
    ConfigSnapshotRepository,
    EventRepository,
)
from app.obs.events import record_event
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.integration


def test_migration_matches_models(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_downgrade_and_upgrade_roundtrip(test_db_url: str, migrated_engine: Engine) -> None:
    cfg = alembic_config(test_db_url)
    migrated_engine.dispose()  # release pooled connections before DDL
    command.downgrade(cfg, "base")
    eng = create_engine(test_db_url)
    assert set(inspect(eng).get_table_names()) <= {"alembic_version"}
    eng.dispose()
    command.upgrade(cfg, "head")
    eng = create_engine(test_db_url)
    assert {"events", "bot_state", "commands", "config_snapshots"} <= set(
        inspect(eng).get_table_names()
    )
    eng.dispose()


def test_events_are_append_only(session: Session) -> None:
    ev = EventRepository(session).append("test_event", Severity.INFO, "test", symbol="AAPL")
    session.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        session.execute(text("UPDATE events SET type='x' WHERE id=:i"), {"i": ev.id})
    session.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        session.execute(text("DELETE FROM events WHERE id=:i"), {"i": ev.id})
    session.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        session.execute(text("TRUNCATE events"))
    session.rollback()
    assert (
        session.execute(text("SELECT count(*) FROM events WHERE id=:i"), {"i": ev.id}).scalar() == 1
    )


def test_record_event_redacts_payload(session: Session) -> None:
    ev = record_event(
        session,
        "config_loaded",
        Severity.INFO,
        "test",
        payload={"api_key": "sk-ant-leak", "note": "uses PKABCDEFGHIJKLMNOP12"},
    )
    session.commit()
    stored = str(
        session.execute(text("SELECT payload::text FROM events WHERE id=:i"), {"i": ev.id}).scalar()
    )
    assert "sk-ant-leak" not in stored and "PKABCDEFGHIJKLMNOP12" not in stored


def test_bot_state_is_singleton(session: Session) -> None:
    repo = BotStateRepository(session)
    a = repo.get_or_create()
    b = repo.get_or_create()
    assert a.id == b.id == 1
    assert a.paused is False and a.new_entries_blocked is False
    session.commit()
    with pytest.raises(IntegrityError):
        session.execute(text("INSERT INTO bot_state (id) VALUES (2)"))
    session.rollback()


def test_command_lifecycle(session: Session) -> None:
    repo = CommandRepository(session)
    cmd = repo.create(CommandType.PAUSE, requested_by="test", reason="unit")
    session.commit()
    claimed = repo.claim_pending()
    assert cmd.id in [c.id for c in claimed]
    repo.mark(cmd, CommandStatus.APPLIED, datetime.now(UTC), "paused")
    session.commit()
    got = repo.get(cmd.id)
    assert got is not None and got.status == "applied" and got.processed_at is not None
    assert cmd.id not in [c.id for c in repo.claim_pending()]
    session.rollback()


def test_invalid_command_type_rejected_by_db(session: Session) -> None:
    with pytest.raises(IntegrityError):
        session.execute(
            text("INSERT INTO commands (type, requested_by) VALUES ('buy_everything', 'x')")
        )
    session.rollback()


def test_config_snapshot_is_content_addressed(session: Session) -> None:
    repo = ConfigSnapshotRepository(session)
    h1 = repo.put("strategy", {"b": 2, "a": 1})
    h2 = repo.put("strategy", {"a": 1, "b": 2})  # same content, different key order
    session.commit()
    assert h1 == h2 and len(h1) == 64
    snap = repo.get(h1)
    assert snap is not None and snap.payload == {"a": 1, "b": 2}
    assert repo.put("strategy", {"a": 1, "b": 3}) != h1
