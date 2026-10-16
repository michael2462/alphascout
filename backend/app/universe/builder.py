"""Deterministic construction of development universes of US-listed liquid equities.

Pipeline (cheap first, expensive only for survivors):
    Alpaca active assets -> metadata screen (tradable, exchange, PTP, listing directory: ETF /
    test issue / non-common instruments) -> daily SIP bars for the last N sessions -> price and
    ADV filters -> rank by mean dollar volume -> top `max_symbols`.

`select_universe` is pure: identical inputs give an identical universe and hash. `discover`
does the I/O. The result is a DEVELOPMENT universe: it is derived from today's asset list, so
names that were delisted or acquired during the backtest window are absent (survivorship bias).
"""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import fmean
from typing import Any, Final, Protocol

from app.core.calendar import ET, MarketCalendar
from app.core.clock import Clock, SystemClock
from app.db.repositories import canonical_hash
from app.domain.market import DailyBar
from app.market_data.provider import MarketDataProvider
from app.obs.logging import get_logger
from app.universe.listings import ListingDirectory
from app.universe.rules import UniverseRules, name_exclusion

KIND_DEVELOPMENT: Final = "development"
DEFAULT_NAME: Final = "m2-dev"
DEFAULT_LABEL: Final = "M2 Development Universe"
SYMBOLS_PER_DAILY_REQUEST: Final = 200
SETTLE_AFTER_CLOSE: Final = timedelta(minutes=20)  # SIP history excludes the latest 15 min

log = get_logger("universe")


def survivorship_warning(as_of: date) -> str:
    return (
        f"DEVELOPMENT universe built from the asset list and listing directory as of {as_of}. "
        "It is survivorship-biased: securities delisted, acquired or renamed before that date "
        "are absent. Results computed on it must not be presented as unbiased historical "
        "evidence."
    )


class AssetSource(Protocol):
    name: str

    def list_assets(self) -> list[dict[str, Any]]: ...


@dataclass(frozen=True, slots=True)
class Member:
    rank: int
    symbol: str
    name: str
    exchange: str
    last_close: float
    adv_shares: float
    adv_dollars: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "symbol": self.symbol,
            "name": self.name,
            "exchange": self.exchange,
            "last_close": self.last_close,
            "adv_shares": self.adv_shares,
            "adv_dollars": self.adv_dollars,
        }


@dataclass(frozen=True, slots=True)
class Candidate:
    symbol: str
    name: str
    exchange: str


@dataclass
class Selection:
    members: list[Member]
    excluded: dict[str, list[str]]  # reason -> sorted symbols
    funnel: dict[str, int]


@dataclass
class UniverseBuild:
    name: str
    label: str
    as_of: date
    generated_at: datetime
    rules: dict[str, Any]
    selection: Selection
    inputs: dict[str, Any] = field(default_factory=dict)
    kind: str = KIND_DEVELOPMENT

    @property
    def symbols(self) -> list[str]:
        return [m.symbol for m in self.selection.members]

    @property
    def symbols_hash(self) -> str:
        return symbols_hash(self.symbols)

    @property
    def content_hash(self) -> str:
        """Identity of the universe: name, kind, as-of, rules and ranked members. The
        generation time and raw-input provenance are recorded but deliberately not hashed."""
        return canonical_hash(
            {
                "name": self.name,
                "kind": self.kind,
                "as_of": self.as_of.isoformat(),
                "rules": self.rules,
                "members": [m.as_dict() for m in self.selection.members],
            }
        )

    @property
    def warning(self) -> str:
        return survivorship_warning(self.as_of)


def symbols_hash(symbols: Sequence[str]) -> str:
    """Order-independent identity of a symbol set."""
    return hashlib.sha256("\n".join(sorted(symbols)).encode("ascii")).hexdigest()


# -- pure selection ---------------------------------------------------------------------------


def screen_metadata(
    assets: Sequence[Mapping[str, Any]], directory: ListingDirectory, rules: UniverseRules
) -> tuple[list[Candidate], dict[str, list[str]]]:
    excluded: dict[str, list[str]] = {}
    candidates: list[Candidate] = []
    allowed = set(rules.exchanges)
    seen: set[str] = set()
    for a in assets:
        sym = str(a.get("symbol", "")).strip()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        reason = _asset_reason(a, allowed)
        listing = directory.listings.get(sym)
        if reason is None:
            if listing is None:
                reason = "not_in_listing_directory"
            elif listing.test_issue:
                reason = "test_issue"
            elif listing.etf:
                reason = "etf"
            else:
                reason = name_exclusion(listing.name, rules.exclude_adr)
        if reason is not None:
            excluded.setdefault(reason, []).append(sym)
            continue
        assert listing is not None
        candidates.append(Candidate(sym, listing.name, str(a.get("exchange"))))
    for syms in excluded.values():
        syms.sort()
    candidates.sort(key=lambda c: c.symbol)
    return candidates, excluded


def _asset_reason(a: Mapping[str, Any], allowed_exchanges: set[str]) -> str | None:
    if a.get("status") != "active":
        return "not_active"
    if a.get("tradable") is not True:
        return "not_tradable"
    if a.get("exchange") not in allowed_exchanges:
        return "exchange_not_allowed"
    if any(str(x).startswith("ptp") for x in (a.get("attributes") or [])):
        return "ptp"
    return None


