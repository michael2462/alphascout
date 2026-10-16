"""Calendar-aware daily schedule (spec section 7).

Phase 1 only *describes* the schedule (so the UI can show the next process); jobs get actions
in later milestones. Times are ET wall-clock anchored to the session, so early closes and DST
are handled by the calendar rather than by hard-coded UTC times:

- fixed ET times anchor to the calendar day of a trading session (e.g. 08:00 research);
- close-relative times anchor to that day's actual close (13:00 on early-close days).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from app.core.calendar import ET, MarketCalendar, SessionTimes
from app.core.clock import require_aware


@dataclass(frozen=True, slots=True)
class JobSpec:
    name: str
    description: str
    at_et: time | None = None  # fixed ET wall-clock time on the session day
    open_offset: timedelta | None = None  # relative to the session open
    close_offset: timedelta | None = None  # relative to the session close

    def __post_init__(self) -> None:
        anchors = [self.at_et, self.open_offset, self.close_offset]
        if sum(a is not None for a in anchors) != 1:
            raise ValueError(f"job {self.name!r} needs exactly one time anchor")

    def run_at(self, session: SessionTimes) -> datetime:
        if self.at_et is not None:
            return datetime.combine(session.day, self.at_et, tzinfo=ET)
        if self.open_offset is not None:
            return session.open_et + self.open_offset
        assert self.close_offset is not None
        return session.close_et + self.close_offset


DEFAULT_JOBS: tuple[JobSpec, ...] = (
    JobSpec("research_start", "Market research begins", at_et=time(8, 0)),
    JobSpec("universe_freeze", "Candidate universe frozen", at_et=time(9, 0)),
    JobSpec("opening_range_complete", "Opening range observed", open_offset=timedelta(minutes=5)),
    JobSpec("no_new_entries", "No new positions", close_offset=timedelta(minutes=-30)),
    JobSpec(
        "eod_liquidation", "Forced end-of-day liquidation", close_offset=timedelta(minutes=-15)
    ),
    JobSpec("daily_report", "Daily trading report", close_offset=timedelta(minutes=15)),
)


@dataclass(frozen=True, slots=True)
class ScheduledRun:
    job: JobSpec
    at: datetime  # tz-aware (ET)


class DailySchedule:
    def __init__(self, calendar: MarketCalendar, jobs: tuple[JobSpec, ...] = DEFAULT_JOBS) -> None:
        self.calendar = calendar
        self.jobs = jobs

    def runs_for(self, day: date) -> list[ScheduledRun]:
        session = self.calendar.session(day)
        if session is None:
            return []
        return sorted((ScheduledRun(j, j.run_at(session)) for j in self.jobs), key=lambda r: r.at)

    def next_run(self, now: datetime, horizon_days: int = 14) -> ScheduledRun | None:
        """The first scheduled run strictly after `now`."""
        now = require_aware(now)
        day = now.astimezone(ET).date()
        for _ in range(horizon_days):
            for run in self.runs_for(day):
                if run.at > now:
                    return run
            day = self.calendar.next_session(day)
        return None
