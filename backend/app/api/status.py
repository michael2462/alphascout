"""Status model: reports backend truth, including what is *not* available yet.

Nothing here fabricates market or account values. Components not built yet report
`not_implemented`, with the milestone that delivers them.
"""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import Settings
from app.core.calendar import ET, MarketCalendar, SessionPhase
from app.db.repositories import BotStateRepository

ComponentState = Literal["ok", "not_configured", "not_implemented", "unavailable", "degraded"]
DataSource = Literal["live", "delayed", "historical", "mock", "unavailable"]


class Component(BaseModel):
    status: ComponentState
    detail: str
    data_source: DataSource | None = None


class MarketInfo(BaseModel):
    phase: SessionPhase
    session_date: str | None
    open_et: str | None
    close_et: str | None
    is_early_close: bool | None
    next_session: str


class EngineInfo(BaseModel):
    status: Literal["online", "stale", "offline", "unknown"]
    instance_id: str | None
    heartbeat_at: datetime | None
    heartbeat_age_s: float | None
    next_job: str | None
    next_job_at: datetime | None


class BotInfo(BaseModel):
    paused: bool | None
    new_entries_blocked: bool | None
    reason: str | None
    updated_at: datetime | None


class StatusResponse(BaseModel):
    mode: Literal["PAPER"]
    server_time: datetime
    database: Literal["ok", "unavailable"]
    market: MarketInfo
    engine: EngineInfo
    bot: BotInfo
    broker: Component
    market_data: Component
    research: Component
    predictions: Component


def build_status(
    settings: Settings,
    sessions: sessionmaker[Session],
    calendar: MarketCalendar,
    now: datetime,
    heartbeat_stale_after: timedelta,
) -> StatusResponse:
    database: Literal["ok", "unavailable"] = "ok"
    engine = EngineInfo(
        status="unknown",
        instance_id=None,
        heartbeat_at=None,
        heartbeat_age_s=None,
        next_job=None,
        next_job_at=None,
    )
    bot = BotInfo(paused=None, new_entries_blocked=None, reason=None, updated_at=None)
    try:
        with sessions() as s:
            state = BotStateRepository(s).get()
            if state is None:
                engine.status = "offline"
            else:
                bot = BotInfo(
                    paused=state.paused,
                    new_entries_blocked=state.new_entries_blocked,
                    reason=state.reason,
                    updated_at=state.updated_at,
                )
                engine = _engine_info(
                    state.engine_instance_id, state.engine_heartbeat_at, now, heartbeat_stale_after
                )
                engine.next_job = state.next_job_name
                engine.next_job_at = state.next_job_at
    except Exception:
        database = "unavailable"

    return StatusResponse(
        mode="PAPER",
        server_time=now,
        database=database,
        market=_market_info(calendar, now),
        engine=engine,
        bot=bot,
        broker=Component(
            status="not_configured" if not settings.broker_configured else "not_implemented",
            detail=(
                "Alpaca paper credentials not set"
                if not settings.broker_configured
                else "Broker adapter arrives in Milestone 6; not connected"
            ),
        ),
        market_data=Component(
            status="not_implemented",
            detail="Market data unavailable: provider arrives in Milestone 2",
            data_source="unavailable",
        ),
        research=Component(
            status="not_configured" if not settings.research_configured else "not_implemented",
            detail="Claude research gate arrives in Milestone 4",
        ),
        predictions=Component(
            status="not_implemented",
            detail="Kronos unavailable: prediction worker arrives in Milestone 5",
        ),
    )


def _engine_info(
    instance_id: str | None, hb: datetime | None, now: datetime, stale_after: timedelta
) -> EngineInfo:
    if hb is None:
        return EngineInfo(
            status="offline",
            instance_id=instance_id,
            heartbeat_at=None,
            heartbeat_age_s=None,
            next_job=None,
            next_job_at=None,
        )
    age = (now - hb).total_seconds()
    status: Literal["online", "stale", "offline"] = (
        "online"
        if age <= stale_after.total_seconds()
        else "stale"
        if age <= 4 * stale_after.total_seconds()
        else "offline"
    )
    return EngineInfo(
        status=status,
        instance_id=instance_id,
        heartbeat_at=hb,
        heartbeat_age_s=round(age, 1),
        next_job=None,
        next_job_at=None,
    )


def _market_info(calendar: MarketCalendar, now: datetime) -> MarketInfo:
    today = now.astimezone(ET).date()
    s = calendar.session(today)
    return MarketInfo(
        phase=calendar.phase(now),
        session_date=today.isoformat() if s else None,
        open_et=s.open_et.isoformat() if s else None,
        close_et=s.close_et.isoformat() if s else None,
        is_early_close=s.is_early_close if s else None,
        next_session=calendar.next_session(today).isoformat(),
    )
