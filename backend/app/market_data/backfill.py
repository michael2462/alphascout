"""Historical bar backfill: provider -> regular-session filter -> quality check -> Parquet.

Every run is recorded in `bar_ingestions` (manifest) and the audit log. Runs are idempotent:
re-running the same range rewrites the same bars (newest fetch wins).

Work is done one symbol group at a time (all chunks of a group, then quality from what was
actually persisted), so memory stays bounded for multi-year, multi-hundred-symbol runs.

CLI:
    python -m app.market_data.backfill --symbols AAPL,MSFT --start 2025-08-01 --end 2026-10-15
    python -m app.market_data.backfill --universe m2-dev     # two years ending at its as-of
"""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import Clock, SystemClock
from app.core.joblock import hold_heavy_job
from app.db.models import BarIngestion, IngestionStatus, Severity
from app.db.session import make_engine, make_session_factory
from app.domain.market import Adjustment, Feed
from app.market_data.alpaca import AlpacaMarketData
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.provider import MarketDataProvider
from app.market_data.quality import QualityReport, assess_starts, regular_session_only
from app.obs.events import record_event
from app.obs.logging import configure_logging, get_logger
from app.universe.store import load as load_universe

SOURCE = "market_data.backfill"
SYMBOLS_PER_REQUEST = 50  # keeps URLs short; Alpaca's page limit applies across symbols
MISSING_SAMPLE = 20  # missing-bar timestamps kept per symbol in the manifest
log = get_logger(SOURCE)


@dataclass(frozen=True, slots=True)
class BackfillRequest:
    symbols: tuple[str, ...]
    start_day: date
    end_day: date  # inclusive
    timeframe_minutes: int = 5
    feed: Feed = Feed.SIP
    adjustment: Adjustment = Adjustment.SPLIT
    chunk_days: int = 31
    universe_hash: str | None = None  # content hash of the frozen universe, when used

    def __post_init__(self) -> None:
        if self.start_day > self.end_day:
            raise ValueError("start_day must be on or before end_day")
        if not self.symbols:
            raise ValueError("at least one symbol is required")


@dataclass
class BackfillResult:
    ingestion_id: int
    bars_written: int = 0
    bars_rejected: int = 0
    reports: dict[str, QualityReport] = field(default_factory=dict)

    @property
    def expected(self) -> int:
        return sum(r.expected_bars for r in self.reports.values())

    @property
    def missing(self) -> int:
        return sum(r.missing_count for r in self.reports.values())


def run_backfill(
    req: BackfillRequest,
    provider: MarketDataProvider,
    store: ParquetBarStore,
    calendar: MarketCalendar,
    sessions: sessionmaker[Session],
    clock: Clock | None = None,
) -> BackfillResult:
    clock = clock or SystemClock()
    symbols = tuple(sorted({s.strip().upper() for s in req.symbols}))
    days = _trading_days(req.start_day, req.end_day, calendar)
    if not days:
        raise ValueError("no trading sessions in the requested range")
    range_start = _session_open(days[0], calendar)
    range_end = _session_close(days[-1], calendar)

    with sessions() as s:
        row = BarIngestion(
            status=IngestionStatus.RUNNING.value,
            provider=provider.name,
            feed=req.feed.value,
            timeframe_minutes=req.timeframe_minutes,
            adjustment=req.adjustment.value,
            symbols={"symbols": list(symbols)},
            range_start=range_start,
            range_end=range_end,
            universe_hash=req.universe_hash,
        )
        s.add(row)
        s.flush()
        record_event(
            s,
            "market_data_backfill_started",
            Severity.INFO,
            SOURCE,
            payload={
                "ingestion_id": row.id,
                "symbols": len(symbols),
                "feed": req.feed.value,
                "start": str(req.start_day),
                "end": str(req.end_day),
                "universe_hash": req.universe_hash,
            },
        )
        s.commit()
        ingestion_id = row.id

    result = BackfillResult(ingestion_id=ingestion_id)
    chunks = _chunks(days, req.chunk_days)
    try:
        for i in range(0, len(symbols), SYMBOLS_PER_REQUEST):
            group = symbols[i : i + SYMBOLS_PER_REQUEST]
            for chunk in chunks:
                start = _session_open(chunk[0], calendar)
                end = _session_close(chunk[-1], calendar)
                batch = provider.get_bars(
                    group, req.timeframe_minutes, start, end, req.feed, req.adjustment
                )
                result.bars_rejected += len(batch.rejected)
                for sym, bars in batch.bars.items():
                    regular = regular_session_only(bars, calendar)
                    result.bars_written += store.write(
                        _key(provider.name, req, sym), regular, batch.provenance.received_at
                    )
            for sym in group:
                starts = store.starts(_key(provider.name, req, sym), range_start, range_end)
                result.reports[sym] = assess_starts(
                    sym, starts, req.timeframe_minutes, days, calendar
                )
            log.info(
                "backfill_group_done",
                done=min(i + SYMBOLS_PER_REQUEST, len(symbols)),
                total=len(symbols),
                bars_written=result.bars_written,
                missing=result.missing,
            )
    except Exception as exc:
        _finish(
            sessions,
            ingestion_id,
            clock,
            IngestionStatus.FAILED,
            result,
            error=f"{type(exc).__name__}: {exc}",
        )
        raise

    _finish(sessions, ingestion_id, clock, IngestionStatus.SUCCEEDED, result)
    return result


