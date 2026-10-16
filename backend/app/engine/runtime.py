"""The engine process: the only component allowed to change operational state.

Phase 1 responsibilities: hold the leader lease, write a heartbeat, apply operator commands,
and publish the next scheduled process. Trading jobs are added in later milestones.
"""

import signal
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import Settings, get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import Clock, SystemClock
from app.db.models import BotState, Command, CommandStatus, CommandType, Severity
from app.db.repositories import BotStateRepository, CommandRepository
from app.db.session import make_engine, make_session_factory
from app.engine.leader import LeaderLease
from app.engine.scheduler import DailySchedule
from app.market_data.alpaca import DATA_BASE_URL, AlpacaMarketData
from app.market_data.probe import FreshnessProbe
from app.obs.events import record_event
from app.obs.logging import configure_logging, get_logger

SOURCE = "engine"
log = get_logger(SOURCE)


@dataclass
class EngineRuntime:
    db: Engine
    sessions: sessionmaker[Session]
    schedule: DailySchedule
    clock: Clock = field(default_factory=SystemClock)
    instance_id: str = field(default_factory=lambda: f"engine-{uuid.uuid4().hex[:12]}")
    probe: FreshnessProbe | None = None

    def __post_init__(self) -> None:
        self.lease = LeaderLease(self.db)

    # -- lifecycle -------------------------------------------------------------------------

    def ensure_leader(self) -> bool:
        was_held = self.lease.held
        if self.lease.try_acquire():
            if not was_held:
                with self.sessions() as s:
                    record_event(
                        s,
                        "engine_leader_acquired",
                        Severity.INFO,
                        SOURCE,
                        payload={"instance_id": self.instance_id},
                    )
                    s.commit()
            return True
        if was_held:
            # We held the lease and lost it: stop acting immediately (fail closed).
            log.critical("engine_leader_lost", instance_id=self.instance_id)
        return False

    def tick(self) -> bool:
        """One engine iteration. Returns False (and does nothing) when not the leader."""
        if not self.ensure_leader():
            return False
        now = self.clock.now()
        with self.sessions() as s:
            state = BotStateRepository(s).get_or_create()
            self._apply_commands(s, state, now)
            nxt = self.schedule.next_run(now)
            state.engine_instance_id = self.instance_id
            state.engine_heartbeat_at = now
            state.next_job_name = nxt.job.name if nxt else None
            state.next_job_at = nxt.at if nxt else None
            s.commit()
        self._probe_market_data(now)
        return True

    def _probe_market_data(self, now: datetime) -> None:
        if self.probe is None:
            return
        try:
            with self.sessions() as s:
                if self.probe.run_if_due(s, now):
                    s.commit()
        except Exception:
            # Freshness bookkeeping must never stop command handling or the heartbeat.
            log.exception("market_data_probe_error")

    def shutdown(self) -> None:
        if self.lease.held:
            with self.sessions() as s:
                record_event(
                    s,
                    "engine_stopped",
                    Severity.INFO,
                    SOURCE,
                    payload={"instance_id": self.instance_id},
                )
                s.commit()
        self.lease.release()

    # -- commands --------------------------------------------------------------------------

    def _apply_commands(self, s: Session, state: BotState, now: datetime) -> None:
        repo = CommandRepository(s)
        for cmd in repo.claim_pending():
            result = _apply(cmd, state, now)
            repo.mark(cmd, CommandStatus.APPLIED, now, result)
            record_event(
                s,
                "command_applied",
                Severity.WARNING,
                SOURCE,
                message=result,
                payload={"command_id": cmd.id, "type": cmd.type, "requested_by": cmd.requested_by},
            )


def _apply(cmd: Command, state: BotState, now: datetime) -> str:
    kind = CommandType(cmd.type)
    state.updated_at = now
    state.reason = cmd.reason
    if kind is CommandType.PAUSE:
        state.paused = True
        return "bot paused: scheduled trading activity suspended"
    if kind is CommandType.RESUME:
        state.paused = False
        return "bot resumed"
    if kind is CommandType.STOP_NEW_TRADES:
        state.new_entries_blocked = True
        return "new entries blocked; existing positions remain managed"
    state.new_entries_blocked = False
    return "new entries allowed"


def build_runtime(settings: Settings) -> EngineRuntime:
    db = make_engine(settings.database_url.get_secret_value())
    return EngineRuntime(
        db=db,
        sessions=make_session_factory(db),
        schedule=DailySchedule(MarketCalendar()),
        probe=build_probe(settings),
    )


def build_probe(settings: Settings) -> FreshnessProbe | None:
    if not settings.market_data_configured:
        return None
    assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
    provider = AlpacaMarketData(
        settings.alpaca_api_key_id.get_secret_value(),
        settings.alpaca_api_secret_key.get_secret_value(),
        settings.alpaca_data_plan,
        # Short timeout, one retry: a slow provider must not stall the engine loop.
        client=httpx.Client(base_url=DATA_BASE_URL, timeout=10.0),
        max_retries=1,
    )
    return FreshnessProbe(
        provider,
        settings.probe_symbols,
        interval=timedelta(seconds=settings.market_data_probe_seconds),
    )


def main() -> None:  # pragma: no cover - process entrypoint, exercised in docker smoke test
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = build_runtime(settings)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    log.info("engine_starting", instance_id=rt.instance_id, mode=settings.trading_mode)
    while not stop.is_set():
        try:
            if not rt.tick():
                log.info("engine_standby", detail="another engine holds the leader lease")
        except Exception:
            log.exception("engine_tick_failed")
        stop.wait(settings.engine_heartbeat_seconds)
    rt.shutdown()
    log.info("engine_stopped", instance_id=rt.instance_id)


if __name__ == "__main__":  # pragma: no cover
    main()
