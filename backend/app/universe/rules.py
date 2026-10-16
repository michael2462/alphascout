"""Rules for the M2 Development Universe. Every rule is data so it can be persisted with the
universe and hashed: two universes with different rules can never share a hash."""

import re
from dataclasses import dataclass
from typing import Any, Final

from app.domain.market import Adjustment, Feed

RULES_VERSION: Final = "dev-v2"  # m2-dev was frozen with "m2-dev-v1"

SECURITY_SCOPE: Final = (
    "US-listed liquid equities, ADRs included; ETFs, ETNs, funds, warrants, rights, units, "
    "preferred shares, debt and limited partnerships excluded"
)

# Instruments that the official listing name identifies as outside the equity scope.
# Order matters only for which reason is recorded first. Names with no descriptor at all
# (e.g. "AT&T Inc.", "Visa Inc.") are kept: requiring a positive "Common Stock" match would
# wrongly drop many large operating companies. ETFs are excluded by the listing ETF flag, not
# by name.
NAME_EXCLUSIONS: Final[tuple[tuple[str, str], ...]] = (
    ("warrant", r"\bwarrants?\b"),
    ("right", r"\brights?\b"),
    ("unit", r"\bunits?\b"),
    ("preferred", r"\bpreferred\b|\bpreference\b|\bpfd\b"),
    ("debt", r"\bnotes?\b|\bdebentures?\b|\bbonds?\b"),
    ("etn", r"\betns?\b"),
    ("fund", r"\bfund\b|\bbeneficial interest\b"),
    ("limited_partnership", r"\blimited partner(ship)?\b|\bL\.P\.?(?=\s|$)"),
)
ADR_PATTERN: Final = (
    r"\bad[rs]s?\b|\bamerican deposit[ao]ry\b|\bdeposit[ao]ry shares?\b|\bregistry shares\b"
)

_NAME_RES: Final = tuple((reason, re.compile(p, re.IGNORECASE)) for reason, p in NAME_EXCLUSIONS)
_ADR_RE: Final = re.compile(ADR_PATTERN, re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class UniverseRules:
    max_symbols: int = 200
    min_price: float = 5.0  # inclusive, on the as-of session close
    max_price: float = 100.0  # inclusive
    min_adv_shares: int = 1_000_000  # mean daily volume over the lookback
    lookback_sessions: int = 20  # every one must have a daily bar (fail closed)
    exchanges: tuple[str, ...] = ("AMEX", "ARCA", "BATS", "NASDAQ", "NYSE")  # no OTC
    # ADRs are US-listed equities and are kept by default. m2-dev was built with this True,
    # which filtered only ADRs whose listing name says so (see docs/MARKET_DATA.md).
    exclude_adr: bool = False
    feed: Feed = Feed.SIP
    adjustment: Adjustment = Adjustment.SPLIT

    def __post_init__(self) -> None:
        if not 0 < self.min_price <= self.max_price:
            raise ValueError("price bounds must satisfy 0 < min <= max")
        if self.max_symbols < 1 or self.lookback_sessions < 1 or self.min_adv_shares < 0:
            raise ValueError("invalid universe size, lookback or ADV threshold")

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": RULES_VERSION,
            "security_scope": SECURITY_SCOPE
            if not self.exclude_adr
            else "US-listed liquid equities; ADRs identified by listing name excluded",
            "max_symbols": self.max_symbols,
            "min_price": self.min_price,
            "max_price": self.max_price,
            "min_adv_shares": self.min_adv_shares,
            "lookback_sessions": self.lookback_sessions,
            "exchanges": sorted(self.exchanges),
            "exclude_adr": self.exclude_adr,
            "feed": self.feed.value,
            "adjustment": self.adjustment.value,
            "asset_filters": [
                "status == active",
                "tradable == true",
                "exchange in exchanges",
                "no ptp_* attribute (publicly traded partnership)",
            ],
            "listing_filters": [
                "present in the Nasdaq Trader listing directory",
                "Test Issue == N",
                "ETF == N",
            ],
            "name_exclusions": [{"reason": r, "pattern": p} for r, p in NAME_EXCLUSIONS],
            "adr_pattern": ADR_PATTERN if self.exclude_adr else None,
            "liquidity": {
                "price": "as-of session close (split-adjusted = traded price on that day)",
                "adv_shares": "mean daily volume over the lookback sessions",
                "rank": "mean daily dollar volume (close * volume), descending; ties by symbol",
            },
        }


def name_exclusion(name: str, exclude_adr: bool) -> str | None:
    """Reason this listing name identifies a non-common-stock instrument, else None."""
    for reason, rx in _NAME_RES:
        if rx.search(name):
            return reason
    if exclude_adr and _ADR_RE.search(name):
        return "adr"
    return None
