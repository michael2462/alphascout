"""Universe: listing directory, security-type rules, deterministic selection, discovery."""

import random
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from app.config.paper_guard import PAPER_BASE_URL
from app.core.calendar import ET, MarketCalendar
from app.core.clock import FixedClock
from app.domain.market import Adjustment, DailyBar, Feed, Provenance
from app.market_data.alpaca import AlpacaAssets
from app.market_data.provider import DailyBarBatch, MarketDataError
from app.universe.builder import (
    SETTLE_AFTER_CLOSE,
    Candidate,
    UniverseBuild,
    discover,
    rank_by_liquidity,
    screen_metadata,
    select_universe,
    symbols_hash,
)
from app.universe.listings import (
    Listing,
    ListingDirectory,
    ListingFormatError,
    build_directory,
    parse_listing_file,
)
from app.universe.rules import UniverseRules, name_exclusion

NASDAQ = (
    "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|"
    "NextShares\n"
    "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N\n"
    "SQQQ|ProShares UltraPro Short QQQ|G|N|N|100|Y|N\n"
    "ZXZZT|NASDAQ TEST STOCK|G|Y|N|100|N|N\n"
    "File Creation Time: 1016202610:01|||||||\n"
)
OTHER = (
    "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
    "T|AT&T Inc.|N|T|N|100|N|T\n"
    "BRK.B|Berkshire Hathaway Inc. New Common Stock|N|BRK.B|N|40|N|BRK.B\n"
    "SPY|State Street SPDR S&P 500 ETF Trust|P|SPY|Y|40|N|SPY\n"
    "File Creation Time: 1016202610:01||||||\n"
)


# --- listing directory --------------------------------------------------------------------


def test_listing_files_parse_flags_and_trailer() -> None:
    d = build_directory({"nasdaqlisted.txt": NASDAQ, "otherlisted.txt": OTHER})
    assert d.listings["SQQQ"].etf and d.listings["SPY"].etf
    assert not d.listings["AAPL"].etf and not d.listings["T"].etf
    assert d.listings["ZXZZT"].test_issue
    assert d.listings["BRK.B"].name == "Berkshire Hathaway Inc. New Common Stock"
    nasdaq, other = d.files
    assert nasdaq.rows == 3 and other.rows == 3
    assert nasdaq.created_at == datetime(2026, 10, 16, 10, 1, tzinfo=ET)
    assert len(nasdaq.sha256) == 64


@pytest.mark.parametrize(
    "text, match",
    [
        (NASDAQ.replace("|ETF|", "|IsETF|"), "unexpected header"),
        (NASDAQ.replace("File Creation Time: 1016202610:01|||||||\n", ""), "trailer"),
        (NASDAQ.replace("|100|N|N\n", "|100|X|N\n", 1), "bad flags"),
        ("", "empty"),
    ],
)
def test_listing_format_changes_fail_loudly(text: str, match: str) -> None:
    with pytest.raises(ListingFormatError, match=match):
        parse_listing_file("nasdaqlisted.txt", text)


# --- security-type rules ------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, reason",
    [
        ("Apple Inc. - Common Stock", None),
        ("AT&T Inc.", None),  # no descriptor: kept (a positive match would drop it)
        ("Medtronic plc. Ordinary Shares", None),
        ("United Parcel Service, Inc. Class B Common Stock", None),  # "United" is not "unit"
        ("Brightspire Capital, Inc. Class A Common Stock", None),  # "Bright" is not "right"
        ("Highview Merger Corp. - Units", "unit"),
        ("Gorilla Technology Group Inc. - Warrant", "warrant"),
        ("BOA Acquisition Corp. II - Rights", "right"),
        ("EPR Properties 5.750% Series G Cumulative Redeemable Preferred Shares", "preferred"),
        ("Sachem Capital Corp. 6.00% Notes due 2026", "debt"),
        ("iPath Series B S&P 500 VIX Short-Term Futures ETN", "etn"),
        ("Nuveen Global High Income Fund Common Shares of Beneficial Interest", "fund"),
        ("Enterprise Products Partners L.P. Common Stock", "limited_partnership"),
        ("Alibaba Group Holding Limited American Depositary Shares", "adr"),
        ("Banco De Chile ADS", "adr"),
        ("ASML Holding N.V. - New York Registry Shares", "adr"),
    ],
)
def test_name_exclusions(name: str, reason: str | None) -> None:
    assert name_exclusion(name, exclude_adr=True) == reason


