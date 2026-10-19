"""Dated sell-side regulatory fees for 2016-2024 (mim-test-v1).

Extends the verified `app.shock.costs` schedule back to 2016 without touching that module (its
hash is part of the frozen shock-test-v1 record). Added rows, verified 2026-10-19:
- SEC press release 2016-2 (2016-01-07): $18.40 per million through 2016-02-15, $21.80 from
  2016-02-16; Fee Rate Advisory #2 FY2017: $21.80 carried into FY2017.
- SEC press release 2017-111 (2017-05-31): $23.10 per million from 2017-07-04.
FINRA TAF: $0.000119 per share, $5.95 cap, since 2012-07-01 (Regulatory Notice 12-31), as in
the shock schedule.
"""

from datetime import date
from typing import Any, Final

from app.shock.costs import FINRA_TAF, SecRate, TafRate

SCHEDULE_VALID_FROM: Final = date(2016, 1, 1)
SCHEDULE_VALID_UNTIL: Final = date(2025, 5, 13)

SEC_SECTION_31: Final[tuple[SecRate, ...]] = (
    SecRate(date(2015, 2, 14), 18.40, "press release 2016-2 (in force through 2016-02-15)"),
    SecRate(date(2016, 2, 16), 21.80, "press release 2016-2"),
    SecRate(date(2017, 7, 4), 23.10, "press release 2017-111"),
    SecRate(date(2018, 5, 22), 13.00, "Release 34-83057"),
    SecRate(date(2019, 4, 16), 20.70, "Release 34-85287; press release 2019-30"),
    SecRate(date(2020, 2, 18), 22.10, "press release 2020-7"),
    SecRate(date(2021, 2, 25), 5.10, "Release 34-90932; press release 2021-8"),
    SecRate(date(2022, 5, 14), 22.90, "press release 2022-60"),
    SecRate(date(2023, 2, 27), 8.00, "Release 34-96724; press release 2023-15"),
    SecRate(date(2024, 5, 22), 27.80, "SEC Order 34-99973"),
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
    fraction of the notional (fractional shares; the TAF cap applies per trade)."""
    if price <= 0 or notional <= 0:
        raise ValueError("price and notional must be positive")
    sec = _in_force(SEC_SECTION_31, day).per_million / 1_000_000.0
    taf = _in_force(FINRA_TAF, day)
    return sec + min(notional / price * taf.per_share, taf.max_per_trade) / notional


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
        "applied": "on the sell leg, as a fraction of notional, fractional shares",
    }
