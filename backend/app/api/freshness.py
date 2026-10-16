"""Market-data freshness as reported to the UI.

Two kinds of entries:
  - live:   the engine's probe of the real-time feed (Alpaca IEX latest 1-minute bars).
  - stored: the newest bar of each stored historical series (Parquet).
Status is computed here, at request time, from the bar end: fresh / stale / unavailable.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import DataSource
from app.config.settings import Settings
from app.db.models import MarketDataFreshness
from app.domain.market import Feed
from app.market_data.freshness import FreshnessPolicy, FreshnessState, assess_bar_end
from app.market_data.parquet_store import CoverageRow
from app.market_data.probe import LATEST_BAR_TIMEFRAME

FreshnessStatus = Literal["fresh", "stale", "unavailable"]
PROVIDER = "alpaca"


class FreshnessEntry(BaseModel):
    kind: Literal["live", "stored"]
    provider: str
    feed: str
    symbol: str | None  # None for an aggregated stored series
    symbols: int  # how many symbols the entry covers
    timeframe_minutes: int
    as_of: datetime | None  # end of the newest completed bar
    received_at: datetime | None
    checked_at: datetime | None
    age_s: float | None
    status: FreshnessStatus
    data_source: DataSource
    error: str | None


class FreshnessOut(BaseModel):
    server_time: datetime
    max_age_s: dict[str, float]  # per timeframe, e.g. {"1": 150.0}
    live: list[FreshnessEntry]
    stored: list[FreshnessEntry]


def live_entries(
    s: Session | None, settings: Settings, now: datetime, policy: FreshnessPolicy
) -> list[FreshnessEntry]:
    """One entry per configured probe symbol. Missing observations are explicit."""
    rows: dict[str, MarketDataFreshness] = {}
    db_error = False
    if s is not None:
        try:
            for row in s.scalars(
                select(MarketDataFreshness).where(
                    MarketDataFreshness.provider == PROVIDER,
                    MarketDataFreshness.feed == Feed.IEX.value,
                )
            ):
                rows[row.symbol] = row
        except Exception:
            db_error = True
    out: list[FreshnessEntry] = []
    for sym in settings.probe_symbols:
        r = rows.get(sym)
        if r is None:
            reason = (
                "Alpaca credentials not set"
                if not settings.market_data_configured
                else "database unavailable"
                if db_error
                else "no observation yet (engine probe has not run)"
            )
            out.append(_unavailable(sym, reason))
            continue
        end = (
            r.latest_bar_start + timedelta(minutes=r.timeframe_minutes)
            if r.latest_bar_start
            else None
        )
        f = assess_bar_end(end, r.timeframe_minutes, now, policy)
        out.append(
            FreshnessEntry(
                kind="live",
                provider=r.provider,
                feed=r.feed,
                symbol=sym,
                symbols=1,
                timeframe_minutes=r.timeframe_minutes,
                as_of=end,
                received_at=r.received_at,
                checked_at=r.checked_at,
                age_s=round(f.age.total_seconds(), 1) if f.age is not None else None,
                status=f.state.value,
                # "live" only when it actually is: stale real-time data is not live data.
                data_source="live" if f.state is FreshnessState.FRESH else "unavailable",
                error=r.error,
            )
        )
    return out


def stored_entries(
    coverage: list[CoverageRow], now: datetime, policy: FreshnessPolicy
) -> list[FreshnessEntry]:
    groups: dict[tuple[str, str, int, str], list[CoverageRow]] = defaultdict(list)
    for c in coverage:
        groups[(c.provider, c.feed, c.timeframe_minutes, c.adjustment)].append(c)
    out: list[FreshnessEntry] = []
    for (provider, feed, tf, _adj), rows in sorted(groups.items()):
        end = max(c.last_start for c in rows) + timedelta(minutes=tf)
        f = assess_bar_end(end, tf, now, policy)
        out.append(
            FreshnessEntry(
                kind="stored",
                provider=provider,
                feed=feed,
                symbol=None,
                symbols=len({c.symbol for c in rows}),
                timeframe_minutes=tf,
                as_of=end,
                received_at=max(c.received_at for c in rows),
                checked_at=None,
                age_s=round(f.age.total_seconds(), 1) if f.age is not None else None,
                status=f.state.value,
                data_source="historical",
                error=None,
            )
        )
    return out


def build_freshness(
    s: Session | None,
    settings: Settings,
    coverage: list[CoverageRow],
    now: datetime,
    policy: FreshnessPolicy,
) -> FreshnessOut:
    stored = stored_entries(coverage, now, policy)
    tfs = {LATEST_BAR_TIMEFRAME, *(e.timeframe_minutes for e in stored)}
    return FreshnessOut(
        server_time=now,
        max_age_s={str(tf): policy.max_age(tf).total_seconds() for tf in sorted(tfs)},
        live=live_entries(s, settings, now, policy),
        stored=stored,
    )


def _unavailable(symbol: str, reason: str) -> FreshnessEntry:
    return FreshnessEntry(
        kind="live",
        provider=PROVIDER,
        feed=Feed.IEX.value,
        symbol=symbol,
        symbols=1,
        timeframe_minutes=LATEST_BAR_TIMEFRAME,
        as_of=None,
        received_at=None,
        checked_at=None,
        age_s=None,
        status="unavailable",
        data_source="unavailable",
        error=reason,
    )
