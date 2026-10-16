"""Series integrity boundaries: identity starts, discontinuities, warm-up, no imputation."""

import dataclasses
import hashlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from app.core.calendar import MarketCalendar
from app.domain.market import Adjustment, Bar, Feed
from app.market_data.integrity import (
    BOUNDARIES,
    BoundaryKind,
    BoundaryViolation,
    EligibleBarReader,
    check_window,
    eligible_from,
    lookback_window,
    registry_hash,
    segments,
)
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.quality import expected_starts

CAL = MarketCalendar()
NOW = datetime(2026, 10, 16, 18, 0, tzinfo=UTC)


def day_bars(sym: str, day: date, price: float = 10.0, skip: int = 0) -> list[Bar]:
    """All regular-session 5-minute bars of `day`, minus the first `skip`."""
    return [
        Bar(
            symbol=sym,
            start=t,
            timeframe_minutes=5,
            open=price,
            high=price,
            low=price,
            close=price,
            volume=100,
        )
        for t in expected_starts(day, 5, CAL)[skip:]
    ]


def test_registry_pins_the_reviewed_boundaries() -> None:
    assert [(b.symbol, b.kind, b.effective_session) for b in BOUNDARIES] == [
        ("FIG", BoundaryKind.IDENTITY_START, date(2025, 7, 31)),
        ("GRML", BoundaryKind.IDENTITY_START, date(2025, 6, 9)),
        ("CTVA", BoundaryKind.DISCONTINUITY, date(2026, 10, 1)),
    ]
    for b in BOUNDARIES:
        assert b.reason and b.evidence
        assert b.source.startswith("M2 Alpaca validation 2026-10-16")
        assert CAL.is_trading_day(b.effective_session)


def test_registry_hash_tracks_every_field() -> None:
    h = registry_hash()
    assert h == registry_hash() and len(h) == 64
    changed = (dataclasses.replace(BOUNDARIES[0], source="other"), *BOUNDARIES[1:])
    assert registry_hash(changed) != h


@pytest.mark.parametrize(
    "sym, before, first",
    [("FIG", date(2025, 7, 30), date(2025, 7, 31)), ("GRML", date(2025, 6, 6), date(2025, 6, 9))],
)
def test_identity_start_excludes_earlier_bars(sym: str, before: date, first: date) -> None:
    assert eligible_from(sym) == first
    old, new = day_bars(sym, before, 20.0), day_bars(sym, first, 85.0)
    (seg,) = segments(sym, old + new)
    assert seg == new  # every bar of the boundary session is eligible, nothing earlier

    with pytest.raises(BoundaryViolation, match="before eligible history"):
        check_window(sym, old[-1].start, new[0].start)
    assert lookback_window(sym, old + new, old[-1].start, 1) is None


def test_fig_ipo_bar_mid_session_is_eligible() -> None:
    ipo = day_bars("FIG", date(2025, 7, 31), 85.0, skip=53)  # first bar 13:55 ET
    assert ipo[0].start == datetime(2025, 7, 31, 17, 55, tzinfo=UTC)
    assert segments("FIG", ipo) == [ipo]


def test_ctva_discontinuity_splits_history_and_forces_fresh_warmup() -> None:
    sep29, sep30 = (
        day_bars("CTVA", date(2026, 9, 29), 78.0),
        day_bars("CTVA", date(2026, 9, 30), 77.7),
    )
    oct1, oct2 = (
        day_bars("CTVA", date(2026, 10, 1), 14.0),
        day_bars("CTVA", date(2026, 10, 2), 12.5),
    )
    bars = sep29 + sep30 + oct1 + oct2

    before, after = segments("CTVA", bars)
    assert before == sep29 + sep30 and after == oct1 + oct2
    assert after[0].start == datetime(2026, 10, 1, 13, 30, tzinfo=UTC)  # first regular bar

    # No window may hold bars from both 2026-09-30 and 2026-10-01.
    with pytest.raises(BoundaryViolation, match="discontinuity"):
        check_window("CTVA", sep30[-1].start, oct1[0].start)
    check_window("CTVA", sep29[0].start, sep30[-1].start)
    check_window("CTVA", oct1[0].start, oct2[-1].start)

    # Warm-up restarts at the first bar of 2026-10-01: a 20-bar lookback is unavailable until
    # 20 bars exist on the new side, even though 156 earlier bars are stored.
    assert lookback_window("CTVA", bars, oct1[18].start, 20) is None
    w = lookback_window("CTVA", bars, oct1[19].start, 20)
    assert w == oct1[:20]
    w2 = lookback_window("CTVA", bars, oct2[5].start, 80)  # 84 bars exist on the new side
    assert w2 == oct1[4:] + oct2[:6]
    assert lookback_window("CTVA", bars, oct2[5].start, 85) is None  # never reaches back
    # Before the boundary the old segment still works normally.
    assert lookback_window("CTVA", bars, sep30[-1].start, 156) == sep29 + sep30


def test_missing_bars_stay_missing() -> None:
    oct1 = day_bars("CTVA", date(2026, 10, 1))
    gappy = oct1[:10] + oct1[15:]  # five bars missing
    (seg,) = segments("CTVA", gappy)
    assert seg == gappy and len(seg) == 73  # nothing synthesized
    w = lookback_window("CTVA", gappy, oct1[16].start, 12)
    assert w == oct1[:10] + oct1[15:17]  # the gap is skipped over, not filled


def test_symbols_without_boundaries_pass_through() -> None:
    bars = day_bars("AAPL", date(2025, 7, 30)) + day_bars("AAPL", date(2025, 7, 31))
    assert segments("AAPL", bars) == [bars]
    assert eligible_from("AAPL") is None
    check_window("AAPL", bars[0].start, bars[-1].start)


def test_eligible_reader_never_touches_raw_parquet(tmp_path: Path) -> None:
    store = ParquetBarStore(tmp_path)
    key = SeriesKey("alpaca", Feed.SIP, 5, Adjustment.SPLIT, "FIG")
    raw = day_bars("FIG", date(2025, 7, 30), 23.0) + day_bars("FIG", date(2025, 7, 31), 85.0)
    store.write(key, raw, NOW)
    files = sorted(key.directory(tmp_path).glob("*.parquet"))
    digest = {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}

    lo, hi = datetime(2025, 7, 1, tzinfo=UTC), datetime(2025, 8, 1, tzinfo=UTC)
    (seg,) = EligibleBarReader(store).read_segments("FIG", lo, hi)
    assert [b.start.date() for b in seg] == [date(2025, 7, 31)] * 78

    assert store.read(key, lo, hi) == raw  # raw history is still all there, for audit
    assert {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in files} == digest

    with pytest.raises(ValueError):
        lookback_window("FIG", raw, raw[-1].start + timedelta(minutes=5), 0)