def test_adr_rule_is_configurable() -> None:
    assert name_exclusion("Banco De Chile ADS", exclude_adr=False) is None


def asset(sym: str, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "symbol": sym,
        "status": "active",
        "tradable": True,
        "exchange": "NYSE",
        "attributes": [],
        "class": "us_equity",
    }
    base.update(kw)
    return base


def directory(*rows: tuple[str, str, bool, bool]) -> ListingDirectory:
    return ListingDirectory({s: Listing(s, n, etf, test, "x") for s, n, etf, test in rows}, ())


def test_metadata_screen_records_first_failing_reason() -> None:
    d = directory(
        ("AAA", "Alpha Inc. Common Stock", False, False),
        ("ETFX", "Some ETF", True, False),
        ("TST", "Test", False, True),
        ("WRT", "Foo Corp - Warrants", False, False),
        ("OTCX", "Otc Co", False, False),
        ("MLP", "Pipeline Co", False, False),
        ("HALT", "Halted Inc", False, False),
    )
    assets = [
        asset("AAA"),
        asset("AAA"),  # duplicate in the provider response: counted once
        asset("ETFX", exchange="ARCA"),
        asset("TST"),
        asset("WRT"),
        asset("OTCX", exchange="OTC"),
        asset("MLP", attributes=["ptp_no_exception"]),
        asset("HALT", tradable=False),
        asset("GONE", status="inactive"),
        asset("NODIR"),
    ]
    candidates, excluded = screen_metadata(assets, d, UniverseRules())
    assert [c.symbol for c in candidates] == ["AAA"]
    assert excluded == {
        "etf": ["ETFX"],
        "test_issue": ["TST"],
        "warrant": ["WRT"],
        "exchange_not_allowed": ["OTCX"],
        "ptp": ["MLP"],
        "not_tradable": ["HALT"],
        "not_active": ["GONE"],
        "not_in_listing_directory": ["NODIR"],
    }


# --- liquidity ranking --------------------------------------------------------------------

SESSIONS = [date(2026, 10, 13), date(2026, 10, 14), date(2026, 10, 15)]
RULES3 = UniverseRules(lookback_sessions=3, max_symbols=2)


def daily(
    sym: str, close: float, volume: int, sessions: Sequence[date] = SESSIONS
) -> list[DailyBar]:
    return [
        DailyBar(
            symbol=sym, session=d, open=close, high=close, low=close, close=close, volume=volume
        )
        for d in sessions
    ]


def test_rank_filters_price_adv_history_and_takes_top_n() -> None:
    cands = [
        Candidate(s, s, "NYSE")
        for s in ["LOW", "HIGH", "EDGE5", "EDGE100", "THIN", "NEW", "BIG", "TIE"]
    ]
    bars = {
        "LOW": daily("LOW", 4.99, 5_000_000),
        "HIGH": daily("HIGH", 100.01, 5_000_000),
        "EDGE5": daily("EDGE5", 5.0, 2_000_000),  # $10M/day, bounds inclusive
        "EDGE100": daily("EDGE100", 100.0, 1_000_000),  # $100M/day, ADV exactly at minimum
        "THIN": daily("THIN", 50.0, 999_999),
        "NEW": daily("NEW", 50.0, 9_000_000, SESSIONS[1:]),  # missing a lookback session
        "BIG": daily("BIG", 50.0, 2_000_000),  # $100M/day: ties EDGE100
        "TIE": daily("TIE", 10.0, 1_000_000),  # $10M/day: ties EDGE5
    }
    members, excluded = rank_by_liquidity(cands, bars, SESSIONS, RULES3)
    assert [(m.rank, m.symbol) for m in members] == [(1, "BIG"), (2, "EDGE100")]  # tie -> symbol
    assert members[0].adv_dollars == 100_000_000.0 and members[0].last_close == 50.0
    assert excluded == {
        "price_out_of_range": ["HIGH", "LOW"],
        "adv_below_min": ["THIN"],
        "insufficient_history": ["NEW"],
        "below_top_n": ["EDGE5", "TIE"],
    }


