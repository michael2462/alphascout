"""Injectable clock. All internal time is timezone-aware UTC; ET is applied only at the edges."""

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Deterministic clock for tests, backtests and simulated sessions."""

    def __init__(self, at: datetime) -> None:
        self._now = require_aware(at).astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def set(self, at: datetime) -> None:
        self._now = require_aware(at).astimezone(UTC)

    def advance(self, delta: timedelta) -> None:
        self._now += delta


def require_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return dt
