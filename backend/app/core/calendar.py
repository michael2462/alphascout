"""US equity market calendar (NYSE / XNYS).

Backed by `exchange_calendars` for holidays, early closes and DST. In live operation the
broker's own clock/calendar endpoints will be cross-checked against this (Milestone 6/7);
any disagreement fails closed.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd

from app.core.clock import require_aware

ET = ZoneInfo("America/New_York")
_REGULAR_CLOSE_ET = (16, 0)


class SessionPhase(StrEnum):
    CLOSED_DAY = "closed_day"  # weekend or holiday
    PRE_MARKET = "pre_market"  # trading day, before the regular open
    OPEN = "open"  # regular session
    POST_MARKET = "post_market"  # trading day, after the regular close


@dataclass(frozen=True, slots=True)
class SessionTimes:
    day: date
    open_utc: datetime
    close_utc: datetime

    @property
    def open_et(self) -> datetime:
        return self.open_utc.astimezone(ET)

    @property
    def close_et(self) -> datetime:
        return self.close_utc.astimezone(ET)

    @property
    def is_early_close(self) -> bool:
        c = self.close_et
        return (c.hour, c.minute) < _REGULAR_CLOSE_ET


class MarketCalendar:
    def __init__(self, exchange: str = "XNYS") -> None:
        self._cal = xcals.get_calendar(exchange)

    def is_trading_day(self, day: date) -> bool:
        return bool(self._cal.is_session(pd.Timestamp(day)))

    def session(self, day: date) -> SessionTimes | None:
        if not self.is_trading_day(day):
            return None
        ts = pd.Timestamp(day)
        return SessionTimes(
            day=day,
            open_utc=_to_utc(self._cal.session_open(ts)),
            close_utc=_to_utc(self._cal.session_close(ts)),
        )

    def next_session(self, day: date) -> date:
        """First trading day strictly after `day`."""
        ts = pd.Timestamp(day)
        if self._cal.is_session(ts):
            nxt = self._cal.next_session(ts)
        else:
            nxt = self._cal.date_to_session(ts, direction="next")
        result: date = nxt.date()
        return result

    def previous_session(self, day: date) -> date:
        """Last trading day strictly before `day`."""
        ts = pd.Timestamp(day)
        if self._cal.is_session(ts):
            prev = self._cal.previous_session(ts)
        else:
            prev = self._cal.date_to_session(ts, direction="previous")
        result: date = prev.date()
        return result

    def sessions_ending(self, day: date, count: int) -> list[date]:
        """The `count` trading days ending at `day` (inclusive), ascending."""
        if not self.is_trading_day(day):
            raise ValueError(f"{day} is not a trading day")
        out = [day]
        while len(out) < count:
            out.append(self.previous_session(out[-1]))
        return out[::-1]

    def latest_completed_session(self, at: datetime, settle: timedelta) -> date:
        """Most recent session whose close is at least `settle` before `at`."""
        at_utc = require_aware(at).astimezone(UTC)
        d = at_utc.astimezone(ET).date()
        s = self.session(d)
        if s is not None and at_utc >= s.close_utc + settle:
            return d
        return self.previous_session(d)

    def phase(self, at: datetime) -> SessionPhase:
        at_et = require_aware(at).astimezone(ET)
        s = self.session(at_et.date())
        if s is None:
            return SessionPhase.CLOSED_DAY
        at_utc = at.astimezone(UTC)
        if at_utc < s.open_utc:
            return SessionPhase.PRE_MARKET
        if at_utc < s.close_utc:
            return SessionPhase.OPEN
        return SessionPhase.POST_MARKET


def _to_utc(ts: pd.Timestamp) -> datetime:
    py: datetime = ts.tz_convert("UTC").to_pydatetime()
    return py.astimezone(UTC)
