"""The only data entry point for backtests and experiments.

Bars come exclusively from `EligibleBarReader` (integrity boundaries applied, raw Parquet never
touched, gaps never filled), and nothing at or after the holdout start can be read.
"""

from datetime import date

from app.core.calendar import MarketCalendar
from app.domain.market import Bar
from app.experiments.holdout import assert_development
from app.market_data.integrity import EligibleBarReader


class ResearchDataAccess:
    def __init__(self, reader: EligibleBarReader, calendar: MarketCalendar) -> None:
        self.reader = reader
        self.calendar = calendar
        self.reads: list[tuple[str, date, date]] = []  # audit trail of every range read

    def read_segments(self, symbol: str, first_day: date, last_day: date) -> list[list[Bar]]:
        """Eligible bars of sessions first_day..last_day (inclusive), split at boundaries."""
        if first_day > last_day:
            raise ValueError("first_day must not be after last_day")
        assert_development(last_day, f"bar read for {symbol}")
        cal = self.calendar
        first = first_day if cal.is_trading_day(first_day) else cal.next_session(first_day)
        last = last_day if cal.is_trading_day(last_day) else cal.previous_session(last_day)
        if first > last:
            return []
        start, end = cal.session(first), cal.session(last)
        assert start is not None and end is not None
        self.reads.append((symbol, start.day, end.day))
        return self.reader.read_segments(symbol, start.open_utc, end.close_utc)
