"""Alpaca Market Data v2 adapter (REST).

Verified against docs.alpaca.markets (2026-10-16):
  GET {base}/v2/stocks/bars        symbols, timeframe (e.g. 5Min), start, end, limit<=10000
                                   (total, not per symbol), adjustment, feed, sort, page_token
  GET {base}/v2/stocks/quotes      same paging; fields t, bp, ap, bs, as, ...
  GET {base}/v2/stocks/bars/latest symbols, feed
  GET {paper}/v2/assets            status, asset_class (trading API; paper host only)
Pages are ordered by symbol then time, and a page may cover only one symbol.

Free ("basic") plan: real-time IEX only; SIP history excludes the latest 15 minutes. Requests
that would need restricted data raise DataEntitlementError rather than silently degrading.
Verified against the real API (2026-10-16, tests/live):
  - bar `t` is the bar *start* (a 5-minute bar aggregates the 1-minute bars it starts with);
  - daily bars are labelled midnight ET of their session;
  - `end` is *inclusive* on Alpaca's side (a request ending 20:00 returns the bar starting at
    20:00). This adapter enforces half-open [start, end) so callers never see that bar;
  - without `end`, recent SIP requests silently stop 15 minutes ago; with an `end` inside that
    window Alpaca answers 403. This adapter always sends `end` and refuses such requests itself.
"""

import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

import httpx
from pydantic import ValidationError

from app.config.paper_guard import assert_paper_url
from app.core.calendar import ET
from app.core.clock import Clock, SystemClock, require_aware
from app.domain.market import Adjustment, Bar, DailyBar, Feed, Provenance, Quote
from app.market_data.provider import (
    AuthenticationError,
    BarBatch,
    DailyBarBatch,
    DataEntitlementError,
    MarketDataError,
    QuoteBatch,
    RejectedRecord,
)
from app.obs.logging import get_logger

DATA_BASE_URL: Final = "https://data.alpaca.markets"
PAGE_LIMIT: Final = 10_000
SIP_RECENT_RESTRICTION: Final = timedelta(minutes=15)
DataPlan = Literal["basic", "algo_trader_plus"]

log = get_logger("market_data.alpaca")


