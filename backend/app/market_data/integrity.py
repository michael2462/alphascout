"""Series integrity boundaries: which stored bars may be used, and which windows may not span.

Raw provider history is immutable: nothing here deletes, rewrites, adjusts or fills a bar. The
registry records reviewed facts about a symbol's history, and every consumer that computes on
bars (backtests, experiments, indicators, strategy lookbacks, Kronos windows) reads through
`EligibleBarReader` / `segments` / `lookback_window`:

- `identity_start`: the symbol's bars before this session belong to a different security (ticker
  reuse) or a pre-merger shell. They are excluded.
- `corporate_action_discontinuity`: prices before and after this session are not comparable (e.g.
  an unadjusted spin-off). History is split into separate segments; no window may contain bars
  from both sides, and warm-up restarts from the first bar of the new segment.

Boundaries are session-level (ET date of the bar start). The registry is append-only and
reviewed in git; `registry_hash()` identifies the exact set a run used.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Final

from app.core.calendar import ET
from app.core.clock import require_aware
from app.db.repositories import canonical_hash
from app.domain.market import Adjustment, Bar, Feed
from app.market_data.parquet_store import ParquetBarStore, SeriesKey


class BoundaryKind(StrEnum):
    IDENTITY_START = "identity_start"
    DISCONTINUITY = "corporate_action_discontinuity"


@dataclass(frozen=True, slots=True)
class SeriesBoundary:
    symbol: str
    kind: BoundaryKind
    effective_session: date  # first ET session on the new side of the boundary
    reason: str
    evidence: str
    source: str  # where the fact was established
    recorded_on: date

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        d["effective_session"] = self.effective_session.isoformat()
        d["recorded_on"] = self.recorded_on.isoformat()
        return d


M2_VALIDATION: Final = "M2 Alpaca validation 2026-10-16 (SIP 5-minute bars, split-adjusted)"

# Append-only. Correct a wrong entry by adding a new, documented one; never edit history.
BOUNDARIES: Final[tuple[SeriesBoundary, ...]] = (
    SeriesBoundary(
        symbol="FIG",
        kind=BoundaryKind.IDENTITY_START,
        effective_session=date(2025, 7, 31),
        reason="Ticker reuse: Figma, Inc. IPO on 2025-07-31; earlier FIG bars are a different "
        "security.",
        evidence="Through 2025-05-23: ~$21-23, 4-8 bars and a few thousand shares per day. "
        "2025-07-31: first bar 13:55 ET at $85.00 (prior close $23.745), 52.5M shares.",
        source=M2_VALIDATION,
        recorded_on=date(2026, 10, 16),
    ),
    SeriesBoundary(
        symbol="GRML",
        kind=BoundaryKind.IDENTITY_START,
        effective_session=date(2025, 6, 9),
        reason="Pre-merger shell before 2025-06-09; current company history starts that day.",
        evidence="2025-06-02..06: ~$8-9, 57-64 bars and 12-19k shares per day. 2025-06-09 "
        "opens at $35.92 (prior close $10.30); 2025-06-10 trades $86-195 on 5.2M shares.",
        source=M2_VALIDATION,
        recorded_on=date(2026, 10, 16),
    ),
    SeriesBoundary(
        symbol="CTVA",
        kind=BoundaryKind.DISCONTINUITY,
        effective_session=date(2026, 10, 1),
        reason="Corporate action (separation/spin-off) not covered by split adjustment; prices "
        "before and after are not comparable.",
        evidence="2026-09-30: $77.28-78.80 on 2.8M shares. 2026-10-01: $11.84-14.44 on 80.4M "
        "shares (first bar opens $14.44 after a $77.68 close).",
        source=M2_VALIDATION,
        recorded_on=date(2026, 10, 16),
    ),
)


class BoundaryViolation(ValueError):
    """A window would use ineligible bars or span a discontinuity."""


def registry_hash(boundaries: Sequence[SeriesBoundary] = BOUNDARIES) -> str:
    return canonical_hash({"boundaries": [b.as_dict() for b in boundaries]})


def _for(symbol: str, boundaries: Sequence[SeriesBoundary]) -> list[SeriesBoundary]:
    return [b for b in boundaries if b.symbol == symbol]


def _session(ts: datetime) -> date:
    return require_aware(ts).astimezone(ET).date()


def eligible_from(symbol: str, boundaries: Sequence[SeriesBoundary] = BOUNDARIES) -> date | None:
    starts = [
        b.effective_session
        for b in _for(symbol, boundaries)
        if b.kind is BoundaryKind.IDENTITY_START
    ]
    return max(starts) if starts else None


def discontinuities(symbol: str, boundaries: Sequence[SeriesBoundary] = BOUNDARIES) -> list[date]:
    return sorted(
        b.effective_session
        for b in _for(symbol, boundaries)
        if b.kind is BoundaryKind.DISCONTINUITY
    )


def segment_start(
    symbol: str, session: date, boundaries: Sequence[SeriesBoundary] = BOUNDARIES
) -> date | None:
    """First session of the segment containing `session`, or None if before eligibility."""
    first = eligible_from(symbol, boundaries)
    if first is not None and session < first:
        return None
    starts = [d for d in discontinuities(symbol, boundaries) if d <= session]
    candidates = [d for d in (first, *starts) if d is not None]
    return max(candidates) if candidates else date.min


def segments(
    symbol: str, bars: Sequence[Bar], boundaries: Sequence[SeriesBoundary] = BOUNDARIES
) -> list[list[Bar]]:
    """Eligible bars split at discontinuities. Bars are returned untouched; gaps stay gaps."""
    out: dict[date, list[Bar]] = {}
    for b in sorted(bars, key=lambda x: x.start):
        if b.symbol != symbol:
            raise ValueError(f"bar for {b.symbol} passed as {symbol}")
        seg = segment_start(symbol, _session(b.start), boundaries)
        if seg is not None:
            out.setdefault(seg, []).append(b)
    return [out[k] for k in sorted(out)]


def check_window(
    symbol: str,
    first_start: datetime,
    last_start: datetime,
    boundaries: Sequence[SeriesBoundary] = BOUNDARIES,
) -> None:
    """Raise unless every bar in [first_start, last_start] is eligible and in one segment."""
    a = segment_start(symbol, _session(first_start), boundaries)
    b = segment_start(symbol, _session(last_start), boundaries)
    if a is None:
        raise BoundaryViolation(
            f"{symbol}: window starts {first_start.isoformat()}, before eligible history "
            f"({eligible_from(symbol, boundaries)})"
        )
    if a != b:
        raise BoundaryViolation(
            f"{symbol}: window {first_start.isoformat()}..{last_start.isoformat()} crosses a "
            f"corporate-action discontinuity (segment starts {a} vs {b})"
        )


def lookback_window(
    symbol: str,
    bars: Sequence[Bar],
    end: datetime,
    n: int,
    boundaries: Sequence[SeriesBoundary] = BOUNDARIES,
) -> list[Bar] | None:
    """The last `n` eligible bars starting at or before `end`, all in `end`'s segment.

    Returns None when fewer than `n` such bars exist: after an identity start or a
    discontinuity the consumer must warm up afresh rather than reach across the boundary.
    """
    if n < 1:
        raise ValueError("n must be >= 1")
    seg = segment_start(symbol, _session(end), boundaries)
    if seg is None:
        return None
    window = [
        b
        for b in sorted(bars, key=lambda x: x.start)
        if b.start <= end and segment_start(symbol, _session(b.start), boundaries) == seg
    ]
    if len(window) < n:
        return None
    result = window[-n:]
    check_window(symbol, result[0].start, result[-1].start, boundaries)
    return result


class EligibleBarReader:
    """The read path for backtests and experiments: raw store reads, then boundary rules.
    The raw store itself is never modified."""

    def __init__(
        self,
        store: ParquetBarStore,
        provider: str = "alpaca",
        feed: Feed = Feed.SIP,
        timeframe_minutes: int = 5,
        adjustment: Adjustment = Adjustment.SPLIT,
        boundaries: Sequence[SeriesBoundary] = BOUNDARIES,
    ) -> None:
        self.store = store
        self.provider, self.feed = provider, feed
        self.timeframe_minutes, self.adjustment = timeframe_minutes, adjustment
        self.boundaries = tuple(boundaries)

    def read_segments(self, symbol: str, start: datetime, end: datetime) -> list[list[Bar]]:
        key = SeriesKey(self.provider, self.feed, self.timeframe_minutes, self.adjustment, symbol)
        return segments(symbol, self.store.read(key, start, end), self.boundaries)
