"""Market-data freshness (spec sections 19, 24).

A bar is observable only after it ends. Freshness is the time since the newest *completed*
bar's end. Stale data must make the risk engine reject new entries (fail closed).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.core.clock import require_aware
from app.domain.market import Bar


class FreshnessState(StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    UNAVAILABLE = "unavailable"  # no observation exists at all


@dataclass(frozen=True, slots=True)
class FreshnessPolicy:
    """Maximum tolerated delay between a bar's end and now. The default allows one full bar
    plus a grace period for provider aggregation and network latency."""

    grace: timedelta = timedelta(seconds=90)

    def max_age(self, timeframe_minutes: int) -> timedelta:
        return timedelta(minutes=timeframe_minutes) + self.grace


@dataclass(frozen=True, slots=True)
class Freshness:
    state: FreshnessState
    age: timedelta | None
    latest_bar_end: datetime | None


def assess_freshness(latest: Bar | None, now: datetime, policy: FreshnessPolicy) -> Freshness:
    if latest is None:
        return assess_bar_end(None, 1, now, policy)
    return assess_bar_end(latest.end, latest.timeframe_minutes, now, policy)


def assess_bar_end(
    latest_end: datetime | None, timeframe_minutes: int, now: datetime, policy: FreshnessPolicy
) -> Freshness:
    """Same rule as `assess_freshness`, from a stored bar-end timestamp (used by the API)."""
    now = require_aware(now)
    if latest_end is None:
        return Freshness(FreshnessState.UNAVAILABLE, None, None)
    age = now - require_aware(latest_end)
    if age < timedelta(0):
        # Bar not finished yet: it is not observable and must not be used (lookahead).
        return Freshness(FreshnessState.STALE, age, latest_end)
    state = (
        FreshnessState.FRESH if age <= policy.max_age(timeframe_minutes) else FreshnessState.STALE
    )
    return Freshness(state, age, latest_end)