class AlpacaMarketData:
    name = "alpaca"

    def __init__(
        self,
        key_id: str,
        secret_key: str,
        plan: DataPlan = "basic",
        *,
        client: httpx.Client | None = None,
        clock: Clock | None = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = _AlpacaHttp(
            client or httpx.Client(base_url=DATA_BASE_URL, timeout=30.0),
            key_id,
            secret_key,
            max_retries,
            sleep,
        )
        self.plan = plan
        self._clock = clock or SystemClock()

    # -- public API ------------------------------------------------------------------------

    def get_bars(
        self,
        symbols: Sequence[str],
        timeframe_minutes: int,
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> BarBatch:
        self._check_range(start, end)
        self._check_entitlement(feed, end)
        params = {
            "symbols": _symbols(symbols),
            "timeframe": f"{timeframe_minutes}Min",
            "start": _rfc3339(start),
            "end": _rfc3339(end),
            "limit": PAGE_LIMIT,
            "adjustment": adjustment.value,
            "feed": feed.value,
            "sort": "asc",
        }
        batch = BarBatch(provenance=self._provenance(feed, adjustment))
        for page in self._paginate("/v2/stocks/bars", params):
            for sym, rows in (page.get("bars") or {}).items():
                for raw in rows:
                    self._add_bar(batch, sym, raw, timeframe_minutes)
        return _before(batch, end)

    def get_daily_bars(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> DailyBarBatch:
        """Daily bars whose label falls in [start, end). Alpaca labels a daily bar with
        midnight ET of its session, so `start` must be at or before that midnight."""
        self._check_range(start, end)
        self._check_entitlement(feed, end)
        params = {
            "symbols": _symbols(symbols),
            "timeframe": "1Day",
            "start": _rfc3339(start),
            "end": _rfc3339(end),
            "limit": PAGE_LIMIT,
            "adjustment": adjustment.value,
            "feed": feed.value,
            "sort": "asc",
        }
        batch = DailyBarBatch(provenance=self._provenance(feed, adjustment))
        for page in self._paginate("/v2/stocks/bars", params):
            for sym, rows in (page.get("bars") or {}).items():
                for raw in rows:
                    try:
                        bar = _daily_bar(sym, raw)
                    except (KeyError, ValueError, ValidationError) as exc:
                        batch.rejected.append(RejectedRecord(sym, raw, _reason(exc)))
                        continue
                    batch.bars.setdefault(sym, []).append(bar)
        return batch

    def get_latest_bars(self, symbols: Sequence[str], feed: Feed) -> BarBatch:
        self._check_entitlement(feed, self._clock.now())
        body = self._http.get(
            "/v2/stocks/bars/latest", {"symbols": _symbols(symbols), "feed": feed.value}
        )
        batch = BarBatch(provenance=self._provenance(feed, Adjustment.RAW))
        for sym, raw in (body.get("bars") or {}).items():
            self._add_bar(batch, sym, raw, 1)  # latest-bar endpoint returns 1-minute bars
        return batch

    def get_quotes(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        max_records: int = 10_000,
    ) -> QuoteBatch:
        self._check_range(start, end)
        self._check_entitlement(feed, end)
        params = {
            "symbols": _symbols(symbols),
            "start": _rfc3339(start),
            "end": _rfc3339(end),
            "limit": min(PAGE_LIMIT, max_records),
            "feed": feed.value,
            "sort": "asc",
        }
        batch = QuoteBatch(provenance=self._provenance(feed, Adjustment.RAW))
        seen = 0
        for page in self._paginate("/v2/stocks/quotes", params):
            for sym, rows in (page.get("quotes") or {}).items():
                for raw in rows:
                    if seen >= max_records:
                        batch.truncated = True
                        return batch
                    try:
                        q = Quote(
                            symbol=sym,
                            ts=parse_ts(raw["t"]),
                            bid=raw["bp"],
                            ask=raw["ap"],
                            bid_size=raw["bs"],
                            ask_size=raw["as"],
                        )
                    except (KeyError, ValueError, ValidationError) as exc:
                        batch.rejected.append(RejectedRecord(sym, raw, _reason(exc)))
                        continue
                    if q.ts >= end:
                        continue  # Alpaca's end is inclusive; keep [start, end)
                    batch.quotes.setdefault(sym, []).append(q)
                    seen += 1
        return batch

    # -- internals -------------------------------------------------------------------------

    def _add_bar(self, batch: BarBatch, sym: str, raw: dict[str, Any], tf: int) -> None:
        try:
            bar = Bar(
                symbol=sym,
                start=parse_ts(raw["t"]),
                timeframe_minutes=tf,
                open=raw["o"],
                high=raw["h"],
                low=raw["l"],
                close=raw["c"],
                volume=raw["v"],
                trade_count=raw.get("n"),
                vwap=raw.get("vw"),
            )
        except (KeyError, ValueError, ValidationError) as exc:
            batch.rejected.append(RejectedRecord(sym, raw, _reason(exc)))
            return
        batch.bars.setdefault(sym, []).append(bar)

    def _provenance(self, feed: Feed, adjustment: Adjustment) -> Provenance:
        return Provenance(
            provider=self.name, feed=feed, adjustment=adjustment, received_at=self._clock.now()
        )

    @staticmethod
    def _check_range(start: datetime, end: datetime) -> None:
        if require_aware(start) >= require_aware(end):
            raise ValueError("start must be before end")

    def _check_entitlement(self, feed: Feed, end: datetime) -> None:
        if self.plan != "basic" or feed is not Feed.SIP:
            return
        cutoff = self._clock.now() - SIP_RECENT_RESTRICTION
        if require_aware(end) > cutoff:
            raise DataEntitlementError(
                "SIP data newer than 15 minutes is not available on the basic plan; "
                f"request ends {end.isoformat()}, latest allowed {cutoff.isoformat()}"
            )

    def _paginate(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        return self._http.paginate(path, params)


class AlpacaAssets:
    """Asset master from the Alpaca *trading* API. Only the paper host is accepted, so this
    client can never reach a live trading endpoint (it only reads reference data anyway)."""

    name = "alpaca"

    def __init__(
        self,
        key_id: str,
        secret_key: str,
        base_url: str,
        *,
        client: httpx.Client | None = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        base = assert_paper_url(base_url)
        self._http = _AlpacaHttp(
            client or httpx.Client(base_url=base, timeout=60.0),
            key_id,
            secret_key,
            max_retries,
            sleep,
        )

    def list_assets(self) -> list[dict[str, Any]]:
        """All active US equity assets, exactly as returned (one unpaginated response)."""
        body = self._http.get_any("/v2/assets", {"status": "active", "asset_class": "us_equity"})
        if not isinstance(body, list):
            raise MarketDataError("unexpected /v2/assets response shape")
        return body


class _AlpacaHttp:
    """Authenticated GET with bounded retries on 429/5xx/transport errors. Shared by the data
    and trading-API clients; credentials only ever travel in headers."""

    def __init__(
        self,
        client: httpx.Client,
        key_id: str,
        secret_key: str,
        max_retries: int,
        sleep: Callable[[float], None],
    ) -> None:
        if not key_id or not secret_key:
            raise AuthenticationError("Alpaca credentials are not configured")
        self._client = client
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret_key}
        self._max_retries = max_retries
        self._sleep = sleep

    def paginate(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        token: str | None = None
        while True:
            page = self.get(path, {**params, **({"page_token": token} if token else {})})
            yield page
            token = page.get("next_page_token")
            if not token:
                return

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        body = self.get_any(path, params)
        if not isinstance(body, dict):
            raise MarketDataError(f"unexpected response shape from {path}")
        return body

    def get_any(self, path: str, params: dict[str, Any]) -> Any:
        attempt = 0
        while True:
            try:
                resp = self._client.get(path, params=params, headers=self._headers)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise MarketDataError(
                        f"transport error after retries: {type(exc).__name__}"
                    ) from exc
                self._backoff(attempt, None, path, f"transport:{type(exc).__name__}")
                attempt += 1
                continue

            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (401, 403):
                raise AuthenticationError(f"Alpaca rejected credentials ({resp.status_code})")
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt >= self._max_retries:
                    raise MarketDataError(f"Alpaca {resp.status_code} after {attempt} retries")
                self._backoff(attempt, resp, path, str(resp.status_code))
                attempt += 1
                continue
            raise MarketDataError(f"Alpaca {resp.status_code}: {resp.text[:300]}")

    def _backoff(self, attempt: int, resp: httpx.Response | None, path: str, why: str) -> None:
        delay = min(2.0**attempt, 30.0)
        if resp is not None:
            reset = resp.headers.get("X-RateLimit-Reset")
            retry_after = resp.headers.get("Retry-After")
            if reset and reset.isdigit():
                delay = max(0.5, min(60.0, int(reset) - time.time()))
            elif retry_after and retry_after.isdigit():
                delay = min(60.0, float(retry_after))
        log.warning("market_data_retry", path=path, reason=why, attempt=attempt, delay_s=delay)
        self._sleep(delay)


def _before(batch: BarBatch, end: datetime) -> BarBatch:
    """Drop bars starting at `end`: Alpaca treats `end` as inclusive, the provider contract is
    half-open."""
    batch.bars = {sym: [b for b in bars if b.start < end] for sym, bars in batch.bars.items()}
    batch.bars = {sym: bars for sym, bars in batch.bars.items() if bars}
    return batch


def _daily_bar(sym: str, raw: dict[str, Any]) -> DailyBar:
    label = parse_ts(raw["t"]).astimezone(ET)
    if (label.hour, label.minute, label.second) != (0, 0, 0):
        raise ValueError(f"daily bar not labelled at midnight ET: {raw['t']}")
    return DailyBar(
        symbol=sym,
        session=label.date(),
        open=raw["o"],
        high=raw["h"],
        low=raw["l"],
        close=raw["c"],
        volume=raw["v"],
        trade_count=raw.get("n"),
        vwap=raw.get("vw"),
    )


def parse_ts(value: str) -> datetime:
    """Parse Alpaca RFC-3339 timestamps (nanosecond precision, 'Z' suffix) to UTC."""
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if "." in s:
        head, rest = s.split(".", 1)
        frac, tz = _split_tz(rest)
        s = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    dt = datetime.fromisoformat(s)
    return require_aware(dt).astimezone(UTC)


def _split_tz(rest: str) -> tuple[str, str]:
    for i, ch in enumerate(rest):
        if ch in "+-":
            return rest[:i], rest[i:]
    return rest, ""


def _rfc3339(dt: datetime) -> str:
    return require_aware(dt).astimezone(UTC).isoformat().replace("+00:00", "Z")


def _symbols(symbols: Sequence[str]) -> str:
    cleaned = sorted({s.strip().upper() for s in symbols if s.strip()})
    if not cleaned:
        raise ValueError("at least one symbol is required")
    return ",".join(cleaned)


def _reason(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
