"""Market calendar (holidays, early closes, DST), clock injection and deterministic IDs."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.calendar import ET, MarketCalendar, SessionPhase
from app.core.clock import FixedClock, SystemClock
from app.core.ids import client_order_id, trade_intent_id

DAY = date(2026, 10, 16)
TS = datetime(2026, 10, 16, 13, 40, tzinfo=UTC)


@pytest.fixture(scope="module")
def cal() -> MarketCalendar:
    return MarketCalendar()


@pytest.mark.parametrize(
    "day",
    [
        date(2026, 11, 26),  # Thanksgiving
        date(2026, 12, 25),  # Christmas
        date(2026, 7, 3),  # Independence Day observed (July 4 is a Saturday)
        date(2026, 6, 19),  # Juneteenth
        date(2026, 10, 17),  # Saturday
        date(2026, 10, 18),  # Sunday
    ],
)
def test_non_trading_days(cal: MarketCalendar, day: date) -> None:
    assert cal.is_trading_day(day) is False
    assert cal.session(day) is None


def test_regular_day(cal: MarketCalendar) -> None:
    s = cal.session(DAY)
    assert s is not None
    assert s.open_utc == datetime(2026, 10, 16, 13, 30, tzinfo=UTC)
    assert s.close_utc == datetime(2026, 10, 16, 20, 0, tzinfo=UTC)
    assert (s.open_et.hour, s.open_et.minute) == (9, 30)
    assert s.is_early_close is False


def test_early_close_day_after_thanksgiving(cal: MarketCalendar) -> None:
    s = cal.session(date(2026, 11, 27))
    assert s is not None
    assert s.is_early_close is True
    assert (s.close_et.hour, s.close_et.minute) == (13, 0)
    assert s.close_utc == datetime(2026, 11, 27, 18, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("day", "open_utc_hour"),
    [
        (date(2026, 3, 6), 14),  # EST, Friday before DST starts (2026-03-08)
        (date(2026, 3, 9), 13),  # EDT, Monday after
        (date(2026, 10, 30), 13),  # EDT, Friday before DST ends (2026-11-01)
        (date(2026, 11, 2), 14),  # EST, Monday after
    ],
)
def test_dst_transitions(cal: MarketCalendar, day: date, open_utc_hour: int) -> None:
    s = cal.session(day)
    assert s is not None
    assert (s.open_utc.hour, s.open_utc.minute) == (open_utc_hour, 30)
    assert (s.open_et.hour, s.open_et.minute) == (9, 30)


def test_next_session_skips_holiday_and_weekend(cal: MarketCalendar) -> None:
    assert cal.next_session(date(2026, 11, 25)) == date(2026, 11, 27)
    assert cal.next_session(DAY) == date(2026, 10, 19)
    assert cal.next_session(date(2026, 10, 17)) == date(2026, 10, 19)


def _et(h: int, m: int, d: date = DAY) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ET)


def test_phase(cal: MarketCalendar) -> None:
    assert cal.phase(_et(8, 0)) is SessionPhase.PRE_MARKET
    assert cal.phase(_et(9, 30)) is SessionPhase.OPEN
    assert cal.phase(_et(15, 59)) is SessionPhase.OPEN
    assert cal.phase(_et(16, 0)) is SessionPhase.POST_MARKET
    assert cal.phase(_et(12, 0, date(2026, 10, 17))) is SessionPhase.CLOSED_DAY
    # Early close: 13:30 ET on 2026-11-27 is already after the close.
    assert cal.phase(_et(13, 30, date(2026, 11, 27))) is SessionPhase.POST_MARKET


def test_phase_rejects_naive_datetime(cal: MarketCalendar) -> None:
    naive = datetime(2026, 10, 16, 10, 0)  # noqa: DTZ001
    with pytest.raises(ValueError, match="timezone-aware"):
        cal.phase(naive)


def test_fixed_clock() -> None:
    clock = FixedClock(TS)
    assert clock.now() == TS
    clock.advance(timedelta(minutes=5))
    assert clock.now() == TS + timedelta(minutes=5)
    with pytest.raises(ValueError, match="timezone-aware"):
        FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001


def test_system_clock_is_utc_aware() -> None:
    assert SystemClock().now().tzinfo is UTC


def test_trade_intent_id_is_deterministic_and_sensitive() -> None:
    a = trade_intent_id("orb-v1", "A", "aapl", DAY, TS)
    assert a == trade_intent_id("orb-v1", "A", "AAPL", DAY, TS)  # symbol case-insensitive
    assert a == trade_intent_id("orb-v1", "A", "AAPL", DAY, TS.astimezone(ET))  # same instant
    assert a != trade_intent_id("orb-v1", "B", "AAPL", DAY, TS)
    assert a != trade_intent_id("orb-v2", "A", "AAPL", DAY, TS)
    assert a != trade_intent_id("orb-v1", "A", "AAPL", DAY, TS + timedelta(minutes=5))
    assert len(a) == 32


def test_client_order_id_derivation() -> None:
    intent = trade_intent_id("orb-v1", "A", "AAPL", DAY, TS)
    entry = client_order_id(intent, "entry")
    assert entry == client_order_id(intent, "entry")
    assert entry != client_order_id(intent, "exit")
    assert entry != client_order_id(intent, "entry", attempt=1)
    assert entry.startswith("as-")
    assert len(entry) <= 48  # conservative until Alpaca's limit is verified in M6


def test_trade_intent_id_rejects_naive_timestamp() -> None:
    naive = datetime(2026, 10, 16, 9, 40)  # noqa: DTZ001
    with pytest.raises(ValueError, match="timezone-aware"):
        trade_intent_id("orb-v1", "A", "AAPL", DAY, naive)
