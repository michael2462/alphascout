"""Point-in-time market context from completed sessions only: daily summaries built from
eligible 5-minute bars (integrity segments respected, gaps never filled) and the derived
metrics shown in bundle items D1, P1 and X1.

Two read paths, both of which refuse the holdout:
- historical: `ResearchDataAccess` (sessions before 2026-04-16);
- prospective: `ProspectiveDataAccess` (sessions after 2026-10-15 only).
"""

import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from app.core.calendar import ET, MarketCalendar
from app.domain.market import Bar
from app.experiments.holdout import assert_after_holdout
from app.market_data.integrity import EligibleBarReader


class BarAccess(Protocol):
    def read_segments(self, symbol: str, first_day: date, last_day: date) -> list[list[Bar]]: ...


class ProspectiveDataAccess:
    """Like `ResearchDataAccess`, but only for sessions after the holdout window."""

    def __init__(self, reader: EligibleBarReader, calendar: MarketCalendar) -> None:
        self.reader, self.calendar = reader, calendar

    def read_segments(self, symbol: str, first_day: date, last_day: date) -> list[list[Bar]]:
        assert_after_holdout(first_day, f"prospective bar read for {symbol}")
        cal = self.calendar
        first = first_day if cal.is_trading_day(first_day) else cal.next_session(first_day)
        last = last_day if cal.is_trading_day(last_day) else cal.previous_session(last_day)
        if first > last:
            return []
        start, end = cal.session(first), cal.session(last)
        assert start is not None and end is not None
        return self.reader.read_segments(symbol, start.open_utc, end.close_utc)


@dataclass(frozen=True, slots=True)
class Daily:
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    segment: int  # integrity segment index; returns never cross segments


class DailyPanel:
    """Daily summaries per symbol over a session range (regular-session bars only)."""

    def __init__(self, calendar: MarketCalendar) -> None:
        self.calendar = calendar
        self.rows: dict[str, dict[date, Daily]] = {}

    def load(self, access: BarAccess, symbols: Iterable[str], first: date, last: date) -> None:
        for sym in symbols:
            days: dict[date, Daily] = {}
            for seg_no, segment in enumerate(access.read_segments(sym, first, last)):
                by_day: dict[date, list[Bar]] = {}
                for b in segment:  # regular-session bars: the ET date is the session
                    by_day.setdefault(b.start.astimezone(ET).date(), []).append(b)
                for d, bars in by_day.items():
                    bars.sort(key=lambda x: x.start)
                    days[d] = Daily(
                        d,
                        bars[0].open,
                        max(x.high for x in bars),
                        min(x.low for x in bars),
                        bars[-1].close,
                        float(sum(x.volume for x in bars)),
                        seg_no,
                    )
            self.rows[sym] = days

    def window(self, symbol: str, session: date, n: int) -> list[Daily | None]:
        """The n sessions before `session` (oldest first); None where the symbol has no bars."""
        prior = self.calendar.sessions_ending(self.calendar.previous_session(session), n)
        rows = self.rows.get(symbol, {})
        return [rows.get(d) for d in prior]


