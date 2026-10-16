"""Live market-data freshness probe, run by the engine.

Each run fetches the latest 1-minute bars for a few probe symbols from the real-time feed and
stores the observation (bar start, received time, last error). Freshness is *not* stored: the
API computes it from the bar time at read time, so if the engine or the feed stops, the status
turns stale on its own instead of freezing at "fresh".
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import MarketDataFreshness, Severity
from app.domain.market import Feed
from app.market_data.provider import MarketDataError, MarketDataProvider
from app.obs.events import record_event
from app.obs.logging import get_logger

SOURCE = "market_data.probe"
LATEST_BAR_TIMEFRAME = 1  # the latest-bar endpoint returns 1-minute bars
log = get_logger(SOURCE)


class FreshnessProbe:
    def __init__(
        self,
        provider: MarketDataProvider,
        symbols: Sequence[str],
        feed: Feed = Feed.IEX,
        interval: timedelta = timedelta(seconds=30),
    ) -> None:
        if not symbols:
            raise ValueError("at least one probe symbol is required")
        self.provider = provider
        self.symbols = tuple(sorted({s.strip().upper() for s in symbols}))
        self.feed = feed
        self.interval = interval
        self._last_run: datetime | None = None
        self._failing = False

    def run_if_due(self, s: Session, now: datetime) -> bool:
        if self._last_run is not None and now - self._last_run < self.interval:
            return False
        self._last_run = now
        self.run(s, now)
        return True

    def run(self, s: Session, now: datetime) -> None:
        """One probe. Never raises for provider failures: they are recorded per symbol."""
        try:
            batch = self.provider.get_latest_bars(self.symbols, self.feed)
        except MarketDataError as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
            for sym in self.symbols:
                self._upsert(s, sym, None, None, now, error)
            self._transition(s, failing=True, error=error)
            return

        for sym in self.symbols:
            bars = batch.bars.get(sym) or []
            if bars:
                latest = max(bars, key=lambda b: b.start)
                self._upsert(s, sym, latest.start, batch.provenance.received_at, now, None)
            else:
                self._upsert(s, sym, None, None, now, "no bar returned by provider")
        self._transition(s, failing=False, error=None)

    def _upsert(
        self,
        s: Session,
        symbol: str,
        bar_start: datetime | None,
        received_at: datetime | None,
        checked_at: datetime,
        error: str | None,
    ) -> None:
        values = {
            "provider": self.provider.name,
            "feed": self.feed.value,
            "symbol": symbol,
            "timeframe_minutes": LATEST_BAR_TIMEFRAME,
            "latest_bar_start": bar_start,
            "received_at": received_at,
            "checked_at": checked_at,
            "error": error,
        }
        update = {"checked_at": checked_at, "error": error}
        if bar_start is not None:
            # A failed probe keeps the last good observation, so its age keeps growing.
            update |= {"latest_bar_start": bar_start, "received_at": received_at}
        s.execute(
            insert(MarketDataFreshness)
            .values(**values)
            .on_conflict_do_update(
                index_elements=["provider", "feed", "symbol", "timeframe_minutes"], set_=update
            )
        )

    def _transition(self, s: Session, *, failing: bool, error: str | None) -> None:
        """Audit only state changes, so a long outage is one event, not one per probe."""
        if failing == self._failing:
            return
        self._failing = failing
        record_event(
            s,
            "market_data_probe_failed" if failing else "market_data_probe_recovered",
            Severity.WARNING if failing else Severity.INFO,
            SOURCE,
            message=error,
            payload={"provider": self.provider.name, "feed": self.feed.value},
        )
        if failing:
            log.warning("market_data_probe_failed", error=error)
        else:
            log.info("market_data_probe_recovered")
