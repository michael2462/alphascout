"""Date-versioned Anthropic API prices. Each call is priced at the rates in force on its date,
from the `usage` the API reports (output tokens include thinking).

Source: platform.claude.com/docs/en/about-claude/pricing, retrieved 2026-10-17:
  Claude Opus 5.5: input $4/MTok, 5m cache write $5, 1h cache write $8, cache hit $0.20
  (0.05x input), output $20. Batch API: 50% off input and output; multipliers stack with
  prompt caching. `inference_geo: "us"` multiplies every category by 1.1.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

MTOK: Final = Decimal(1_000_000)
BATCH_DISCOUNT: Final = Decimal("0.5")
US_GEO_MULTIPLIER: Final = Decimal("1.1")


class PricingError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class ModelPrice:
    model: str
    effective: date
    input: Decimal  # per MTok
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal
    output: Decimal
    source: str


PRICES: Final[tuple[ModelPrice, ...]] = (
    ModelPrice(
        "claude-opus-5-5",
        date(2026, 10, 17),
        Decimal("4"),
        Decimal("5"),
        Decimal("8"),
        Decimal("0.20"),
        Decimal("20"),
        "platform.claude.com/docs/en/about-claude/pricing (retrieved 2026-10-17)",
    ),
)
PRICE_VERSION: Final = "anthropic-2026-10-17"


def price_for(model: str, day: date) -> ModelPrice:
    rows = sorted((p for p in PRICES if p.model == model), key=lambda p: p.effective)
    if not rows:
        raise PricingError(f"no price for model {model!r}")
    # Prices are only known from their retrieval date on; earlier days use the first known
    # row (this project's calls all happen after retrieval).
    current = rows[0]
    for p in rows:
        if p.effective <= day:
            current = p
    return current


def call_cost(model: str, day: date, usage: dict[str, Any], batch: bool) -> Decimal:
    """USD cost of one call from its `usage` block, rounded to 1e-6."""
    p = price_for(model, day)
    created = usage.get("cache_creation") or {}
    w5 = int(created.get("ephemeral_5m_input_tokens") or 0)
    w1h = int(created.get("ephemeral_1h_input_tokens") or 0)
    if not created:
        w5 = int(usage.get("cache_creation_input_tokens") or 0)
    cost = (
        Decimal(int(usage.get("input_tokens") or 0)) * p.input
        + Decimal(w5) * p.cache_write_5m
        + Decimal(w1h) * p.cache_write_1h
        + Decimal(int(usage.get("cache_read_input_tokens") or 0)) * p.cache_read
        + Decimal(int(usage.get("output_tokens") or 0)) * p.output
    ) / MTOK
    if batch:
        cost *= BATCH_DISCOUNT
    if usage.get("inference_geo") == "us":
        cost *= US_GEO_MULTIPLIER
    return cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def table() -> list[dict[str, Any]]:
    return [
        {
            "model": p.model,
            "effective": p.effective.isoformat(),
            "input": str(p.input),
            "cache_write_5m": str(p.cache_write_5m),
            "cache_write_1h": str(p.cache_write_1h),
            "cache_read": str(p.cache_read),
            "output": str(p.output),
            "source": p.source,
        }
        for p in PRICES
    ]
