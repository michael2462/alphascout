"""Market data provider interface. Providers are replaceable (spec section 24)."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from app.domain.market import Adjustment, Bar, DailyBar, Feed, Provenance, Quote


class MarketDataError(Exception):
    """Base class: any provider failure. Callers must fail closed on it."""


class DataEntitlementError(MarketDataError):
    """The request needs data the current subscription does not include (e.g. recent SIP on
    the free plan). Raised instead of silently substituting another feed or a shorter range."""


class AuthenticationError(MarketDataError):
    pass


@dataclass(frozen=True, slots=True)
class RejectedRecord:
    symbol: str
    raw: dict[str, object]
    reason: str


@dataclass
class BarBatch:
    provenance: Provenance
    bars: dict[str, list[Bar]] = field(default_factory=dict)
    rejected: list[RejectedRecord] = field(default_factory=list)

    def count(self) -> int:
        return sum(len(v) for v in self.bars.values())


@dataclass
class DailyBarBatch:
    provenance: Provenance
    bars: dict[str, list[DailyBar]] = field(default_factory=dict)
    rejected: list[RejectedRecord] = field(default_factory=list)


@dataclass
class QuoteBatch:
    provenance: Provenance
    quotes: dict[str, list[Quote]] = field(default_factory=dict)
    rejected: list[RejectedRecord] = field(default_factory=list)
    truncated: bool = False  # True when max_records stopped the download early


class MarketDataProvider(Protocol):
    name: str

    def get_bars(
        self,
        symbols: Sequence[str],
        timeframe_minutes: int,
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> BarBatch: ...

    def get_daily_bars(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> DailyBarBatch: ...

    def get_quotes(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        max_records: int = 10_000,
    ) -> QuoteBatch: ...

    def get_latest_bars(self, symbols: Sequence[str], feed: Feed) -> BarBatch: ...
