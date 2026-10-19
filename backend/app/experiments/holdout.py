"""The locked final holdout and the development period.

The holdout is reserved for the final integrated evaluation in M8. M3 (and M5) must not read
or evaluate it: every experiment read goes through `backtest.data_access.ResearchDataAccess`,
which refuses any range that reaches the holdout. There is deliberately no override here.
"""

from datetime import date
from typing import Final

DEV_START: Final = date(2024, 10, 16)  # first stored session of m2-dev
DEV_END: Final = date(2026, 4, 15)
HOLDOUT_START: Final = date(2026, 4, 16)
HOLDOUT_END: Final = date(2026, 10, 15)


class HoldoutAccessError(PermissionError):
    """An experiment tried to read data from the locked holdout."""


def assert_after_holdout(day: date, what: str = "read") -> None:
    """Prospective (live shadow) research may only touch sessions after the holdout window, so
    the holdout stays unread by every mode."""
    if day <= HOLDOUT_END:
        raise HoldoutAccessError(
            f"{what} on {day} is not after the locked holdout ({HOLDOUT_START}..{HOLDOUT_END}); "
            "prospective research reads only later sessions"
        )


def assert_development(day: date, what: str = "read") -> None:
    if day >= HOLDOUT_START:
        raise HoldoutAccessError(
            f"{what} on {day} touches the locked holdout ({HOLDOUT_START}..{HOLDOUT_END}), "
            "reserved for the M8 integrated evaluation"
        )
