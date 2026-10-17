"""Date-versioned US regulatory sell fees (SEC Section 31 and FINRA TAF).

Each sell is charged the rates in force on its trade date, never one current value applied to
the whole dataset. Rates are applied per trade and rounded *up* to the cent (the conservative
reading of broker pass-through rounding). Commission is $0 at Alpaca and is not modelled.

Sources (verified 2026-10-16):
- SEC Order 34-99973 (2024-04-17): $27.80 per $1M effective 2024-05-22.
- SEC Fee Rate Advisory 2025-2: $27.80 through 2025-05-13; $0.00 per $1M from 2025-05-14.
- SEC Fee Rate Advisory 2026-2: $0.00 through 2026-04-03; $20.60 per $1M from 2026-04-04.
- FINRA SR-FINRA-2024-019 fee adjustment schedule (increases effective January 1):
  2024-2025 $0.000166/share, max $8.30 per trade; 2026 $0.000195/share, max $9.79.
- FINRA billing FAQ: all TAF rates temporarily $0.00 for 2026-10-01 .. 2026-12-31.
Dates outside the schedule raise: a fee must never be guessed.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal
from typing import Any, Final

CENT: Final = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class SecRate:
    effective_from: date
    per_million: Decimal
    source: str


@dataclass(frozen=True, slots=True)
class TafRate:
    effective_from: date
    per_share: Decimal
    max_per_trade: Decimal
    source: str


SEC_SECTION_31: Final[tuple[SecRate, ...]] = (
    SecRate(date(2024, 5, 22), Decimal("27.80"), "SEC Order 34-99973"),
    SecRate(date(2025, 5, 14), Decimal("0.00"), "SEC Fee Rate Advisory 2025-2"),
    SecRate(date(2026, 4, 4), Decimal("20.60"), "SEC Fee Rate Advisory 2026-2"),
)
FINRA_TAF: Final[tuple[TafRate, ...]] = (
    TafRate(date(2024, 1, 1), Decimal("0.000166"), Decimal("8.30"), "SR-FINRA-2024-019"),
    TafRate(date(2026, 1, 1), Decimal("0.000195"), Decimal("9.79"), "SR-FINRA-2024-019"),
    TafRate(date(2026, 10, 1), Decimal("0"), Decimal("0"), "FINRA billing FAQ (TAF holiday)"),
)
SCHEDULE_VALID_UNTIL: Final = date(2026, 12, 31)  # FINRA announces 2027 rates later


class FeeScheduleError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SellFees:
    sec: Decimal
    taf: Decimal

    @property
    def total(self) -> Decimal:
        return self.sec + self.taf


def _in_force[T: (SecRate, TafRate)](schedule: tuple[T, ...], day: date) -> T:
    if day > SCHEDULE_VALID_UNTIL:
        raise FeeScheduleError(f"no verified fee schedule after {SCHEDULE_VALID_UNTIL}: {day}")
    current = [r for r in schedule if r.effective_from <= day]
    if not current:
        raise FeeScheduleError(f"no verified fee rate on {day}")
    return current[-1]


def sell_fees(day: date, shares: int, notional: Decimal) -> SellFees:
    """Regulatory fees for one sell of `shares` worth `notional` dollars on `day`."""
    if shares < 0 or notional < 0:
        raise ValueError("shares and notional must be non-negative")
    sec_rate = _in_force(SEC_SECTION_31, day)
    taf_rate = _in_force(FINRA_TAF, day)
    sec = (notional * sec_rate.per_million / Decimal(1_000_000)).quantize(CENT, ROUND_CEILING)
    taf = min(Decimal(shares) * taf_rate.per_share, taf_rate.max_per_trade)
    return SellFees(sec=sec, taf=taf.quantize(CENT, ROUND_CEILING))


def schedule_dict() -> dict[str, Any]:
    """Serialisable schedule, hashed into every cost configuration."""
    return {
        "sec_section_31": [
            {
                "from": r.effective_from.isoformat(),
                "per_million": str(r.per_million),
                "src": r.source,
            }
            for r in SEC_SECTION_31
        ],
        "finra_taf": [
            {
                "from": r.effective_from.isoformat(),
                "per_share": str(r.per_share),
                "max": str(r.max_per_trade),
                "src": r.source,
            }
            for r in FINRA_TAF
        ],
        "valid_until": SCHEDULE_VALID_UNTIL.isoformat(),
        "rounding": "per trade, up to the cent",
    }
