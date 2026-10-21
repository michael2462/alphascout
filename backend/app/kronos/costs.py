"""Dated sell-side regulatory fees for the kronos-test-v1 trading arm (2024-10 to 2026-04).

Extends the verified `app.shock.costs` schedule forward without touching that module (its hash is
part of the frozen shock-test-v1 record). Added rows, verified 2026-10-21:
- SEC Fee Rate Advisory for FY2025 (sec.gov/rules-regulations/fee-rate-advisories/2025-2) and
  FINRA Information Notice 2025-04-24: $27.80 per million through 2025-05-13, **$0.00** from
  2025-05-14 (the FY2025 appropriation was fully collected).
- SEC Section 31 Transaction Fee Rate Advisory for FY2026 (2026-02-27; fee-rate-advisories/
  2026-2) and FINRA Information Notice 2026-03-17: $0.00 through 2026-04-03, **$20.60** per
  million from 2026-04-04.
- FINRA TAF: $0.000166 per share, $8.30 cap, through 2025-12-31 (Schedule A §1(b), rulebook
  version 2024-01-01..2025-12-31); $0.000195 per share, $9.79 cap, from 2026-01-01 (rulebook
  version 2026-01-01..2026-09-30; the pre-existing rate shown in the SR-FINRA-2026-021 markup;
  broker fee notices). The 2026 TAF row is the only one not read from a FINRA primary text; at
  the notionals of this study its effect is below 0.01 bps per trade.
"""

from datetime import date
from typing import Any, Final

from app.shock.costs import SecRate, TafRate

SCHEDULE_VALID_FROM: Final = date(2024, 5, 22)
SCHEDULE_VALID_UNTIL: Final = date(2026, 4, 30)

SEC_SECTION_31: Final[tuple[SecRate, ...]] = (
    SecRate(date(2024, 5, 22), 27.80, "SEC Order 34-99973"),
    SecRate(date(2025, 5, 14), 0.00, "Fee Rate Advisory FY2025 (2025-2); FINRA IN 2025-04-24"),
    SecRate(date(2026, 4, 4), 20.60, "Fee Rate Advisory FY2026 (2026-2); FINRA IN 2026-03-17"),
)
FINRA_TAF: Final[tuple[TafRate, ...]] = (
    TafRate(date(2024, 1, 1), 0.000166, 8.30, "Schedule A s1(b) version 2024-01-01..2025-12-31"),
    TafRate(date(2026, 1, 1), 0.000195, 9.79, "Schedule A s1(b) version 2026-01-01 (secondary)"),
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
