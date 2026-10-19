"""SEC EDGAR filing metadata (form, 8-K items, acceptance time), stored insert-only.

Sources (fair-access policy: a declared User-Agent with a contact, at most 10 requests/s):
  https://www.sec.gov/files/company_tickers.json          current ticker -> CIK map
  https://data.sec.gov/submissions/CIK##########.json     filings.recent + older `files` pages

`acceptanceDateTime` in the submissions JSON is NOT the acceptance instant. Verified on
2026-10-18 against the filing index headers (ACCEPTANCE-DATETIME, Eastern time): Apple's
earnings 8-K accepted 2026-07-30 16:30:28 ET appears as "2026-07-31T00:30:28.000Z", and the
one accepted 2026-01-29 16:30:33 ET as "2026-01-30T02:30:33.000Z". The JSON value is the true
UTC instant shifted once more by the Eastern offset (+4 h in EDT, +5 h in EST), so
    true_utc = json_as_utc + utcoffset(ET)   (offset is -4 h or -5 h).
EDGAR accepts filings 06:00-22:00 ET, so no acceptance falls in a DST transition hour.
Only filing metadata is used; filing text is never sent to Claude.
"""

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Final, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.calendar import ET
from app.core.clock import Clock, SystemClock
from app.db.models import SecFetch, SecFiling, SecTickerMap
from app.obs.logging import get_logger

TICKERS_URL: Final = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL: Final = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
OLDER_URL: Final = "https://data.sec.gov/submissions/{name}"
MIN_INTERVAL_S: Final = 0.15  # under 10 requests per second
ACCEPTANCE_RULE: Final = "json_as_utc + utcoffset(America/New_York); verified 2026-10-18"
log = get_logger("research.filings")


class FilingsCacheMiss(LookupError):
    pass


class FilingsUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Filing:
    accession: str
    form: str
    items: str
    acceptance_at: datetime


def parse_acceptance(raw: str) -> datetime:
    """The true acceptance instant (UTC) from the submissions JSON value (see module doc)."""
    s = raw.strip().replace("Z", "")
    shifted = datetime.fromisoformat(s.split(".")[0]).replace(tzinfo=UTC)
    offset = shifted.astimezone(ET).utcoffset()
    assert offset is not None
    return shifted + offset


class SecFetcher(Protocol):
    def get_json(self, url: str) -> Any: ...


