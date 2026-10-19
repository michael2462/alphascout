"""FastAPI application. Read-mostly: the only writes are operator commands, which the engine
applies. No endpoint ever returns secret values."""

import threading
import time
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import pyarrow.parquet as pq
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.api.freshness import FreshnessOut, build_freshness, live_entries
from app.api.research import (
    GateDetailOut,
    GateOut,
    ResearchStatusOut,
    gate_detail,
    list_gates,
    research_status,
)
from app.api.status import StatusResponse, build_status
from app.backtest.service import portfolio_funnel_stages
from app.config.settings import Settings, get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import Clock, SystemClock
from app.db.models import BacktestRun, BarIngestion, CommandType, Severity
from app.db.repositories import CommandRepository, EventRepository
from app.db.session import make_engine, make_session_factory
from app.experiments.holdout import HOLDOUT_END, HOLDOUT_START
from app.market_data.freshness import FreshnessPolicy
from app.market_data.integrity import BOUNDARIES, registry_hash
from app.market_data.parquet_store import CoverageRow, ParquetBarStore
from app.obs.events import record_event
from app.obs.logging import configure_logging
from app.universe.store import UniverseNotFoundError, list_universes
from app.universe.store import load as load_universe


class CommandRequest(BaseModel):
    type: CommandType
    reason: str | None = Field(default=None, max_length=500)


class CommandResponse(BaseModel):
    id: int
    type: str
    status: str
    created_at: datetime
    processed_at: datetime | None
    result: str | None


class CoverageOut(BaseModel):
    provider: str
    feed: str
    timeframe_minutes: int
    adjustment: str
    symbol: str
    first_start: datetime
    last_start: datetime
    rows: int
    received_at: datetime


class IngestionOut(BaseModel):
    id: int
    created_at: datetime
    completed_at: datetime | None
    status: str
    provider: str
    feed: str
    timeframe_minutes: int
    adjustment: str
    symbols: list[str]
    range_start: datetime
    range_end: datetime
    bars_written: int
    bars_rejected: int
    expected_bars: int
    missing_bars: int
    error: str | None
    universe_hash: str | None


class MarketDataOut(BaseModel):
    configured: bool
    plan: str
    live_feed: str
    coverage: list[CoverageOut]
    ingestions: list[IngestionOut]


class UniverseSummary(BaseModel):
    name: str
    kind: str
    label: str
    generated_at: datetime
    as_of_session: date
    symbol_count: int
    symbols_hash: str
    content_hash: str
    warning: str
    rules: dict[str, Any]
    funnel: dict[str, Any]
    excluded_counts: dict[str, int]


class UniverseMember(BaseModel):
    rank: int
    symbol: str
    name: str
    exchange: str
    last_close: float
    adv_shares: float
    adv_dollars: float


class UniverseDetail(UniverseSummary):
    members: list[UniverseMember]
    excluded: dict[str, list[str]]
    inputs: dict[str, Any]


class BoundaryOut(BaseModel):
    symbol: str
    kind: str
    effective_session: date
    reason: str
    evidence: str
    source: str
    recorded_on: date


class BoundariesOut(BaseModel):
    registry_hash: str
    boundaries: list[BoundaryOut]


class BacktestSummary(BaseModel):
    id: int
    created_at: datetime
    completed_at: datetime | None
    status: str
    kind: str
    name: str
    universe_name: str
    universe_hash: str
    registry_hash: str
    config_hash: str
    git_sha: str
    git_dirty: bool
    code_hash: str
    range_start: date
    range_end: date
    results_hash: str | None
    warning: str
    error: str | None
    contaminated: bool = False
    research_config_hash: str | None = None
    reference_run_id: int | None = None
    headline: dict[str, Any]


class BacktestDetail(BacktestSummary):
    metrics: dict[str, Any]
    artifacts: dict[str, Any]
    data_provenance: dict[str, Any]
    # Derived for display from metrics.funnel.portfolio, by cost scenario (never stored).
    portfolio_funnel: dict[str, list[dict[str, Any]]]


