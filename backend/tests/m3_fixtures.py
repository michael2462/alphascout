"""Deterministic synthetic market data and quote sources for M3 tests.

Each symbol trades a seeded random walk. On "breakout" sessions the 10:00 bar closes 0.4% above
the opening-range high on 4x the usual volume, producing exactly one trigger (after the 20-session
volume warm-up). Quotes are derived from bar closes, so every decision has a deterministic NBBO.
"""

import random
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from app.backtest.data_access import ResearchDataAccess
from app.backtest.quotes import QuoteKey
from app.core.calendar import MarketCalendar
from app.domain.market import Adjustment, Bar, Feed, Provenance, Quote
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.provider import QuoteBatch
from app.market_data.quality import expected_starts
from app.strategies.orb import QuoteView

CAL = MarketCalendar()
RECEIVED = datetime(2026, 10, 16, 22, 0, tzinfo=UTC)
BREAKOUT_BAR = 6  # 10:00 ET bar (index from the 09:30 bar)


def sessions(first: date, last: date) -> list[date]:
    out, d = [], first
    while d <= last:
        if CAL.is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def synth_day(
    sym: str,
    day: date,
    rng: random.Random,
    base: float,
    breakout: bool,
    vol: int = 10_000,
    drift: float = 0.0,
) -> list[Bar]:
    bars: list[Bar] = []
    grid = expected_starts(day, 5, CAL)
    orh = base * 1.01
    c_prev = base
    for i, t in enumerate(grid):
        if i == 0:
            o, h, low, c, v = base, orh, base * 0.995, base * 1.002, vol
        elif breakout and i == BREAKOUT_BAR:
            o = c_prev
            c = orh * 1.004
            h, low, v = c * 1.001, min(o, c) * 0.999, vol * 4
        else:
            o = c_prev
            c = o * (1 + rng.gauss(drift, 0.0015))
            if not breakout or i < BREAKOUT_BAR:
                c = min(c, orh * 0.999)  # no early breakout
            h = max(o, c) * (1 + abs(rng.gauss(0, 0.0005)))
            low = min(o, c) * (1 - abs(rng.gauss(0, 0.0005)))
            v = int(vol * (0.8 + 0.4 * rng.random()))
        bars.append(
            Bar(
                symbol=sym,
                start=t,
                timeframe_minutes=5,
                open=round(o, 4),
                high=round(h, 4),
                low=round(low, 4),
                close=round(c, 4),
                volume=v,
            )
        )
        c_prev = round(c, 4)
    return bars


def synth_market(
    symbols: Sequence[str],
    days: Sequence[date],
    breakout_every: int = 3,
    seed: int = 7,
    base: float = 50.0,
) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {}
    for k, sym in enumerate(symbols):
        rng = random.Random(f"{seed}-{sym}")  # noqa: S311 - deterministic test data
        bars: list[Bar] = []
        for i, d in enumerate(days):
            bars += synth_day(sym, d, rng, base + 5 * k, breakout=(i + k) % breakout_every == 0)
        out[sym] = bars
    return out


def write_store(root: Path, market: dict[str, list[Bar]]) -> ParquetBarStore:
    store = ParquetBarStore(root)
    for sym, bars in market.items():
        store.write(SeriesKey("alpaca", Feed.SIP, 5, Adjustment.SPLIT, sym), bars, RECEIVED)
    return store


def access_for(store: ParquetBarStore) -> ResearchDataAccess:
    return ResearchDataAccess(EligibleBarReader(store), CAL)


