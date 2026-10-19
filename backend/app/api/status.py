"""Status model: reports backend truth, including what is *not* available yet.

Nothing here fabricates market or account values. Components not built yet report
`not_implemented`, with the milestone that delivers them.
"""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.api.schemas import Component
from app.config.settings import Settings
from app.core.calendar import ET, MarketCalendar, SessionPhase
from app.db.repositories import BotStateRepository
from app.market_data.parquet_store import CoverageRow

if TYPE_CHECKING:
    from app.api.freshness import FreshnessEntry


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
    coverage: list[CoverageRow] | None = None,
    live: "list[FreshnessEntry] | None" = None,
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
        market_data=market_data_component(
            settings, coverage or [], live or [], calendar.phase(now)
        ),
        research=research_component(settings),
        predictions=Component(
            status="not_implemented",
            detail="Kronos unavailable: prediction worker arrives in Milestone 5",
        ),
    )


def research_component(settings: Settings) -> Component:
    if not settings.research_configured:
        return Component(
            status="not_configured", detail="Claude API key not set (ANTHROPIC_API_KEY)"
        )
    if not settings.filings_configured:
        return Component(
            status="degraded",
            detail="SEC_USER_AGENT not set: research bundles need EDGAR filing metadata",
        )
    return Component(
        status="ok",
        detail="Claude research gate (pre-market, shadow only; historical results contaminated)",
    )


def market_data_component(
    settings: Settings,
    coverage: list[CoverageRow],
    live: "list[FreshnessEntry]",
    phase: SessionPhase,
) -> Component:
    """Reports exactly what market data exists: the live probe of the real-time feed and the
    stored historical bars. Data is labelled live only while the probe is actually fresh."""
    observed = [e for e in live if e.as_of is not None]
    fresh = [e for e in live if e.status == "fresh"]
    errors = sorted({e.error for e in observed if e.error})

    if not observed and not coverage:
        reason = (
            "Alpaca credentials not set"
            if not settings.market_data_configured
            else "no live observation yet and no historical bars stored (run a backfill)"
        )
        return Component(
            status="not_configured" if not settings.market_data_configured else "unavailable",
            detail=f"Market data unavailable: {reason}",
            data_source="unavailable",
        )

    if not settings.market_data_configured:
        live_line = "Live IEX feed: unavailable (Alpaca credentials not set)."
    elif not observed:
        live_line = "Live IEX feed: no observation yet."
    else:
        newest = max(e.as_of for e in observed if e.as_of is not None)
        state = "fresh" if len(fresh) == len(live) else "stale"
        live_line = (
            f"Live IEX feed: {state} ({len(fresh)}/{len(live)} probe symbols fresh, "
            f"newest bar ends {newest.astimezone(ET):%H:%M} ET)."
        )
        if state == "stale" and phase is not SessionPhase.OPEN:
            live_line += " Market closed."
        if errors:
            live_line += f" Last error: {errors[0]}"

    if coverage:
        symbols = {c.symbol for c in coverage}
        feeds = ",".join(sorted({c.feed.upper() for c in coverage}))
        latest = max(c.last_start for c in coverage).astimezone(ET).date().isoformat()
        hist_line = f"Historical {feeds} bars for {len(symbols)} symbols through {latest}."
    else:
        hist_line = "No historical bars stored."

    live_ok = bool(observed) and len(fresh) == len(live)
    expected_fresh = phase is SessionPhase.OPEN and settings.market_data_configured
    degraded = bool(errors) or (expected_fresh and not live_ok)
    return Component(
        status="degraded" if degraded else "ok",
        detail=f"{live_line} {hist_line}",
        data_source="live" if fresh else "historical" if coverage else "unavailable",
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
