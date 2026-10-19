"""Date-versioned sell-side regulatory fees for the 2017-2024 study window (phase 1b).

The production schedule in `app.backtest.fees` starts in 2024 and raises for earlier dates; it
is left untouched. This module carries the historical rates the study needs, each with its
source, and `schedule_dict()` is hashed into the frozen 1b protocol. Fees are charged on the
exit (sell) date at the rates in force on that date, never one current value for the whole
sample.

Sources (verified 2026-10-19 against the SEC and FINRA documents named in each row):
- SEC Fee Rate Advisory #2 FY2018 (2017-09-29): rate unchanged at $23.10 per million under
  the continuing resolution; Release 34-83057 (2018-04-17): $23.10 through 2018-05-21, $13.00
  from 2018-05-22.
- Release 34-85287 / press release 2019-30: $20.70 from 2019-04-16.
- Press release 2020-7: $22.10 from 2020-02-18 (Advisory #3 FY2020: no mid-year change).
- Release 34-90932 / press release 2021-8: $5.10 from 2021-02-25.
- Press release 2022-60: $22.90 from 2022-05-14.
- Release 34-96724 / press release 2023-15: $8.00 from 2023-02-27.
- SEC Order 34-99973: $27.80 from 2024-05-22 (same row as the production schedule).
- FINRA SR-FINRA-2012-023 / Regulatory Notice 12-31: TAF $0.000119 per share, $5.95 cap, from
  2012-07-01; SR-FINRA-2020-032 (Federal Register 2020-10-20): no change in 2021, $0.000130 /
  $6.49 from 2022-01-01, $0.000145 / $7.27 from 2023-01-01, $0.000166 / $8.30 from 2024-01-01.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any, Final


@dataclass(frozen=True, slots=True)
class SecRate:
    effective_from: date
    per_million: float
    source: str


@dataclass(frozen=True, slots=True)
class TafRate:
    effective_from: date
    per_share: float
    max_per_trade: float
    source: str


SCHEDULE_VALID_FROM: Final = date(2017, 10, 1)
SCHEDULE_VALID_UNTIL: Final = date(2025, 5, 13)

SEC_SECTION_31: Final[tuple[SecRate, ...]] = (
    SecRate(date(2017, 10, 1), 23.10, "Fee Rate Advisory #2 FY2018; Release 34-83057"),
    SecRate(date(2018, 5, 22), 13.00, "Release 34-83057"),
    SecRate(date(2019, 4, 16), 20.70, "Release 34-85287; press release 2019-30"),
    SecRate(date(2020, 2, 18), 22.10, "press release 2020-7"),
    SecRate(date(2021, 2, 25), 5.10, "Release 34-90932; press release 2021-8"),
    SecRate(date(2022, 5, 14), 22.90, "press release 2022-60"),
    SecRate(date(2023, 2, 27), 8.00, "Release 34-96724; press release 2023-15"),
    SecRate(date(2024, 5, 22), 27.80, "SEC Order 34-99973"),
)
FINRA_TAF: Final[tuple[TafRate, ...]] = (
    TafRate(date(2012, 7, 1), 0.000119, 5.95, "SR-FINRA-2012-023; Regulatory Notice 12-31"),
    TafRate(date(2022, 1, 1), 0.000130, 6.49, "SR-FINRA-2020-032"),
    TafRate(date(2023, 1, 1), 0.000145, 7.27, "SR-FINRA-2020-032"),
    TafRate(date(2024, 1, 1), 0.000166, 8.30, "SR-FINRA-2020-032; SR-FINRA-2024-019"),
)


class FeeScheduleError(ValueError):
    pass


def _in_force[T: (SecRate, TafRate)](schedule: tuple[T, ...], day: date) -> T:
    if day < SCHEDULE_VALID_FROM or day > SCHEDULE_VALID_UNTIL:
        raise FeeScheduleError(f"no verified fee schedule for {day}")
    current = [r for r in schedule if r.effective_from <= day]
    if not current:
        raise FeeScheduleError(f"no verified fee rate on {day}")
    return current[-1]


def sell_fee_fraction(day: date, price: float, notional: float) -> float:
    """SEC Section 31 plus FINRA TAF for selling `notional` dollars at `price` on `day`, as a
    fraction of the notional. Shares are `notional / price` (fractional, which puts the TAF on
    the conservative side for prices above the whole-share rounding)."""
    if price <= 0 or notional <= 0:
        raise ValueError("price and notional must be positive")
    sec = _in_force(SEC_SECTION_31, day).per_million / 1_000_000.0
    taf = _in_force(FINRA_TAF, day)
    taf_dollars = min(notional / price * taf.per_share, taf.max_per_trade)
    return sec + taf_dollars / notional


def schedule_dict() -> dict[str, Any]:
    return {
        "sec_section_31": [
            {"from": r.effective_from.isoformat(), "per_million": r.per_million, "src": r.source}
            for r in SEC_SECTION_31
        ],
        "finra_taf": [
            {
                "from": r.effective_from.isoformat(),
                "per_share": r.per_share,
                "max": r.max_per_trade,
                "src": r.source,
            }
            for r in FINRA_TAF
        ],
        "valid_from": SCHEDULE_VALID_FROM.isoformat(),
        "valid_until": SCHEDULE_VALID_UNTIL.isoformat(),
        "applied": "on the exit date, as a fraction of notional, fractional shares",
    }
