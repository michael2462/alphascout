"""Historical quotes fetched only around the timestamps a backtest actually needs.

For each (symbol, decision/exit time T, max age) the cache stores one snapshot: the last valid
two-sided SIP quote with T - max_age <= ts <= T, or the explicit fact that none exists. The raw
quote stream is never stored (M2 decision 4). Snapshots are insert-only, so a rerun reads the
same quotes and makes no provider requests. Requests sharing a timestamp are batched into one
multi-symbol call, first over [T - 1 s, T] and then, for symbols still unresolved, over the
full allowed window.
"""

import time
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.calendar import ET
from app.core.clock import Clock, SystemClock, require_aware
from app.db.models import QuoteSnapshot
from app.domain.market import Feed, Quote
from app.experiments.holdout import assert_development
from app.market_data.provider import MarketDataError, MarketDataProvider
from app.obs.logging import get_logger
from app.strategies.orb import QuoteView

QuoteKey = tuple[str, datetime, int]  # symbol, T (UTC), max age in seconds
FIRST_PASS = timedelta(seconds=1)
EPS = timedelta(microseconds=1)  # the provider's end is exclusive; T itself must be included
MAX_RECORDS = 5_000_000

log = get_logger("backtest.quotes")


class QuoteCacheMiss(LookupError):
    """Offline run asked for a quote that is not cached."""


class QuoteSource(Protocol):
    def get_many(self, keys: Iterable[QuoteKey]) -> dict[QuoteKey, QuoteView | None]: ...


def last_valid(quotes: Iterable[Quote], at: datetime, max_age_s: int) -> QuoteView | None:
    """Last two-sided quote with at - max_age <= ts <= at (never after `at`)."""
    lo = at - timedelta(seconds=max_age_s)
    best: Quote | None = None
    for q in quotes:
        if lo <= q.ts <= at and q.is_two_sided and (best is None or q.ts >= best.ts):
            best = q
    return QuoteView(best.ts.astimezone(UTC), best.bid, best.ask) if best else None


class QuoteCache:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: MarketDataProvider | None,
        feed: Feed = Feed.SIP,
        clock: Clock | None = None,
    ) -> None:
        self.sessions, self.provider, self.feed = sessions, provider, feed
        self.clock = clock or SystemClock()
        self.provider_name = provider.name if provider else "alpaca"
        self.requests = 0  # provider calls made by this instance
        self.hits = 0  # snapshots served from the cache
        self.fetched = 0  # snapshots fetched from the provider (then cached)
        self.fetched_none = 0  # of which: no valid quote in the window
        self.fetch_seconds = 0.0  # wall time spent in provider calls

    def get_many(self, keys: Iterable[QuoteKey]) -> dict[QuoteKey, QuoteView | None]:
        wanted = {(s, require_aware(t).astimezone(UTC), m) for s, t, m in keys}
        for _, t, _ in wanted:
            assert_development(t.astimezone(ET).date(), "quote read")
        found = self._load(wanted)
        self.hits += len(found)
        missing = wanted - found.keys()
        if missing:
            if self.provider is None:
                raise QuoteCacheMiss(f"{len(missing)} quote snapshots not cached (offline run)")
            found.update(self._fetch(missing))
        return found

    # -- storage -----------------------------------------------------------------------------

    def _load(self, keys: set[QuoteKey]) -> dict[QuoteKey, QuoteView | None]:
        groups: dict[tuple[datetime, int], list[str]] = defaultdict(list)
        for s, t, m in keys:
            groups[(t, m)].append(s)
        out: dict[QuoteKey, QuoteView | None] = {}
        with self.sessions() as db:
            for (t, m), syms in groups.items():
                rows = db.scalars(
                    select(QuoteSnapshot).where(
                        QuoteSnapshot.provider == self.provider_name,
                        QuoteSnapshot.feed == self.feed.value,
                        QuoteSnapshot.at == t,
                        QuoteSnapshot.max_age_s == m,
                        QuoteSnapshot.symbol.in_(syms),
                    )
                )
                for r in rows:
                    # Same tz object as a fresh fetch (the driver returns Etc/UTC), so
                    # artifacts are byte-identical whether a quote was cached or fetched.
                    view = (
                        QuoteView(r.quote_ts.astimezone(UTC), r.bid, r.ask)
                        if r.quote_ts is not None and r.bid is not None and r.ask is not None
                        else None
                    )
                    out[(r.symbol, r.at.astimezone(UTC), r.max_age_s)] = view
        return out

    def _store(self, results: dict[QuoteKey, QuoteView | None]) -> None:
        now = self.clock.now()
        rows = [
            {
                "provider": self.provider_name,
                "feed": self.feed.value,
                "symbol": s,
                "at": t,
                "max_age_s": m,
                "quote_ts": v.ts if v else None,
                "bid": v.bid if v else None,
                "ask": v.ask if v else None,
                "status": "ok" if v else "none",
                "fetched_at": now,
            }
            for (s, t, m), v in results.items()
        ]
        with self.sessions() as db:
            for i in range(0, len(rows), 1000):
                db.execute(
                    insert(QuoteSnapshot).values(rows[i : i + 1000]).on_conflict_do_nothing()
                )
            db.commit()

    # -- provider ----------------------------------------------------------------------------

    def _fetch(self, keys: set[QuoteKey]) -> dict[QuoteKey, QuoteView | None]:
        assert self.provider is not None
        groups: dict[tuple[datetime, int], list[str]] = defaultdict(list)
        for s, t, m in keys:
            groups[(t, m)].append(s)
        results: dict[QuoteKey, QuoteView | None] = {}
        for (t, m), syms in sorted(groups.items()):
            resolved = self._window(syms, t, m, FIRST_PASS)
            unresolved = [s for s in syms if resolved.get(s) is None]
            if unresolved and m > FIRST_PASS.total_seconds():
                resolved.update(self._window(unresolved, t, m, timedelta(seconds=m)))
            for s in syms:
                results[(s, t, m)] = resolved.get(s)
        self._store(results)
        self.fetched += len(results)
        self.fetched_none += sum(v is None for v in results.values())
        return results

    def _window(
        self, syms: list[str], t: datetime, max_age_s: int, span: timedelta
    ) -> dict[str, QuoteView | None]:
        assert self.provider is not None
        self.requests += 1
        if self.requests % 250 == 0:
            log.info("quote_requests", requests=self.requests, at=t.isoformat())
        started = time.monotonic()
        batch = self.provider.get_quotes(
            sorted(syms), t - span, t + EPS, self.feed, max_records=MAX_RECORDS
        )
        self.fetch_seconds += time.monotonic() - started
        if batch.truncated:
            raise MarketDataError(f"quote window at {t.isoformat()} truncated; refusing to guess")
        return {s: last_valid(batch.quotes.get(s, []), t, max_age_s) for s in syms}
