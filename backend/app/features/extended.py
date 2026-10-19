"""Extended-hours (pre-market) 5-minute bars in a separate store.

Root: `<data_dir>/research/bars_ext` (same Parquet layout and `SeriesKey` as the canonical
store, but a different root, so the canonical regular-session history is never touched).
Window ingested per session: 04:00 ET .. 09:30 ET (half-open, so the 09:30 bar is excluded).

Live parity: on the Alpaca Basic plan SIP data lags 15 minutes, so a 09:25 ET decision can
only see pre-market bars that ended by about 09:10. `PREMARKET_DATA_THROUGH_ET` fixes that
cutoff for backtests and live alike. Integrity boundaries (FIG, GRML, CTVA) apply through
`EligibleBarReader`; the holdout guard applies through `ExtendedBarAccess`.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from pathlib import Path

from app.core.calendar import ET, MarketCalendar
from app.domain.market import Adjustment, Bar, Feed
from app.experiments.holdout import assert_development
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.provider import MarketDataProvider
from app.obs.logging import get_logger

PREMARKET_OPEN_ET = time(4, 0)
PREMARKET_DATA_THROUGH_ET = time(9, 10)  # Basic plan: SIP visible 15 min late at 09:25
SYMBOLS_PER_REQUEST = 50
FLUSH_EVERY_SESSIONS = 20
log = get_logger("features.extended")


def ext_root(data_dir: Path) -> Path:
    return Path(data_dir) / "research" / "bars_ext"


def premarket_window(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, PREMARKET_OPEN_ET, tzinfo=ET).astimezone(UTC)
    end = datetime.combine(day, time(9, 30), tzinfo=ET).astimezone(UTC)
    return start, end


@dataclass
class ExtIngestResult:
    sessions: int = 0
    requests: int = 0
    bars_written: int = 0
    rejected: int = 0
    per_symbol: dict[str, int] = field(default_factory=dict)


def ingest_premarket(
    provider: MarketDataProvider,
    store: ParquetBarStore,
    calendar: MarketCalendar,
    symbols: list[str],
    first_day: date,
    last_day: date,
    feed: Feed = Feed.SIP,
    adjustment: Adjustment = Adjustment.SPLIT,
) -> ExtIngestResult:
    """Fetch and store pre-market bars session by session. Insert/merge only."""
    assert_development(last_day, "pre-market ingestion")
    res = ExtIngestResult()
    syms = sorted({s.upper() for s in symbols})
    day = first_day if calendar.is_trading_day(first_day) else calendar.next_session(first_day)
    buffer: dict[str, list[Bar]] = {}
    received: datetime | None = None

    def flush() -> None:
        nonlocal received
        for sym, bars in buffer.items():
            key = SeriesKey(provider.name, feed, 5, adjustment, sym)
            assert received is not None
            n = store.write(key, bars, received)
            res.bars_written += n
            res.per_symbol[sym] = res.per_symbol.get(sym, 0) + n
        buffer.clear()

    while day <= last_day:
        start, end = premarket_window(day)
        for i in range(0, len(syms), SYMBOLS_PER_REQUEST):
            group = syms[i : i + SYMBOLS_PER_REQUEST]
            batch = provider.get_bars(group, 5, start, end, feed, adjustment)
            res.requests += 1
            res.rejected += len(batch.rejected)
            received = batch.provenance.received_at
            for sym, bars in batch.bars.items():
                buffer.setdefault(sym, []).extend(bars)
        res.sessions += 1
        if res.sessions % FLUSH_EVERY_SESSIONS == 0:
            flush()  # one bounded merge per symbol per FLUSH_EVERY_SESSIONS sessions
        if res.sessions % 20 == 0:
            log.info(
                "premarket_ingest_progress",
                sessions=res.sessions,
                through=day.isoformat(),
                bars=res.bars_written,
                requests=res.requests,
            )
        day = calendar.next_session(day)
    flush()
    return res


class ExtendedBarAccess:
    """Holdout-guarded, integrity-aware reads of the pre-market store."""

    def __init__(self, reader: EligibleBarReader, calendar: MarketCalendar) -> None:
        self.reader, self.calendar = reader, calendar

    def premarket_bars(self, symbol: str, day: date) -> list[Bar]:
        """Pre-market bars of `day` that ended by PREMARKET_DATA_THROUGH_ET (live parity)."""
        assert_development(day, f"pre-market read for {symbol}")
        start, _ = premarket_window(day)
        through = datetime.combine(day, PREMARKET_DATA_THROUGH_ET, tzinfo=ET).astimezone(UTC)
        segs = self.reader.read_segments(symbol, start, through)
        # A discontinuity inside the pre-market window is not a case we model: keep the last
        # segment so no window mixes two price regimes.
        return [b for b in (segs[-1] if segs else []) if b.end <= through]

    def premarket_sessions(self, symbol: str, days: list[date]) -> dict[date, list[Bar]]:
        return {d: self.premarket_bars(symbol, d) for d in days}


def premarket_volume_and_close(bars: list[Bar]) -> tuple[float, float | None]:
    vol = float(sum(b.volume for b in bars))
    close = bars[-1].close if bars else None
    return vol, close


def through_time(day: date) -> datetime:
    return datetime.combine(day, PREMARKET_DATA_THROUGH_ET, tzinfo=ET).astimezone(UTC)


__all__ = [
    "PREMARKET_DATA_THROUGH_ET",
    "ExtIngestResult",
    "ExtendedBarAccess",
    "ext_root",
    "ingest_premarket",
    "premarket_volume_and_close",
    "premarket_window",
    "through_time",
]
