"""Incremental indicators on completed bars. Pure; reset at every integrity segment start.

They are the efficient equivalents of taking `market_data.integrity.lookback_window` at every
bar (a property test checks the equivalence). Gaps are skipped, never filled: the ATR uses the
previous *available* bar and the slot median only the slots that exist.
"""

from collections import deque
from collections.abc import Iterable
from datetime import date, datetime
from statistics import median


class RollingATR:
    """Simple mean of the last `period` true ranges. Needs period + 1 bars (each true range uses
    the previous available close); returns None until then."""

    def __init__(self, period: int) -> None:
        self.period = period
        self._tr: deque[float] = deque(maxlen=period)
        self._starts: deque[datetime] = deque(maxlen=period + 1)
        self._prev_close: float | None = None

    def reset(self) -> None:
        self._tr.clear()
        self._starts.clear()
        self._prev_close = None

    def update(self, start: datetime, high: float, low: float, close: float) -> float | None:
        if self._prev_close is not None:
            pc = self._prev_close
            self._tr.append(max(high - low, abs(high - pc), abs(low - pc)))
        self._starts.append(start)
        self._prev_close = close
        if len(self._tr) < self.period:
            return None
        return sum(self._tr) / self.period

    @property
    def window_starts(self) -> tuple[datetime, datetime] | None:
        """First and last bar start of the current window (period + 1 bars)."""
        if len(self._tr) < self.period:
            return None
        return self._starts[0], self._starts[-1]


class SlotVolumeHistory:
    """Volume per (time slot, session) within one integrity segment."""

    def __init__(self) -> None:
        self._v: dict[str, dict[date, int]] = {}

    def reset(self) -> None:
        self._v.clear()

    def add(self, slot: str, session: date, volume: int) -> None:
        self._v.setdefault(slot, {})[session] = volume

    def median(self, slot: str, sessions: Iterable[date]) -> tuple[float | None, int]:
        """Median over the sessions that have this slot, and how many do. Missing slots are
        absent, not zero."""
        by_session = self._v.get(slot, {})
        present = [by_session[s] for s in sessions if s in by_session]
        return (float(median(present)) if present else None), len(present)