def test_price_uses_as_of_close_and_adv_is_a_mean() -> None:
    bars = [
        DailyBar(symbol="X", session=d, open=c, high=c, low=c, close=c, volume=v)
        for d, c, v in zip(
            SESSIONS, [150.0, 120.0, 99.0], [500_000, 1_000_000, 1_600_000], strict=True
        )
    ]
    members, _ = rank_by_liquidity([Candidate("X", "X", "NYSE")], {"X": bars}, SESSIONS, RULES3)
    (m,) = members
    assert m.last_close == 99.0 and m.adv_shares == pytest.approx(1_033_333.3)


def test_selection_is_deterministic_and_hash_tracks_rules() -> None:
    d = directory(*[(s, f"{s} Inc. Common Stock", False, False) for s in "ABCDEF"])
    assets = [asset(s) for s in "ABCDEF"]
    bars = {s: daily(s, 10.0 + i, 2_000_000) for i, s in enumerate("ABCDEF")}

    def build(seed: int, rules: UniverseRules) -> str:
        rng = random.Random(seed)  # noqa: S311 - shuffling test input, not crypto
        shuffled_assets = rng.sample(assets, len(assets))
        shuffled_bars = {k: rng.sample(v, len(v)) for k, v in rng.sample(sorted(bars.items()), 6)}
        sel = select_universe(shuffled_assets, d, shuffled_bars, SESSIONS, rules)
        return UniverseBuild(
            "t", "T", SESSIONS[-1], datetime(2026, 10, 16, tzinfo=UTC), rules.as_dict(), sel
        ).content_hash

    first = build(1, RULES3)
    assert all(build(seed, RULES3) == first for seed in range(2, 8))
    assert build(1, UniverseRules(lookback_sessions=3, max_symbols=3)) != first


def test_symbols_hash_is_order_independent() -> None:
    assert symbols_hash(["B", "A"]) == symbols_hash(["A", "B"])
    assert symbols_hash(["A"]) != symbols_hash(["A", "B"])


# --- calendar helpers ---------------------------------------------------------------------


def test_session_walks_handle_holidays() -> None:
    cal = MarketCalendar()
    # 2026-11-26 Thanksgiving; 11-27 early close.
    assert cal.previous_session(date(2026, 11, 27)) == date(2026, 11, 25)
    assert cal.previous_session(date(2026, 11, 29)) == date(2026, 11, 27)  # from a Sunday
    assert cal.sessions_ending(date(2026, 11, 30), 3) == [
        date(2026, 11, 25),
        date(2026, 11, 27),
        date(2026, 11, 30),
    ]
    with pytest.raises(ValueError):
        cal.sessions_ending(date(2026, 11, 26), 2)


@pytest.mark.parametrize(
    "at, expected",
    [
        (datetime(2026, 10, 16, 14, 30, tzinfo=UTC), date(2026, 10, 15)),  # Fri, during session
        (datetime(2026, 10, 16, 20, 10, tzinfo=UTC), date(2026, 10, 15)),  # 10 min after close
        (datetime(2026, 10, 16, 20, 20, tzinfo=UTC), date(2026, 10, 16)),  # settled
        (datetime(2026, 10, 18, 15, 0, tzinfo=UTC), date(2026, 10, 16)),  # Sunday
    ],
)
def test_latest_completed_session(at: datetime, expected: date) -> None:
    assert MarketCalendar().latest_completed_session(at, SETTLE_AFTER_CLOSE) == expected


# --- discovery orchestration --------------------------------------------------------------


class FakeAssets:
    name = "fake-assets"

    def __init__(self, assets: list[dict[str, Any]]) -> None:
        self.assets = assets

    def list_assets(self) -> list[dict[str, Any]]:
        return self.assets


class FakeDaily:
    name = "fake"

    def __init__(self, cal: MarketCalendar, volume: dict[str, int]) -> None:
        self.cal, self.volume = cal, volume
        self.calls: list[tuple[tuple[str, ...], datetime, datetime]] = []

    def get_daily_bars(
        self,
        symbols: Sequence[str],
        start: datetime,
        end: datetime,
        feed: Feed,
        adjustment: Adjustment = Adjustment.SPLIT,
    ) -> DailyBarBatch:
        self.calls.append((tuple(symbols), start, end))
        batch = DailyBarBatch(
            Provenance(
                provider="fake",
                feed=feed,
                adjustment=adjustment,
                received_at=datetime(2026, 10, 16, 15, tzinfo=UTC),
            )
        )
        d = start.astimezone(ET).date()
        while d <= end.astimezone(ET).date():
            if self.cal.is_trading_day(d):
                for s in symbols:
                    batch.bars.setdefault(s, []).extend(daily(s, 20.0, self.volume[s], [d]))
            d = date.fromordinal(d.toordinal() + 1)
        return batch