def rank_by_liquidity(
    candidates: Sequence[Candidate],
    daily: Mapping[str, Sequence[DailyBar]],
    sessions: Sequence[date],
    rules: UniverseRules,
) -> tuple[list[Member], dict[str, list[str]]]:
    if len(sessions) != rules.lookback_sessions:
        raise ValueError("sessions must cover exactly the lookback window")
    window = set(sessions)
    as_of = max(sessions)
    excluded: dict[str, list[str]] = {}
    scored: list[tuple[float, str, Candidate, float, float]] = []
    for c in candidates:
        by_day = {b.session: b for b in daily.get(c.symbol, ()) if b.session in window}
        if len(by_day) < len(window):
            excluded.setdefault("insufficient_history", []).append(c.symbol)
            continue
        close = by_day[as_of].close
        if not rules.min_price <= close <= rules.max_price:
            excluded.setdefault("price_out_of_range", []).append(c.symbol)
            continue
        adv_shares = fmean(b.volume for b in by_day.values())
        if adv_shares < rules.min_adv_shares:
            excluded.setdefault("adv_below_min", []).append(c.symbol)
            continue
        adv_dollars = fmean(b.dollar_volume for b in by_day.values())
        scored.append((adv_dollars, c.symbol, c, close, adv_shares))

    scored.sort(key=lambda t: (-t[0], t[1]))
    members = [
        Member(
            rank=i + 1,
            symbol=c.symbol,
            name=c.name,
            exchange=c.exchange,
            last_close=round(close, 4),
            adv_shares=round(adv_shares, 1),
            adv_dollars=round(adv_dollars, 1),
        )
        for i, (adv_dollars, _, c, close, adv_shares) in enumerate(scored[: rules.max_symbols])
    ]
    if len(scored) > rules.max_symbols:
        excluded["below_top_n"] = sorted(t[1] for t in scored[rules.max_symbols :])
    for syms in excluded.values():
        syms.sort()
    return members, excluded


def select_universe(
    assets: Sequence[Mapping[str, Any]],
    directory: ListingDirectory,
    daily: Mapping[str, Sequence[DailyBar]],
    sessions: Sequence[date],
    rules: UniverseRules,
) -> Selection:
    candidates, excluded = screen_metadata(assets, directory, rules)
    members, liquidity_excluded = rank_by_liquidity(candidates, daily, sessions, rules)
    excluded.update(liquidity_excluded)
    funnel = {
        "assets": len({str(a.get("symbol")) for a in assets}),
        "after_metadata": len(candidates),
        "after_liquidity": len(members) + len(excluded.get("below_top_n", [])),
        "selected": len(members),
    }
    return Selection(members, dict(sorted(excluded.items())), funnel)


# -- I/O orchestration ------------------------------------------------------------------------


def discover(
    assets_source: AssetSource,
    directory: ListingDirectory,
    provider: MarketDataProvider,
    calendar: MarketCalendar,
    rules: UniverseRules,
    *,
    name: str = DEFAULT_NAME,
    label: str = DEFAULT_LABEL,
    as_of: date | None = None,
    clock: Clock | None = None,
) -> UniverseBuild:
    clock = clock or SystemClock()
    now = clock.now()
    latest = calendar.latest_completed_session(now, SETTLE_AFTER_CLOSE)
    as_of = as_of or latest
    if as_of > latest:
        raise ValueError(f"as-of {as_of} is not a completed session yet (latest {latest})")
    sessions = calendar.sessions_ending(as_of, rules.lookback_sessions)

    assets = assets_source.list_assets()
    candidates, _ = screen_metadata(assets, directory, rules)
    log.info("universe_metadata_screen", assets=len(assets), candidates=len(candidates))

    last = calendar.session(as_of)
    assert last is not None
    start = datetime.combine(sessions[0], datetime.min.time(), tzinfo=ET)  # daily-bar label
    end = last.close_utc
    daily: dict[str, list[DailyBar]] = {}
    rejected = 0
    received_at: datetime | None = None
    symbols = [c.symbol for c in candidates]
    for i in range(0, len(symbols), SYMBOLS_PER_DAILY_REQUEST):
        group = symbols[i : i + SYMBOLS_PER_DAILY_REQUEST]
        batch = provider.get_daily_bars(group, start, end, rules.feed, rules.adjustment)
        rejected += len(batch.rejected)
        received_at = batch.provenance.received_at
        for sym, bars in batch.bars.items():
            daily.setdefault(sym, []).extend(bars)

    selection = select_universe(assets, directory, daily, sessions, rules)
    inputs = {
        "asset_source": assets_source.name,
        "assets_sha256": canonical_hash(
            {"assets": sorted(assets, key=lambda a: str(a.get("symbol")))}
        ),
        "listing_directory": directory.provenance(),
        "daily_bars": {
            "provider": provider.name,
            "feed": rules.feed.value,
            "adjustment": rules.adjustment.value,
            "sessions": [sessions[0].isoformat(), as_of.isoformat()],
            "symbols_requested": len(symbols),
            "symbols_returned": len(daily),
            "rejected_records": rejected,
            "received_at": received_at.isoformat() if received_at else None,
        },
    }
    return UniverseBuild(
        name=name,
        label=label,
        as_of=as_of,
        generated_at=now,
        rules=rules.as_dict(),
        selection=selection,
        inputs=inputs,
    )
