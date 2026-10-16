"""API + engine integration: honest status, commands, heartbeat, leader exclusivity."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.config.settings import Settings
from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.db.session import make_engine, make_session_factory
from app.engine.leader import LeaderLease
from app.engine.runtime import EngineRuntime
from app.engine.scheduler import DailySchedule

pytestmark = pytest.mark.integration

SECRETS = {
    "alpaca_api_key_id": "PKINTEGRATIONKEY0001",
    "alpaca_api_secret_key": "integration-secret-should-not-leak",
    "anthropic_api_key": "sk-ant-integration-should-not-leak",
}
NOW = datetime(2026, 10, 16, 14, 0, tzinfo=UTC)  # 10:00 ET, market open


@pytest.fixture
def clean_state(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as c:
        c.execute(text("DELETE FROM commands"))
        c.execute(text("DELETE FROM bot_state"))


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, **SECRETS)  # type: ignore[arg-type]


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def calendar() -> MarketCalendar:
    return MarketCalendar()


@pytest.fixture
def client(
    clean_state: None,
    settings: Settings,
    session_factory: sessionmaker[Session],
    clock: FixedClock,
    calendar: MarketCalendar,
) -> TestClient:
    return TestClient(create_app(settings, session_factory, clock, calendar))


@pytest.fixture
def runtime(
    migrated_engine: Engine,
    session_factory: sessionmaker[Session],
    clock: FixedClock,
    calendar: MarketCalendar,
) -> EngineRuntime:
    rt = EngineRuntime(
        migrated_engine, session_factory, DailySchedule(calendar), clock, instance_id="engine-test"
    )
    yield rt  # type: ignore[misc]
    rt.lease.release()


def test_health(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "database": "ok", "mode": "PAPER"}


def test_status_is_honest_before_engine_runs(client: TestClient) -> None:
    body = client.get("/api/status").json()
    assert body["mode"] == "PAPER"
    assert body["database"] == "ok"
    assert body["market"]["phase"] == "open"
    assert body["engine"]["status"] == "offline"
    assert body["market_data"]["status"] == "not_implemented"
    assert body["market_data"]["data_source"] == "unavailable"
    assert body["predictions"]["detail"].startswith("Kronos unavailable")
    assert body["broker"]["status"] == "not_implemented"  # keys set, adapter not built


def test_no_secret_in_any_response(client: TestClient) -> None:
    client.post("/api/commands", json={"type": "pause", "reason": "secret test"})
    for path in ["/health", "/api/status", "/api/config", "/api/events?limit=500"]:
        raw = client.get(path).text
        for secret in SECRETS.values():
            assert secret not in raw, path


def test_command_roundtrip_through_engine(
    client: TestClient, runtime: EngineRuntime, clock: FixedClock
) -> None:
    r = client.post("/api/commands", json={"type": "stop_new_trades", "reason": "test"})
    assert r.status_code == 202
    cmd_id = r.json()["id"]
    assert r.json()["status"] == "pending"

    assert runtime.tick() is True

    cmd = client.get(f"/api/commands/{cmd_id}").json()
    assert cmd["status"] == "applied"
    status = client.get("/api/status").json()
    assert status["bot"]["new_entries_blocked"] is True
    assert status["bot"]["paused"] is False
    assert status["engine"]["status"] == "online"
    assert status["engine"]["instance_id"] == "engine-test"
    assert status["engine"]["next_job"] == "no_new_entries"  # next after 10:00 ET

    types = [e["type"] for e in client.get("/api/events").json()]
    assert "command_requested" in types and "command_applied" in types

    clock.advance(timedelta(minutes=10))  # heartbeat goes stale without ticks
    assert client.get("/api/status").json()["engine"]["status"] == "offline"


def test_invalid_command_rejected(client: TestClient) -> None:
    assert client.post("/api/commands", json={"type": "buy_everything"}).status_code == 422
    assert client.get("/api/commands/999999").status_code == 404


def test_only_one_engine_can_lead(migrated_engine: Engine, test_db_url: str) -> None:
    other_engine = make_engine(test_db_url)  # separate pool = separate "process"
    a, b = LeaderLease(migrated_engine), LeaderLease(other_engine)
    try:
        assert a.try_acquire() is True
        assert b.try_acquire() is False
        assert a.still_held() is True
        a.release()
        assert b.try_acquire() is True
        assert a.try_acquire() is False
    finally:
        a.release()
        b.release()
        other_engine.dispose()


def test_lost_lock_is_detected(migrated_engine: Engine) -> None:
    lease = LeaderLease(migrated_engine)
    assert lease.try_acquire()
    assert lease._conn is not None
    pid = lease._conn.execute(text("SELECT pg_backend_pid()")).scalar()
    lease._conn.commit()
    with migrated_engine.connect() as c:  # simulate the lock connection dying
        c.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
    assert lease.still_held() is False
    assert lease.held is False


def test_standby_engine_does_nothing(
    runtime: EngineRuntime,
    migrated_engine: Engine,
    test_db_url: str,
    calendar: MarketCalendar,
    clock: FixedClock,
    clean_state: None,
) -> None:
    assert runtime.tick() is True
    other_db = make_engine(test_db_url)
    standby = EngineRuntime(
        other_db,
        make_session_factory(other_db),
        DailySchedule(calendar),
        clock,
        instance_id="engine-standby",
    )
    try:
        assert standby.tick() is False
        with migrated_engine.connect() as c:
            assert (
                c.execute(text("SELECT engine_instance_id FROM bot_state")).scalar()
                == "engine-test"
            )
    finally:
        standby.lease.release()
        other_db.dispose()


def test_status_when_database_down(
    settings: Settings, calendar: MarketCalendar, clock: FixedClock
) -> None:
    dead = make_session_factory(
        make_engine("postgresql+psycopg://x:y@127.0.0.1:1/none?connect_timeout=2")
    )
    c = TestClient(create_app(settings, dead, clock, calendar))
    assert c.get("/health").status_code == 503
    body = c.get("/api/status").json()
    assert body["database"] == "unavailable"
    assert body["engine"]["status"] == "unknown"
    assert body["bot"]["paused"] is None  # unknown, not a guessed default