def test_discover_uses_latest_completed_session_and_records_inputs() -> None:
    cal = MarketCalendar()
    syms = [f"S{i:03d}" for i in range(250)]
    d = directory(*[(s, f"{s} Inc. Common Stock", False, False) for s in syms])
    provider = FakeDaily(cal, {s: 1_000_000 + i for i, s in enumerate(syms)})
    build = discover(
        FakeAssets([asset(s) for s in syms]),
        d,
        provider,  # type: ignore[arg-type]
        cal,
        UniverseRules(),
        clock=FixedClock(datetime(2026, 10, 16, 14, 30, tzinfo=UTC)),  # Fri 10:30 ET
    )
    assert build.as_of == date(2026, 10, 15)
    assert len(build.symbols) == 200 and build.symbols[0] == "S249"  # highest volume first
    assert build.selection.excluded["below_top_n"][:2] == ["S000", "S001"]
    assert [len(c[0]) for c in provider.calls] == [200, 50]
    _, start, end = provider.calls[0]
    assert start == datetime(2026, 9, 18, 0, 0, tzinfo=ET)  # midnight ET of the first session
    assert end == datetime(2026, 10, 15, 20, 0, tzinfo=UTC)  # as-of close
    assert build.inputs["daily_bars"]["sessions"] == ["2026-09-18", "2026-10-15"]
    assert build.kind == "development"
    assert "survivorship-biased" in build.warning


def test_discover_refuses_an_unfinished_session() -> None:
    cal = MarketCalendar()
    with pytest.raises(ValueError, match="not a completed session"):
        discover(
            FakeAssets([]),
            directory(),
            FakeDaily(cal, {}),  # type: ignore[arg-type]
            cal,
            UniverseRules(),
            as_of=date(2026, 10, 16),
            clock=FixedClock(datetime(2026, 10, 16, 14, 30, tzinfo=UTC)),
        )


# --- Alpaca asset master ------------------------------------------------------------------


def test_asset_client_is_paper_only_and_validates_shape() -> None:
    with pytest.raises(ValueError):
        AlpacaAssets("PKUNITTESTKEY0000001", "s", "https://example.com")

    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[asset("AAPL")])

    http = httpx.Client(base_url=PAPER_BASE_URL, transport=httpx.MockTransport(handler))
    client = AlpacaAssets("PKUNITTESTKEY0000001", "s", PAPER_BASE_URL, client=http)
    assert client.list_assets()[0]["symbol"] == "AAPL"
    assert seen[0].url.path == "/v2/assets"
    assert dict(seen[0].url.params) == {"status": "active", "asset_class": "us_equity"}

    bad = httpx.Client(
        base_url=PAPER_BASE_URL,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1})),
    )
    with pytest.raises(MarketDataError, match="shape"):
        AlpacaAssets("PKUNITTESTKEY0000001", "s", PAPER_BASE_URL, client=bad).list_assets()


def test_default_scope_is_us_listed_equities_with_adrs() -> None:
    rules = UniverseRules()
    assert rules.exclude_adr is False
    d = rules.as_dict()
    assert d["security_scope"].startswith("US-listed liquid equities, ADRs included")
    # Still excluded regardless of the ADR switch:
    for name, reason in [
        ("iPath Series B S&P 500 VIX Short-Term Futures ETN", "etn"),
        ("Saba Capital Income & Opportunities Fund SBI", "fund"),
        ("Gorilla Technology Group Inc. - Warrant", "warrant"),
        ("BOA Acquisition Corp. II - Rights", "right"),
        ("Highview Merger Corp. - Units", "unit"),
        ("Gladstone Commercial Corporation - 6.625% Series E Preferred Stock", "preferred"),
    ]:
        assert name_exclusion(name, rules.exclude_adr) == reason
    assert name_exclusion("Banco De Chile ADS", rules.exclude_adr) is None
