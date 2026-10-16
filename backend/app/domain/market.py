"""Market data domain models.

Prices are floats here (market observations); money in the accounting ledger uses Decimal.
Every bar/quote is validated on construction, so malformed provider data cannot reach
strategies or Kronos.
"""

import math
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Feed(StrEnum):
    IEX = "iex"  # single exchange, real-time on the free plan
    SIP = "sip"  # consolidated tape; free plan: history only, not the latest 15 minutes


def _price(v: float) -> float:
    if not math.isfinite(v) or v <= 0:
        raise ValueError("price must be finite and > 0")
    return v


def _check_ohlc(o: float, h: float, low: float, c: float) -> None:
    if h < max(o, c, low):
        raise ValueError("high below open/close/low")
    if low > min(o, c, h):
        raise ValueError("low above open/close/high")


class Adjustment(StrEnum):
    RAW = "raw"
    SPLIT = "split"
    ALL = "all"


class Bar(BaseModel):
    """One OHLCV bar. `start` is the bar's opening instant (UTC); the bar covers
    [start, start + timeframe) and is only observable after `end`."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    start: datetime
    timeframe_minutes: int = Field(gt=0)
    open: float
    high: float
    low: float
    close: float
    volume: int = Field(ge=0)
    trade_count: int | None = Field(default=None, ge=0)
    vwap: float | None = None

    @field_validator("start")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("bar start must be timezone-aware")
        return v.astimezone(UTC)

    @field_validator("open", "high", "low", "close")
    @classmethod
    def _positive_finite(cls, v: float) -> float:
        return _price(v)

    @model_validator(mode="after")
    def _ohlc_consistent(self) -> "Bar":
        _check_ohlc(self.open, self.high, self.low, self.close)
        return self

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.timeframe_minutes)


class DailyBar(BaseModel):
    """One regular-session day of OHLCV, labelled by its session date (ET). Used for cheap
    universe discovery, never as strategy input."""

    model_config = ConfigDict(frozen=True)

    symbol: str
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: int = Field(ge=0)
    trade_count: int | None = Field(default=None, ge=0)
    vwap: float | None = None

    @field_validator("open", "high", "low", "close")
    @classmethod
    def _positive_finite(cls, v: float) -> float:
        return _price(v)

    @model_validator(mode="after")
    def _ohlc_consistent(self) -> "DailyBar":
        _check_ohlc(self.open, self.high, self.low, self.close)
        return self

    @property
    def dollar_volume(self) -> float:
        return self.close * self.volume


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    ts: datetime
    bid: float = Field(ge=0)
    ask: float = Field(ge=0)
    bid_size: int = Field(ge=0)
    ask_size: int = Field(ge=0)

    @field_validator("ts")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("quote ts must be timezone-aware")
        return v.astimezone(UTC)

    @property
    def is_two_sided(self) -> bool:
        return self.bid > 0 and self.ask > 0 and self.ask >= self.bid

    @property
    def mid(self) -> float | None:
        return (self.bid + self.ask) / 2 if self.is_two_sided else None

    @property
    def spread_pct(self) -> float | None:
        """(ask - bid) / mid, or None when the quote is not usable (fail closed)."""
        mid = self.mid
        return (self.ask - self.bid) / mid if mid else None


class Provenance(BaseModel):
    """Where data came from. Stored with every dataset so live/delayed/historical are never
    confused (spec sections 24, 50)."""

    model_config = ConfigDict(frozen=True)

    provider: str
    feed: Feed
    adjustment: Adjustment
    received_at: datetime