class FakeQuotes:
    """QuoteSource built from bar closes: the NBBO at T is centred on the close of the bar that
    ended at T, stamped 0.5 s before T. Records every request."""

    def __init__(
        self,
        market: dict[str, list[Bar]],
        spread_pct: float = 0.0005,
        override: Callable[[QuoteKey], QuoteView | bool | None] | None = None,
    ) -> None:
        self.close_at = {(b.symbol, b.end): b.close for bars in market.values() for b in bars}
        self.spread_pct = spread_pct
        self.override = override
        self.calls: list[list[QuoteKey]] = []

    def get_many(self, keys: Iterable[QuoteKey]) -> dict[QuoteKey, QuoteView | None]:
        ks = list(keys)
        self.calls.append(ks)
        out: dict[QuoteKey, QuoteView | None] = {}
        for k in ks:
            if self.override is not None:
                o = self.override(k)
                if o is not True:  # True = no override
                    out[k] = o if isinstance(o, QuoteView) else None
                    continue
            mid = self.close_at.get((k[0], k[1]))
            if mid is None:
                out[k] = None
                continue
            half = mid * self.spread_pct / 2
            out[k] = QuoteView(k[1] - timedelta(milliseconds=500), mid - half, mid + half)
        return out

    @property
    def keys(self) -> list[QuoteKey]:
        return [k for c in self.calls for k in c]


class FakeQuoteProvider:
    """MarketDataProvider stand-in for QuoteCache tests: quotes every 200 ms, plus per-symbol
    gaps (`silent_last_s`) to exercise the widened window. Counts requests."""

    name = "alpaca"

    def __init__(self, silent_last_s: dict[str, float] | None = None, mid: float = 50.0) -> None:
        self.silent = silent_last_s or {}
        self.mid = mid
        self.requests: list[tuple[tuple[str, ...], datetime, datetime]] = []

    def get_quotes(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        max_records: int = 10_000,
    ) -> QuoteBatch:
        self.requests.append((tuple(symbols), start, end))
        batch = QuoteBatch(
            Provenance(
                provider="alpaca", feed=feed, adjustment=Adjustment.RAW, received_at=RECEIVED
            )
        )
        for s in symbols:
            gap = self.silent.get(s)
            t = start
            while t < end:
                anchor = end - timedelta(microseconds=1)
                if gap is None or (anchor - t).total_seconds() > gap:
                    batch.quotes.setdefault(s, []).append(
                        Quote(
                            symbol=s,
                            ts=t,
                            bid=self.mid - 0.01,
                            ask=self.mid + 0.01,
                            bid_size=1,
                            ask_size=1,
                        )
                    )
                t += timedelta(milliseconds=200)
            # A quote *after* T must never be used even if a provider returned one.
            batch.quotes.setdefault(s, []).append(
                Quote(
                    symbol=s,
                    ts=end + timedelta(seconds=1),
                    bid=1.0,
                    ask=999.0,
                    bid_size=1,
                    ask_size=1,
                )
            )
        return batch

    def get_bars(self, *a: object, **k: object) -> object:  # pragma: no cover
        raise NotImplementedError

    def get_daily_bars(self, *a: object, **k: object) -> object:  # pragma: no cover
        raise NotImplementedError

    def get_latest_bars(self, *a: object, **k: object) -> object:  # pragma: no cover
        raise NotImplementedError


class MarketQuoteProvider(FakeQuoteProvider):
    """Quotes centred on the close of the bar ending at the window end (the decision time)."""

    def __init__(self, market: dict[str, list[Bar]], spread_pct: float = 0.0005) -> None:
        super().__init__()
        self.close_at = {(b.symbol, b.end): b.close for bars in market.values() for b in bars}
        self.spread_pct = spread_pct

    def get_quotes(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        max_records: int = 10_000,
    ) -> QuoteBatch:
        self.requests.append((tuple(symbols), start, end))
        batch = QuoteBatch(
            Provenance(
                provider="alpaca", feed=feed, adjustment=Adjustment.RAW, received_at=RECEIVED
            )
        )
        at = end - timedelta(microseconds=1)
        for s in symbols:
            mid = self.close_at.get((s, at))
            if mid is None:
                continue
            half = mid * self.spread_pct / 2
            batch.quotes[s] = [
                Quote(
                    symbol=s,
                    ts=at - timedelta(milliseconds=500),
                    bid=mid - half,
                    ask=mid + half,
                    bid_size=1,
                    ask_size=1,
                )
            ]
        return batch
