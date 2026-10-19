"""Alpaca (Benzinga) news: fetched per symbol and window, stored insert-only, read point-in-time.

Verified against the real API (2026-10-17, Basic plan): GET /v1beta1/news with symbols, start,
end, limit (<=50), sort, page_token; items carry id, created_at, updated_at, headline, summary,
author, source, symbols, url, and `content` is empty unless requested. History reaches 2015.
About 70% of items have updated_at about one second after created_at.

Point-in-time rule: an item is visible at cutoff T only if created_at <= T - buffer and
updated_at <= T (a later edit means the version visible at T is unknown, so it is dropped).
"""

import hashlib
import html
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

import httpx
from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import Clock, SystemClock, require_aware
from app.db.models import NewsItem, NewsWindow
from app.market_data.alpaca import DATA_BASE_URL, _AlpacaHttp, _rfc3339, parse_ts
from app.obs.logging import get_logger

PROVIDER: Final = "alpaca"
PAGE_LIMIT: Final = 50
log = get_logger("research.news")


class NewsCacheMiss(LookupError):
    """Offline run asked for a news window that was never fetched."""


@dataclass(frozen=True, slots=True)
class News:
    id: int
    created_at: datetime
    updated_at: datetime
    headline: str
    summary: str
    source: str
    symbols: tuple[str, ...]


class NewsFetcher(Protocol):
    def fetch(self, symbol: str, start: datetime, end: datetime) -> list[dict[str, Any]]: ...


class AlpacaNews:
    name = PROVIDER

    def __init__(
        self,
        key_id: str,
        secret_key: str,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        import time

        self._http = _AlpacaHttp(
            client or httpx.Client(base_url=DATA_BASE_URL, timeout=30.0),
            key_id,
            secret_key,
            5,
            sleep or time.sleep,
        )

    def fetch(self, symbol: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Raw items tagged with `symbol` and created in [start, end)."""
        params = {
            "symbols": symbol,
            "start": _rfc3339(start),
            "end": _rfc3339(end),
            "limit": PAGE_LIMIT,
            "sort": "asc",
            "include_content": "false",
        }
        out = []
        for page in self._http.paginate("/v1beta1/news", params):
            for raw in page.get("news") or []:
                if parse_ts(raw["created_at"]) < end:  # the provider's end is inclusive
                    out.append(raw)
        return out


def _clean(text: str | None) -> str:
    return " ".join(html.unescape(text or "").split())


def _sha(raw: dict[str, Any]) -> str:
    keys = ("id", "created_at", "updated_at", "headline", "summary", "symbols", "source")
    blob = "\x1f".join(str(raw.get(k)) for k in keys)
    return hashlib.sha256(blob.encode()).hexdigest()


class NewsStore:
    """Insert-only cache of news items and of the windows that were fetched."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        fetcher: NewsFetcher | None,
        clock: Clock | None = None,
    ) -> None:
        self.sessions, self.fetcher = sessions, fetcher
        self.clock = clock or SystemClock()
        self.requests = 0

    def ensure(self, symbol: str, start: datetime, end: datetime) -> None:
        """Make sure the window [start, end) for `symbol` is cached (fetch once if online)."""
        start, end = require_aware(start), require_aware(end)
        with self.sessions() as s:
            if s.get(NewsWindow, (PROVIDER, symbol, start, end)) is not None:
                return
        if self.fetcher is None:
            raise NewsCacheMiss(f"news {symbol} {start.isoformat()}..{end.isoformat()} not cached")
        raws = self.fetcher.fetch(symbol, start, end)
        self.requests += 1
        now = self.clock.now()
        with self.sessions() as s:
            if raws:
                rows = [
                    {
                        "provider": PROVIDER,
                        "id": int(r["id"]),
                        "updated_at": parse_ts(r["updated_at"]),
                        "created_at": parse_ts(r["created_at"]),
                        "headline": _clean(r.get("headline")),
                        "summary": _clean(r.get("summary")),
                        "author": _clean(r.get("author")),
                        "source": str(r.get("source") or "")[:60],
                        "symbols": sorted({str(x).upper() for x in r.get("symbols") or []}),
                        "url": str(r.get("url") or ""),
                        "content_sha256": _sha(r),
                        "raw": {k: v for k, v in r.items() if k not in ("content", "images")},
                        "fetched_at": now,
                    }
                    for r in raws
                ]
                s.execute(insert(NewsItem).values(rows).on_conflict_do_nothing())
            s.execute(
                insert(NewsWindow)
                .values(
                    provider=PROVIDER,
                    symbol=symbol,
                    start_at=start,
                    end_at=end,
                    item_count=len(raws),
                    fetched_at=now,
                )
                .on_conflict_do_nothing()
            )
            s.commit()

    def visible(
        self, symbol: str, start: datetime, end: datetime, cutoff: datetime, buffer_s: int
    ) -> tuple[list[News], int]:
        """Items tagged `symbol` created in [start, end) that were visible at `cutoff`, newest
        first, plus the number dropped because they were edited after the cutoff."""
        self.ensure(symbol, start, end)
        from datetime import timedelta

        latest_created = cutoff - timedelta(seconds=buffer_s)
        with self.sessions() as s:
            rows = s.scalars(
                select(NewsItem).where(
                    and_(
                        NewsItem.provider == PROVIDER,
                        NewsItem.created_at >= start,
                        NewsItem.created_at < end,
                        NewsItem.symbols.contains([symbol]),
                    )
                )
            ).all()
        latest: dict[int, NewsItem] = {}
        for r in rows:  # one row per stored version; keep the latest stored version
            if r.id not in latest or r.updated_at > latest[r.id].updated_at:
                latest[r.id] = r
        out, edited_after = [], 0
        for r in latest.values():
            if r.created_at > latest_created:
                continue
            if r.updated_at > cutoff:
                edited_after += 1
                continue
            if not (r.headline or r.summary):
                continue
            out.append(
                News(
                    r.id,
                    r.created_at,
                    r.updated_at,
                    r.headline,
                    r.summary,
                    r.source,
                    tuple(r.symbols),
                )
            )
        out.sort(key=lambda n: (n.created_at, n.id), reverse=True)
        return out, edited_after


def fetch_many(store: NewsStore, windows: Sequence[tuple[str, datetime, datetime]]) -> None:
    for i, (sym, start, end) in enumerate(windows, start=1):
        store.ensure(sym, start, end)
        if i % 250 == 0:
            log.info("news_windows", done=i, of=len(windows), requests=store.requests)