class HoldoutOut(BaseModel):
    start: date
    end: date
    status: str


class EquityPoint(BaseModel):
    session: date
    equity: float


def _headline(row: BacktestRun) -> dict[str, Any]:
    """Baseline-cost headline: the dev run itself, the walk-forward out-of-sample result, or
    Strategy B's sampled ledger (gated runs)."""
    m = row.metrics or {}
    if row.kind == "gated":
        led = ((m.get("ledger") or {}).get("baseline") or {}).get("B") or {}
        port = ((m.get("portfolio") or {}).get("baseline") or {}).get("B") or {}
    else:
        block = (m.get("scenarios") or m.get("out_of_sample") or {}).get("baseline") or {}
        led, port = block.get("ledger") or {}, block.get("portfolio") or {}
    keys = ("trades", "expectancy_r", "net_pnl_usd")
    return {
        "scenario": "baseline",
        "ledger": {k: led.get(k) for k in keys},
        "portfolio": {k: port.get(k) for k in keys},
        "out_of_sample": row.kind in ("walkforward", "gated"),
    }


def _bt_summary(row: BacktestRun) -> dict[str, Any]:
    return {
        **{k: getattr(row, k) for k in BacktestSummary.model_fields if k != "headline"},
        "headline": _headline(row),
    }


class CoverageCache:
    """Stored-bar coverage, cached so status polling stays cheap.

    Scanning the store takes seconds once years of bars exist (about 4.7 s for 7.6M bars over a
    Docker Desktop bind mount), longer than the dashboard's request timeout. Only the very
    first load blocks; after that a stale value is served while one background thread
    refreshes it (stale-while-revalidate), so no request ever waits on a rescan.
    """

    def __init__(self, store: ParquetBarStore, ttl_s: float = 30.0) -> None:
        self._store, self._ttl = store, ttl_s
        self._lock = threading.Lock()
        self._at = -1e9
        self._value: list[CoverageRow] | None = None
        self._refreshing = False

    def get(self) -> list[CoverageRow]:
        with self._lock:
            if self._value is None:
                self._value = self._scan()  # first load: nothing to serve yet
                self._at = time.monotonic()
            elif time.monotonic() - self._at > self._ttl and not self._refreshing:
                self._refreshing = True
                threading.Thread(target=self._refresh, daemon=True).start()
            return self._value

    def warm(self) -> None:
        threading.Thread(target=self.get, daemon=True).start()

    def _refresh(self) -> None:
        value = self._scan()
        with self._lock:
            self._value, self._at, self._refreshing = value, time.monotonic(), False

    def _scan(self) -> list[CoverageRow]:
        try:
            return self._store.coverage()
        except Exception:
            return []  # unreadable store reports as no data, never as data


class EventOut(BaseModel):
    id: int
    ts: datetime
    type: str
    severity: str
    source: str
    message: str | None
    symbol: str | None
    trade_intent_id: str | None
    order_id: str | None
    experiment_id: str | None
    payload: dict[str, Any]