class SecClient:
    def __init__(
        self,
        user_agent: str,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        if not user_agent.strip():
            raise FilingsUnavailable("SEC_USER_AGENT is not configured")
        self._client = client or httpx.Client(timeout=30.0)
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._sleep = sleep
        self._max_retries = max_retries
        self._last = 0.0

    def get_json(self, url: str) -> Any:
        for attempt in range(self._max_retries + 1):
            wait = MIN_INTERVAL_S - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            resp = self._client.get(url, headers=self._headers)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 404:
                return None
            if resp.status_code in (403, 429) or resp.status_code >= 500:
                if attempt == self._max_retries:
                    break
                log.warning("sec_retry", status=resp.status_code, attempt=attempt)
                self._sleep(min(2.0**attempt, 30.0))
                continue
            break
        raise FilingsUnavailable(f"SEC request failed ({resp.status_code}) for {url}")


def _norm_ticker(sym: str) -> str:
    return sym.upper().replace(".", "-").replace("/", "-")


class FilingStore:
    """Ticker map snapshots, per-CIK filing fetches, and point-in-time reads."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        fetcher: SecFetcher | None,
        clock: Clock | None = None,
    ) -> None:
        self.sessions, self.fetcher = sessions, fetcher
        self.clock = clock or SystemClock()
        self._map: dict[str, int] | None = None
        self.map_sha256: str | None = None
        self.requests = 0

    # -- ticker -> CIK ---------------------------------------------------------------------

    def ticker_map(self) -> dict[str, int]:
        """An online store fetches a fresh snapshot once per instance (stored by sha256 and
        recorded in every bundle); an offline store uses the latest stored snapshot. The map is
        current, not point-in-time: a documented limitation for reused tickers."""
        if self._map is not None:
            return self._map
        with self.sessions() as s:
            row = None
            if self.fetcher is None:
                row = s.scalars(
                    select(SecTickerMap).order_by(SecTickerMap.fetched_at.desc())
                ).first()
                if row is None:
                    raise FilingsCacheMiss("no SEC ticker map cached (offline)")
            else:
                payload = self.fetcher.get_json(TICKERS_URL)
                self.requests += 1
                if not isinstance(payload, dict):
                    raise FilingsUnavailable("unexpected company_tickers.json shape")
                sha = hashlib.sha256(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                s.execute(
                    insert(SecTickerMap)
                    .values(sha256=sha, fetched_at=self.clock.now(), payload=payload)
                    .on_conflict_do_nothing()
                )
                s.commit()
                row = s.get(SecTickerMap, sha)
            assert row is not None
            self.map_sha256 = row.sha256
            self._map = {
                _norm_ticker(str(v["ticker"])): int(v["cik_str"]) for v in row.payload.values()
            }
        return self._map

    def cik(self, symbol: str) -> int | None:
        return self.ticker_map().get(_norm_ticker(symbol))

    # -- filings ---------------------------------------------------------------------------

    def ensure(self, cik: int, covered_from: date, fresh_after: datetime | None = None) -> None:
        """Filings of `cik` back to `covered_from` are cached by a fetch made after
        `fresh_after` (prospective runs need a fetch made after the cutoff)."""
        with self.sessions() as s:
            q = select(SecFetch).where(SecFetch.cik == cik)
            for f in s.scalars(q):
                ok_cover = f.covered_from is None or f.covered_from <= covered_from
                ok_fresh = fresh_after is None or f.fetched_at >= fresh_after
                if ok_cover and ok_fresh:
                    return
        if self.fetcher is None:
            raise FilingsCacheMiss(f"filings for CIK {cik} not cached (offline)")
        body = self.fetcher.get_json(SUBMISSIONS_URL.format(cik=cik))
        self.requests += 1
        rows: list[dict[str, Any]] = []
        if body:
            filings = body.get("filings") or {}
            rows += _rows(cik, filings.get("recent") or {})
            # Older pages are only needed when they reach back into the requested range.
            for page in filings.get("files") or []:
                if date.fromisoformat(page["filingTo"]) >= covered_from:
                    older = self.fetcher.get_json(OLDER_URL.format(name=page["name"]))
                    self.requests += 1
                    rows += _rows(cik, older or {})
        now = self.clock.now()
        with self.sessions() as s:
            for i in range(0, len(rows), 1000):
                chunk = [{**r, "fetched_at": now} for r in rows[i : i + 1000]]
                s.execute(insert(SecFiling).values(chunk).on_conflict_do_nothing())
            s.execute(
                insert(SecFetch)
                .values(
                    cik=cik,
                    fetched_at=now,
                    filings=len(rows),
                    covered_from=covered_from,
                )
                .on_conflict_do_nothing()
            )
            s.commit()

    def visible(self, cik: int, start: datetime, latest: datetime) -> list[Filing]:
        with self.sessions() as s:
            rows = s.scalars(
                select(SecFiling).where(
                    SecFiling.cik == cik,
                    SecFiling.acceptance_at >= start,
                    SecFiling.acceptance_at <= latest,
                )
            ).all()
        out = [Filing(r.accession, r.form, r.items, r.acceptance_at) for r in rows]
        out.sort(key=lambda f: (f.acceptance_at, f.accession), reverse=True)
        return out


def _rows(cik: int, block: dict[str, Any]) -> list[dict[str, Any]]:
    acc = block.get("accessionNumber") or []
    out = []
    for i, a in enumerate(acc):
        raw = str(block["acceptanceDateTime"][i])
        out.append(
            {
                "cik": cik,
                "accession": str(a),
                "form": str(block["form"][i])[:20],
                "items": str((block.get("items") or [""] * len(acc))[i] or ""),
                "filing_date": date.fromisoformat(str(block["filingDate"][i])),
                "acceptance_raw": raw[:40],
                "acceptance_at": parse_acceptance(raw),
            }
        )
    return out