def _r(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(x, nd)


def _ret(a: Daily | None, b: Daily | None) -> float | None:
    """Percent change from close a to close b (same integrity segment only)."""
    if a is None or b is None or a.segment != b.segment or a.close <= 0:
        return None
    return 100.0 * (b.close / a.close - 1.0)


def symbol_metrics(w: Sequence[Daily | None]) -> dict[str, Any]:
    """D1 fields from a window of 21 prior sessions (w[-1] is D-1). Only sessions in the same
    integrity segment as D-1 count; anything unavailable is None (never imputed)."""
    last = w[-1]
    seg = last.segment if last else None
    same = [d if (d is not None and d.segment == seg) else None for d in w]
    rets = [_ret(same[i - 1], same[i]) for i in range(1, len(same))]  # rets[-1] is D-1
    prev = same[-2]
    vols = [d.volume for d in same[:-1] if d is not None]
    hist20 = [d for d in same[-20:] if d is not None]
    out: dict[str, Any] = {
        "sessions_available": sum(d is not None for d in same),
        "ret_d1_pct": _r(rets[-1]),
        "gap_d1_pct": _r(
            100.0 * (last.open / prev.close - 1.0) if last and prev and prev.close > 0 else None
        ),
        "range_d1_pct": _r(100.0 * (last.high - last.low) / last.close if last else None),
        "close_location_d1": _r(
            (last.close - last.low) / (last.high - last.low)
            if last and last.high > last.low
            else None
        ),
        "volume_ratio_d1": _r(
            last.volume / statistics.fmean(vols[-20:])
            if last and len(vols[-20:]) >= 15 and statistics.fmean(vols[-20:]) > 0
            else None
        ),
    }
    for k in range(2, 6):
        out[f"ret_d{k}_pct"] = _r(rets[-k])
    out["ret_5d_pct"] = _r(_ret(same[-6], last))
    out["ret_20d_pct"] = _r(_ret(same[0], last) if len(same) >= 21 else None)
    valid = [r for r in rets[-20:] if r is not None]
    out["volatility_20d_pct"] = _r(statistics.stdev(valid) if len(valid) >= 15 else None)
    if last and len(hist20) >= 15:
        hi, lo = max(d.high for d in hist20), min(d.low for d in hist20)
        out["dist_20d_high_pct"] = _r(100.0 * (last.close / hi - 1.0))
        out["dist_20d_low_pct"] = _r(100.0 * (last.close / lo - 1.0))
    else:
        out["dist_20d_high_pct"] = out["dist_20d_low_pct"] = None
    return out


PRICE_BUCKETS = (
    (10, "under_10"),
    (25, "10_to_25"),
    (50, "25_to_50"),
    (100, "50_to_100"),
    (250, "100_to_250"),
)
DOLLAR_VOLUME_BUCKETS = (
    (20e6, "under_20m"),
    (50e6, "20m_to_50m"),
    (200e6, "50m_to_200m"),
    (1e9, "200m_to_1b"),
)


def _bucket(x: float | None, edges: tuple[tuple[float, str], ...], top: str) -> str | None:
    if x is None:
        return None
    for edge, name in edges:
        if x < edge:
            return name
    return top


def profile(exchange: str, w: Sequence[Daily | None]) -> dict[str, Any]:
    """P1: buckets only (exact levels would help identify the company)."""
    last = w[-1]
    dv = [d.close * d.volume for d in w[-20:] if d is not None]
    return {
        "exchange": exchange,
        "price_bucket_d1": _bucket(last.close if last else None, PRICE_BUCKETS, "over_250"),
        "dollar_volume_bucket_20d": _bucket(
            statistics.fmean(dv) if len(dv) >= 15 else None, DOLLAR_VOLUME_BUCKETS, "over_1b"
        ),
    }


def market_context(
    panel: DailyPanel, members: Sequence[str], context: Sequence[str], session: date, n: int
) -> dict[str, Any]:
    """X1: universe breadth for D-1 and benchmark returns (SPY, QQQ)."""
    d1 = []
    for sym in members:
        w = panel.window(sym, session, 2)
        r = _ret(w[0], w[1])
        if r is not None:
            d1.append(r)
    out: dict[str, Any] = {
        "universe_members_with_d1": len(d1),
        "universe_share_up_d1": _r(sum(r > 0 for r in d1) / len(d1) if d1 else None),
        "universe_median_ret_d1_pct": _r(statistics.median(d1) if d1 else None),
    }
    for sym in context:
        m = symbol_metrics(panel.window(sym, session, n + 1))
        key = sym.lower()
        out[f"{key}_ret_d1_pct"] = m["ret_d1_pct"]
        out[f"{key}_ret_5d_pct"] = m["ret_5d_pct"]
        out[f"{key}_ret_20d_pct"] = m["ret_20d_pct"]
    return out