def create_app(
    settings: Settings | None = None,
    sessions: sessionmaker[Session] | None = None,
    clock: Clock | None = None,
    calendar: MarketCalendar | None = None,
    store: ParquetBarStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if sessions is None:
        sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    clock = clock or SystemClock()
    calendar = calendar or MarketCalendar()
    stale_after = timedelta(seconds=settings.engine_heartbeat_seconds * 3)
    coverage = CoverageCache(store or ParquetBarStore(settings.data_dir))
    coverage.warm()
    policy = FreshnessPolicy()

    app = FastAPI(title="AlphaScout AI (PAPER TRADING)", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    def db() -> Iterator[Session]:
        with sessions() as s:
            yield s

    DB = Annotated[Session, Depends(db)]

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            with sessions() as s:
                s.execute(text("SELECT 1"))
            return JSONResponse({"status": "ok", "database": "ok", "mode": "PAPER"})
        except Exception:
            return JSONResponse(
                {"status": "degraded", "database": "unavailable", "mode": "PAPER"},
                status_code=503,
            )

    @app.get("/api/status", response_model=StatusResponse)
    def status() -> StatusResponse:
        now = clock.now()
        try:
            with sessions() as s:
                live = live_entries(s, settings, now, policy)
        except Exception:
            live = live_entries(None, settings, now, policy)
        return build_status(settings, sessions, calendar, now, stale_after, coverage.get(), live)

    @app.get("/api/market-data/freshness", response_model=FreshnessOut)
    def freshness(s: DB) -> FreshnessOut:
        return build_freshness(s, settings, coverage.get(), clock.now(), policy)

    @app.get("/api/market-data/boundaries", response_model=BoundariesOut)
    def boundaries() -> BoundariesOut:
        return BoundariesOut(
            registry_hash=registry_hash(),
            boundaries=[BoundaryOut(**b.as_dict()) for b in BOUNDARIES],
        )

    @app.get("/api/backtests", response_model=list[BacktestSummary])
    def backtests(s: DB) -> list[BacktestSummary]:
        rows = s.scalars(select(BacktestRun).order_by(BacktestRun.id.desc()).limit(50))
        return [BacktestSummary(**_bt_summary(r)) for r in rows]

    @app.get("/api/backtests/holdout", response_model=HoldoutOut)
    def holdout() -> HoldoutOut:
        return HoldoutOut(
            start=HOLDOUT_START, end=HOLDOUT_END, status="locked: reserved for M8, not evaluated"
        )

    @app.get("/api/backtests/{run_id}", response_model=BacktestDetail)
    def backtest(run_id: int, s: DB) -> BacktestDetail:
        row = s.get(BacktestRun, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="backtest not found")
        return BacktestDetail(
            **_bt_summary(row),
            metrics=row.metrics,
            artifacts=row.artifacts,
            data_provenance=row.data_provenance,
            portfolio_funnel={
                sc: portfolio_funnel_stages(f)
                for sc, f in row.metrics.get("funnel", {}).get("portfolio", {}).items()
            },
        )

    @app.get("/api/backtests/{run_id}/equity", response_model=list[EquityPoint])
    def backtest_equity(
        run_id: int, s: DB, scenario: Annotated[str, Query(pattern="^[a-z]+$")] = "baseline"
    ) -> list[EquityPoint]:
        row = s.get(BacktestRun, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="backtest not found")
        name = f"{'oos_' if row.kind == 'walkforward' else ''}equity_{scenario}"
        meta = (row.artifacts or {}).get(name)
        if meta is None:
            raise HTTPException(status_code=404, detail="no equity artifact for this scenario")
        path = Path(settings.data_dir) / meta["path"]  # stored relative to the data dir
        try:
            rows = pq.read_table(path).to_pylist()
        except (OSError, ValueError):
            raise HTTPException(status_code=503, detail="equity artifact unavailable") from None
        return [EquityPoint(session=r["session"], equity=r["equity"]) for r in rows]

    @app.get("/api/research/status", response_model=ResearchStatusOut)
    def research(s: DB) -> ResearchStatusOut:
        return research_status(s, settings)

    @app.get("/api/research/gates", response_model=list[GateOut])
    def research_gates(
        s: DB,
        mode: Annotated[str | None, Query(pattern="^(historical|prospective)$")] = None,
        session: date | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[GateOut]:
        return list_gates(s, mode, session, limit)

    @app.get("/api/research/gates/{symbol}/{session}", response_model=GateDetailOut)
    def research_gate(symbol: str, session: date, s: DB) -> GateDetailOut:
        d = gate_detail(s, symbol.upper(), session)
        if d is None:
            raise HTTPException(status_code=404, detail="no research gate for this symbol-day")
        return d

    @app.get("/api/universes", response_model=list[UniverseSummary])
    def universes(s: DB) -> list[UniverseSummary]:
        return [UniverseSummary(**_universe_summary(u)) for u in list_universes(s)]

    @app.get("/api/universes/{name}", response_model=UniverseDetail)
    def universe(name: str, s: DB) -> UniverseDetail:
        try:
            u = load_universe(s, name)
        except UniverseNotFoundError:
            raise HTTPException(status_code=404, detail="universe not found") from None
        return UniverseDetail(
            **_universe_summary(u),
            members=[UniverseMember(**m) for m in u.members["members"]],
            excluded=u.excluded,
            inputs=u.inputs,
        )

    @app.get("/api/market-data", response_model=MarketDataOut)
    def market_data(s: DB) -> MarketDataOut:
        rows = s.scalars(select(BarIngestion).order_by(BarIngestion.id.desc()).limit(20))
        return MarketDataOut(
            configured=settings.market_data_configured,
            plan=settings.alpaca_data_plan,
            # The only live input in M2 is the engine freshness probe (no streaming yet).
            live_feed="iex_probe" if settings.market_data_configured else "not_configured",
            coverage=[CoverageOut(**vars_of(c)) for c in coverage.get()],
            ingestions=[
                IngestionOut.model_validate(
                    {**vars_of(r), "symbols": list(r.symbols.get("symbols", []))}
                )
                for r in rows
            ],
        )

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        return settings.public_dict()

    @app.post("/api/commands", response_model=CommandResponse, status_code=202)
    def create_command(req: CommandRequest, s: DB) -> CommandResponse:
        cmd = CommandRepository(s).create(req.type, requested_by="dashboard", reason=req.reason)
        record_event(
            s,
            "command_requested",
            Severity.WARNING,
            "api",
            message=f"operator requested {req.type.value}",
            payload={"command_id": cmd.id, "type": req.type.value, "reason": req.reason},
        )
        s.commit()
        s.refresh(cmd)
        return _cmd_out(cmd)

    @app.get("/api/commands/{command_id}", response_model=CommandResponse)
    def get_command(command_id: int, s: DB) -> CommandResponse:
        cmd = CommandRepository(s).get(command_id)
        if cmd is None:
            raise HTTPException(status_code=404, detail="command not found")
        return _cmd_out(cmd)

    @app.get("/api/events", response_model=list[EventOut])
    def events(s: DB, limit: Annotated[int, Query(ge=1, le=500)] = 50) -> list[EventOut]:
        return [
            EventOut.model_validate(e, from_attributes=True)
            for e in EventRepository(s).recent(limit)
        ]

    return app


def _universe_summary(u: Any) -> dict[str, Any]:
    return {
        "name": u.name,
        "kind": u.kind,
        "label": u.label,
        "generated_at": u.generated_at,
        "as_of_session": u.as_of_session,
        "symbol_count": u.symbol_count,
        "symbols_hash": u.symbols_hash,
        "content_hash": u.content_hash,
        "warning": u.warning,
        "rules": u.rules,
        "funnel": u.funnel,
        "excluded_counts": {k: len(v) for k, v in u.excluded.items()},
    }


def vars_of(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "__dataclass_fields__"):
        return {k: getattr(obj, k) for k in obj.__dataclass_fields__}
    return {k: v for k, v in vars(obj).items() if not k.startswith("_")}


def _cmd_out(cmd: Any) -> CommandResponse:
    return CommandResponse(
        id=cmd.id,
        type=cmd.type,
        status=cmd.status,
        created_at=cmd.created_at,
        processed_at=cmd.processed_at,
        result=cmd.result,
    )


def app_factory() -> FastAPI:  # pragma: no cover - uvicorn entrypoint
    settings = get_settings()
    configure_logging(settings.log_level)
    return create_app(settings)
