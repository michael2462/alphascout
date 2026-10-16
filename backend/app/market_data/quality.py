"""Regular-session filtering and data-quality checks.

Missing bars are *reported*, never filled: a minute with no trades on the IEX feed is not the
same thing as zero volume, and inventing bars would corrupt volume statistics and Kronos input.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app.core.calendar import ET, MarketCalendar
from app.domain.market import Bar


def regular_session_only(bars: Iterable[Bar], calendar: MarketCalendar) -> list[Bar]:
    """Keep bars that lie entirely inside the regular session of their trading day
    (handles early closes and DST via the calendar)."""
    kept: list[Bar] = []
    cache: dict[date, tuple[datetime, datetime] | None] = {}
    for b in bars:
        day = b.start.astimezone(ET).date()
        if day not in cache:
            s = calendar.session(day)
            cache[day] = (s.open_utc, s.close_utc) if s else None
        window = cache[day]
        if window and window[0] <= b.start and b.end <= window[1]:
            kept.append(b)
    return kept


def expected_starts(day: date, timeframe_minutes: int, calendar: MarketCalendar) -> list[datetime]:
    s = calendar.session(day)
    if s is None:
        return []
    step = timedelta(minutes=timeframe_minutes)
    out: list[datetime] = []
    t = s.open_utc
    while t + step <= s.close_utc:
        out.append(t)
        t += step
    return out


@dataclass
class QualityReport:
    symbol: str
    timeframe_minutes: int
    sessions: int = 0
    bars: int = 0
    expected_bars: int = 0
    duplicates: int = 0
    out_of_session: int = 0
    missing: list[datetime] = field(default_factory=list)

    @property
    def missing_count(self) -> int:
        return len(self.missing)

    @property
    def completeness(self) -> float:
        return 1.0 if self.expected_bars == 0 else (self.bars / self.expected_bars)


def assess(
    symbol: str,
    bars: list[Bar],
    timeframe_minutes: int,
    days: Iterable[date],
    calendar: MarketCalendar,
) -> QualityReport:
    """Compare bars against the expected regular-session grid for `days`."""
    return assess_starts(symbol, [b.start for b in bars], timeframe_minutes, days, calendar)


def assess_starts(
    symbol: str,
    starts: list[datetime],
    timeframe_minutes: int,
    days: Iterable[date],
    calendar: MarketCalendar,
) -> QualityReport:
    """Same as `assess`, from bar start timestamps (e.g. read back from storage)."""
    rep = QualityReport(symbol=symbol, timeframe_minutes=timeframe_minutes)
    rep.duplicates = len(starts) - len(set(starts))
    present = set(starts)
    grid: set[datetime] = set()
    for d in days:
        exp = expected_starts(d, timeframe_minutes, calendar)
        if exp:
            rep.sessions += 1
            grid.update(exp)
    rep.expected_bars = len(grid)
    rep.bars = len(present & grid)
    rep.out_of_session = len(present - grid)
    rep.missing = sorted(grid - present)
    return rep
