"""Backfill: provider -> session filter -> Parquet + manifest + audit (real Postgres)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.db.models import BarIngestion, Event
from app.domain.market import Adjustment, Bar, Feed, Provenance
from app.market_data.backfill import BackfillRequest, run_backfill
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.provider import BarBatch, MarketDataError, QuoteBatch
from app.market_data.quality import expected_starts

pytestmark = pytest.mark.integration
NOW = datetime(2026, 10, 16, 22, 0, tzinfo=UTC)


class FakeProvider:
    """Emits every regular-session bar plus one pre-market bar, minus deliberate gaps."""

    name = "fake"

    def __init__(
        self, calendar: MarketCalendar, drop: set[datetime] | None = None, fail: bool = False
    ) -> None:
        self.calendar = calendar
        self.drop = drop or set()
        self.fail = fail
        self.calls = 0

    def get_bars(
        self,
        symbols: Sequence[str],
        timeframe_minutes: int,
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> BarBatch:
        self.calls += 1
        if self.fail:
            raise MarketDataError("simulated provider outage")
        batch = BarBatch(
            Provenance(provider=self.name, feed=feed, adjustment=adjustment, received_at=NOW)
        )
        d = start.date()
        while d <= end.date():
            grid = expected_starts(d, timeframe_minutes, self.calendar)
            if grid:
                grid = [grid[0] - timedelta(minutes=timeframe_minutes), *grid]  # pre-market
            for sym in symbols:
                for t in grid:
                    if t in self.drop:
                        continue
                    batch.bars.setdefault(sym, []).append(
                        Bar(
                            symbol=sym,
                            start=t,
                            timeframe_minutes=timeframe_minutes,
                            open=10,
                            high=11,
                            low=9,
                            close=10.5,
                            volume=100,
                        )
                    )
            d += timedelta(days=1)
        return batch

    def get_quotes(self, *a: object, **k: object) -> QuoteBatch:  # pragma: no cover
        raise NotImplementedError

    def get_latest_bars(self, *a: object, **k: object) -> BarBatch:  # pragma: no cover
        raise NotImplementedError


def test_backfill_stores_regular_session_and_records_quality(
    tmp_path: Path, session_factory: sessionmaker[Session]
) -> None:
    cal = MarketCalendar()
    gap = expected_starts(date(2026, 11, 27), 5, cal)[7]
    provider = FakeProvider(cal, drop={gap})
    store = ParquetBarStore(tmp_path)
    req = BackfillRequest(
        symbols=("aapl", "MSFT"),
        start_day=date(2026, 11, 25),
        end_day=date(2026, 11, 30),
        chunk_days=2,
    )
    res = run_backfill(req, provider, store, cal, session_factory, FixedClock(NOW))

    # 11/25 (78) + 11/26 holiday + 11/27 early close (42) + 11/30 (78) = 198 per symbol
    assert res.reports["AAPL"].expected_bars == 198
    assert res.reports["AAPL"].missing == [gap]
    assert res.missing == 2  # same gap for both symbols
    assert res.bars_written == 2 * 197  # pre-market bars filtered out
    assert provider.calls == 3  # chunks span <2 calendar days: [11/25], [11/27], [11/30]

    key = SeriesKey("fake", Feed.SIP, 5, Adjustment.SPLIT, "AAPL")
    stored = store.read(key, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
    assert len(stored) == 197

    with session_factory() as s:
        row = s.get(BarIngestion, res.ingestion_id)
        assert row is not None and row.status == "succeeded"
        assert row.symbols == {"symbols": ["AAPL", "MSFT"]}
        assert row.missing_bars == 2 and row.expected_bars == 396
        assert row.quality["AAPL"]["missing"] == 1
        types = list(s.scalars(select(Event.type).where(Event.source == "market_data.backfill")))
        assert "market_data_backfill_started" in types
        assert "market_data_backfill_succeeded" in types

    # Idempotent re-run: same stored rows.
    run_backfill(req, FakeProvider(cal, drop={gap}), store, cal, session_factory, FixedClock(NOW))
    assert (
        len(store.read(key, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)))
        == 197
    )


def test_backfill_failure_is_recorded_and_raised(
    tmp_path: Path, session_factory: sessionmaker[Session]
) -> None:
    cal = MarketCalendar()
    req = BackfillRequest(
        symbols=("AAPL",), start_day=date(2026, 10, 15), end_day=date(2026, 10, 15)
    )
    with pytest.raises(MarketDataError):
        run_backfill(
            req,
            FakeProvider(cal, fail=True),
            ParquetBarStore(tmp_path),
            cal,
            session_factory,
            FixedClock(NOW),
        )
    with session_factory() as s:
        row = s.scalars(select(BarIngestion).order_by(BarIngestion.id.desc())).first()
        assert row is not None and row.status == "failed"
        assert row.error is not None and "simulated provider outage" in row.error


def test_backfill_rejects_range_without_sessions(
    tmp_path: Path, session_factory: sessionmaker[Session]
) -> None:
    cal = MarketCalendar()
    req = BackfillRequest(
        symbols=("AAPL",), start_day=date(2026, 10, 17), end_day=date(2026, 10, 18)
    )
    with pytest.raises(ValueError, match="no trading sessions"):
        run_backfill(req, FakeProvider(cal), ParquetBarStore(tmp_path), cal, session_factory)
