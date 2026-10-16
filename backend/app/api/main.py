"""FastAPI application. Read-mostly: the only writes are operator commands, which the engine
applies. No endpoint ever returns secret values."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.api.status import StatusResponse, build_status
from app.config.settings import Settings, get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import Clock, SystemClock
from app.db.models import CommandType, Severity
from app.db.repositories import CommandRepository, EventRepository
from app.db.session import make_engine, make_session_factory
from app.obs.events import record_event
from app.obs.logging import configure_logging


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
) -> FastAPI:
    settings = settings or get_settings()
    if sessions is None:
        sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    clock = clock or SystemClock()
    calendar = calendar or MarketCalendar()
    stale_after = timedelta(seconds=settings.engine_heartbeat_seconds * 3)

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
        return build_status(settings, sessions, calendar, clock.now(), stale_after)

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
