"""Frozen universes and live freshness: persistence, immutability, engine probe, API."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.api.main import create_app
from app.config.settings import Settings
from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.db.models import BarIngestion, Event
from app.domain.market import Adjustment, Bar, Feed, Provenance
from app.engine.runtime import EngineRuntime
from app.engine.scheduler import DailySchedule
from app.market_data.backfill import BackfillRequest, run_backfill
from app.market_data.parquet_store import ParquetBarStore
from app.market_data.probe import FreshnessProbe
from app.market_data.provider import BarBatch, MarketDataError
from app.universe.builder import Member, Selection, UniverseBuild
from app.universe.rules import UniverseRules
from app.universe.store import UniverseExistsError, load, persist
from tests.integration.test_backfill import FakeProvider

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 16, 14, 0, tzinfo=UTC)  # Fri 10:00 ET, market open
SETTINGS = Settings(
    _env_file=None,  # type: ignore[call-arg]
    alpaca_api_key_id="PKINTEGRATIONKEY0001",  # type: ignore[arg-type]
    alpaca_api_secret_key="integration-secret",  # type: ignore[arg-type]
    market_data_probe_symbols="AAPL,MSFT",
)


def make_build(name: str, symbols: Sequence[str] = ("AAA", "BBB")) -> UniverseBuild:
    members = [
        Member(i + 1, s, f"{s} Inc. Common Stock", "NYSE", 20.0, 2e6, 4e7)
        for i, s in enumerate(symbols)
    ]
    return UniverseBuild(
        name=name,
        label="M2 Development Universe",
        as_of=date(2026, 10, 15),
        generated_at=NOW,
        rules=UniverseRules().as_dict(),
        selection=Selection(members, {"etf": ["SPY"]}, {"assets": 3, "selected": 2}),
        inputs={"asset_source": "test"},
    )


@pytest.fixture
def clean(migrated_engine: Engine) -> None:
    with migrated_engine.begin() as c:
        c.execute(text("DELETE FROM market_data_freshness"))
        c.execute(text("DELETE FROM bot_state"))


# --- universes ----------------------------------------------------------------------------


def test_universe_is_persisted_frozen_and_identical_on_every_read(
    session_factory: sessionmaker[Session],
) -> None:
    build = make_build("frozen-1")
    with session_factory() as s:
        persist(s, build)
        s.commit()

    # Every consumer (variant A/B/C/D) gets the same list and hash.
    reads = []
    for _ in range(4):
        with session_factory() as s:
            u = load(s, "frozen-1")
            reads.append((u.symbols, u.content_hash, u.symbols_hash))
    assert len(set(map(repr, reads))) == 1
    assert reads[0] == (["AAA", "BBB"], build.content_hash, build.symbols_hash)

    with session_factory() as s:
        with pytest.raises(UniverseExistsError):
            persist(s, make_build("frozen-1", ("CCC",)))
        s.rollback()

    for stmt in (
        "UPDATE universes SET label = 'edited' WHERE name = 'frozen-1'",
        "DELETE FROM universes WHERE name = 'frozen-1'",
        "TRUNCATE universes",
    ):
        with session_factory() as s, pytest.raises(DBAPIError, match="frozen"):
            s.execute(text(stmt))
            s.commit()


def test_universe_api(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    with session_factory() as s:
        persist(s, make_build("api-dev"))
        s.commit()
    c = TestClient(
        create_app(
            SETTINGS, session_factory, FixedClock(NOW), MarketCalendar(), ParquetBarStore(tmp_path)
        )
    )
    summary = next(u for u in c.get("/api/universes").json() if u["name"] == "api-dev")
    assert summary["kind"] == "development"
    assert "survivorship-biased" in summary["warning"]
    assert summary["excluded_counts"] == {"etf": 1}
    assert summary["rules"]["version"] == "dev-v2"
    assert summary["rules"]["security_scope"].startswith("US-listed liquid equities, ADRs included")

    detail = c.get("/api/universes/api-dev").json()
    assert [m["symbol"] for m in detail["members"]] == ["AAA", "BBB"]
    assert detail["excluded"] == {"etf": ["SPY"]}
    assert c.get("/api/universes/nope").status_code == 404


def test_backfill_records_universe_hash(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    cal = MarketCalendar()
    build = make_build("bf-dev")
    req = BackfillRequest(
        symbols=tuple(build.symbols),
        start_day=date(2026, 10, 15),
        end_day=date(2026, 10, 15),
        universe_hash=build.content_hash,
    )
    res = run_backfill(
        req, FakeProvider(cal), ParquetBarStore(tmp_path), cal, session_factory, FixedClock(NOW)
    )
    assert res.missing == 0 and res.expected == 2 * 78
    with session_factory() as s:
        row = s.get(BarIngestion, res.ingestion_id)
        assert row is not None and row.universe_hash == build.content_hash
        assert row.quality["AAA"]["missing_sample"] == []


# --- freshness ----------------------------------------------------------------------------


class LatestBars:
    name = "alpaca"

    def __init__(self) -> None:
        self.bar_start = NOW - timedelta(minutes=2)  # 1-min bar ending 60 s ago
        self.fail = False
        self.omit: set[str] = set()
        self.calls = 0

    def get_latest_bars(self, symbols: Sequence[str], feed: Feed) -> BarBatch:
        self.calls += 1
        if self.fail:
            raise MarketDataError("simulated outage")
        batch = BarBatch(
            Provenance(provider="alpaca", feed=feed, adjustment=Adjustment.RAW, received_at=NOW)
        )
        for s in symbols:
            if s in self.omit:
                continue
            batch.bars[s] = [
                Bar(
                    symbol=s,
                    start=self.bar_start,
                    timeframe_minutes=1,
                    open=10,
                    high=10,
                    low=10,
                    close=10,
                    volume=1,
                )
            ]
        return batch


def client_at(clock: FixedClock, sf: sessionmaker[Session], tmp: Path) -> TestClient:
    return TestClient(create_app(SETTINGS, sf, clock, MarketCalendar(), ParquetBarStore(tmp)))


def test_probe_freshness_ages_to_stale_and_survives_outages(
    clean: None, session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    provider = LatestBars()
    probe = FreshnessProbe(provider, ["msft", "AAPL"], interval=timedelta(seconds=30))  # type: ignore[arg-type]
    clock = FixedClock(NOW)
    c = client_at(clock, session_factory, tmp_path)

    before = c.get("/api/market-data/freshness").json()["live"]
    assert [(e["symbol"], e["status"]) for e in before] == [
        ("AAPL", "unavailable"),
        ("MSFT", "unavailable"),
    ]
    assert "engine probe has not run" in before[0]["error"]

    with session_factory() as s:
        assert probe.run_if_due(s, NOW)
        assert not probe.run_if_due(s, NOW + timedelta(seconds=10))  # interval respected
        s.commit()

    live = c.get("/api/market-data/freshness").json()["live"]
    assert {e["status"] for e in live} == {"fresh"}
    e = live[0]
    assert (e["provider"], e["feed"], e["timeframe_minutes"]) == ("alpaca", "iex", 1)
    assert e["as_of"].startswith("2026-10-16T13:59:00")  # bar end, not bar start
    assert e["received_at"].startswith("2026-10-16T14:00:00")
    assert e["age_s"] == 60.0 and e["data_source"] == "live"
    comp = c.get("/api/status").json()["market_data"]
    assert comp["status"] == "ok" and comp["data_source"] == "live"
    assert "Live IEX feed: fresh (2/2" in comp["detail"]

    # Nobody probes for 2 minutes: the same row is now stale (max age 1 min + 90 s).
    clock.advance(timedelta(minutes=2))
    live = c.get("/api/market-data/freshness").json()["live"]
    assert {e["status"] for e in live} == {"stale"}
    assert {e["data_source"] for e in live} == {"unavailable"}  # stale data is not "live"
    comp = c.get("/api/status").json()["market_data"]
    assert comp["status"] == "degraded"  # market open and stale

    # Outage: last good bar kept (age keeps growing), error recorded, one audit event.
    provider.fail = True
    with session_factory() as s:
        probe.run(s, clock.now())
        probe.run(s, clock.now() + timedelta(seconds=30))
        s.commit()
    live = c.get("/api/market-data/freshness").json()["live"]
    assert {e["status"] for e in live} == {"stale"}
    assert all("simulated outage" in e["error"] for e in live)
    assert live[0]["as_of"].startswith("2026-10-16T13:59:00")
    assert (
        "Last error: MarketDataError: simulated outage"
        in (c.get("/api/status").json()["market_data"]["detail"])
    )

    provider.fail = False
    provider.omit = {"MSFT"}  # provider answers, but without a bar for MSFT
    provider.bar_start = clock.now() - timedelta(minutes=1)
    with session_factory() as s:
        probe.run(s, clock.now())
        s.commit()
        types = list(
            s.scalars(
                select(Event.type)
                .where(Event.source == "market_data.probe")
                .order_by(Event.id.desc())
                .limit(2)
            )
        )
    assert types == ["market_data_probe_recovered", "market_data_probe_failed"]
    aapl, msft = c.get("/api/market-data/freshness").json()["live"]
    assert (aapl["status"], aapl["error"]) == ("fresh", None)
    assert (msft["status"], msft["error"]) == ("stale", "no bar returned by provider")


def test_engine_tick_runs_probe_and_isolates_its_failures(
    clean: None, migrated_engine: Engine, session_factory: sessionmaker[Session]
) -> None:
    class Exploding(LatestBars):
        def get_latest_bars(self, symbols: Sequence[str], feed: Feed) -> BarBatch:
            raise RuntimeError("bug in provider, not a MarketDataError")

    for provider, expect_rows in ((Exploding(), 0), (LatestBars(), 2)):
        rt = EngineRuntime(
            migrated_engine,
            session_factory,
            DailySchedule(MarketCalendar()),
            FixedClock(NOW),
            instance_id="engine-probe-test",
            probe=FreshnessProbe(provider, ["AAPL", "MSFT"]),  # type: ignore[arg-type]
        )
        try:
            assert rt.tick() is True  # heartbeat still written
        finally:
            rt.lease.release()
        with session_factory() as s:
            n = s.scalar(text("SELECT count(*) FROM market_data_freshness"))
            assert n == expect_rows


def test_boundaries_api_exposes_registry(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    from app.market_data.integrity import registry_hash

    c = TestClient(
        create_app(
            SETTINGS, session_factory, FixedClock(NOW), MarketCalendar(), ParquetBarStore(tmp_path)
        )
    )
    body = c.get("/api/market-data/boundaries").json()
    assert body["registry_hash"] == registry_hash()
    assert [(b["symbol"], b["kind"], b["effective_session"]) for b in body["boundaries"]] == [
        ("FIG", "identity_start", "2025-07-31"),
        ("GRML", "identity_start", "2025-06-09"),
        ("CTVA", "corporate_action_discontinuity", "2026-10-01"),
    ]
    assert all(b["source"].startswith("M2 Alpaca validation") for b in body["boundaries"])