def _key(provider: str, req: BackfillRequest, sym: str) -> SeriesKey:
    return SeriesKey(provider, req.feed, req.timeframe_minutes, req.adjustment, sym)


def _finish(
    sessions: sessionmaker[Session],
    ingestion_id: int,
    clock: Clock,
    status: IngestionStatus,
    result: BackfillResult,
    error: str | None = None,
) -> None:
    quality = {
        sym: {
            "expected": r.expected_bars,
            "present": r.bars,
            "missing": r.missing_count,
            "completeness": round(r.completeness, 4),
            "sessions": r.sessions,
            "missing_sample": [t.isoformat() for t in r.missing[:MISSING_SAMPLE]],
        }
        for sym, r in result.reports.items()
    }
    with sessions() as s:
        row = s.get(BarIngestion, ingestion_id)
        assert row is not None
        row.status = status.value
        row.completed_at = clock.now()
        row.bars_written = result.bars_written
        row.bars_rejected = result.bars_rejected
        row.expected_bars = result.expected
        row.missing_bars = result.missing
        row.quality = quality
        row.error = error
        record_event(
            s,
            f"market_data_backfill_{status.value}",
            Severity.INFO if status is IngestionStatus.SUCCEEDED else Severity.ERROR,
            SOURCE,
            message=error,
            payload={
                "ingestion_id": ingestion_id,
                "bars_written": result.bars_written,
                "bars_rejected": result.bars_rejected,
                "missing": result.missing,
            },
        )
        s.commit()


def _trading_days(start: date, end: date, calendar: MarketCalendar) -> list[date]:
    days, d = [], start
    while d <= end:
        if calendar.is_trading_day(d):
            days.append(d)
        d += timedelta(days=1)
    return days


def _chunks(days: list[date], size_days: int) -> list[list[date]]:
    out: list[list[date]] = []
    for d in days:
        if out and (d - out[-1][0]).days < size_days:
            out[-1].append(d)
        else:
            out.append([d])
    return out


def _session_open(d: date, calendar: MarketCalendar) -> datetime:
    s = calendar.session(d)
    assert s is not None
    return s.open_utc


def _session_close(d: date, calendar: MarketCalendar) -> datetime:
    s = calendar.session(d)
    assert s is not None
    return s.close_utc


def two_years_ending(as_of: date) -> tuple[date, date]:
    """[as_of - 2 years + 1 day, as_of]: exactly two calendar years of sessions."""
    try:
        start = as_of.replace(year=as_of.year - 2)
    except ValueError:  # Feb 29
        start = as_of.replace(year=as_of.year - 2, day=28)
    return start + timedelta(days=1), as_of


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="Backfill historical bars into the Parquet store")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--symbols", help="comma-separated, e.g. AAPL,MSFT")
    which.add_argument("--universe", help="name of a frozen universe, e.g. m2-dev")
    p.add_argument("--start", type=date.fromisoformat, help="default (universe): as-of - 2y")
    p.add_argument("--end", type=date.fromisoformat, help="default (universe): its as-of")
    p.add_argument("--timeframe", type=int, default=5, help="minutes")
    p.add_argument("--feed", type=Feed, default=Feed.SIP, choices=list(Feed))
    p.add_argument(
        "--adjustment", type=Adjustment, default=Adjustment.SPLIT, choices=list(Adjustment)
    )
    p.add_argument("--chunk-days", type=int, default=31)
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    hold_heavy_job("backfill", Path(settings.data_dir))
    if not settings.market_data_configured:
        print(
            "Alpaca credentials are not set in the root .env; market data unavailable.",
            file=sys.stderr,
        )
        return 2
    assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
    provider = AlpacaMarketData(
        settings.alpaca_api_key_id.get_secret_value(),
        settings.alpaca_api_secret_key.get_secret_value(),
        settings.alpaca_data_plan,
    )
    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))

    universe_hash: str | None = None
    if args.universe:
        with sessions() as s:
            u = load_universe(s, args.universe)
            symbols = tuple(u.symbols)
            universe_hash = u.content_hash
            default_start, default_end = two_years_ending(u.as_of_session)
        print(f"universe {args.universe} ({u.kind}): {len(symbols)} symbols, hash {universe_hash}")
        start, end = args.start or default_start, args.end or default_end
    else:
        if not (args.start and args.end):
            p.error("--start and --end are required with --symbols")
        symbols = tuple(args.symbols.split(","))
        start, end = args.start, args.end

    req = BackfillRequest(
        symbols=symbols,
        start_day=start,
        end_day=end,
        timeframe_minutes=args.timeframe,
        feed=args.feed,
        adjustment=args.adjustment,
        chunk_days=args.chunk_days,
        universe_hash=universe_hash,
    )
    res = run_backfill(
        req, provider, ParquetBarStore(settings.data_dir), MarketCalendar(), sessions
    )
    print(
        f"ingestion {res.ingestion_id}: wrote {res.bars_written} bars, "
        f"rejected {res.bars_rejected}, missing {res.missing}/{res.expected} expected"
    )
    for sym, r in sorted(res.reports.items()):
        print(f"  {sym:6s} completeness {r.completeness:6.2%}  missing {r.missing_count}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
