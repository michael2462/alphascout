"""Daily schedule respects holidays, early closes and DST."""

from datetime import date, datetime, time, timedelta

import pytest

from app.core.calendar import ET, MarketCalendar
from app.engine.scheduler import DailySchedule, JobSpec


@pytest.fixture(scope="module")
def sched() -> DailySchedule:
    return DailySchedule(MarketCalendar())


def _times(sched: DailySchedule, d: date) -> dict[str, tuple[int, int]]:
    return {r.job.name: (r.at.hour, r.at.minute) for r in sched.runs_for(d)}


def test_regular_day_schedule(sched: DailySchedule) -> None:
    assert _times(sched, date(2026, 10, 16)) == {
        "research_start": (8, 0),
        "universe_freeze": (9, 0),
        "opening_range_complete": (9, 35),
        "no_new_entries": (15, 30),
        "eod_liquidation": (15, 45),
        "daily_report": (16, 15),
    }


def test_early_close_shifts_close_relative_jobs(sched: DailySchedule) -> None:
    t = _times(sched, date(2026, 11, 27))  # 13:00 ET close
    assert t["no_new_entries"] == (12, 30)
    assert t["eod_liquidation"] == (12, 45)
    assert t["daily_report"] == (13, 15)
    assert t["research_start"] == (8, 0)


def test_holiday_and_weekend_have_no_jobs(sched: DailySchedule) -> None:
    assert sched.runs_for(date(2026, 11, 26)) == []
    assert sched.runs_for(date(2026, 10, 17)) == []


def test_next_run_rolls_over_weekend(sched: DailySchedule) -> None:
    friday_evening = datetime(2026, 10, 16, 17, 0, tzinfo=ET)
    nxt = sched.next_run(friday_evening)
    assert nxt is not None
    assert nxt.job.name == "research_start"
    assert nxt.at == datetime(2026, 10, 19, 8, 0, tzinfo=ET)


def test_next_run_within_day(sched: DailySchedule) -> None:
    nxt = sched.next_run(datetime(2026, 10, 16, 9, 31, tzinfo=ET))
    assert nxt is not None and nxt.job.name == "opening_range_complete"


def test_dst_keeps_et_wall_clock(sched: DailySchedule) -> None:
    before = sched.runs_for(date(2026, 10, 30))[0].at
    after = sched.runs_for(date(2026, 11, 2))[0].at
    assert (before.hour, after.hour) == (8, 8)
    assert before.utcoffset() == timedelta(hours=-4)
    assert after.utcoffset() == timedelta(hours=-5)


def test_jobspec_requires_exactly_one_anchor() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        JobSpec("bad", "x")
    with pytest.raises(ValueError, match="exactly one"):
        JobSpec("bad", "x", at_et=time(8), close_offset=timedelta(0))
