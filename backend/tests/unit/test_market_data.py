"""Market data: domain validation, Alpaca adapter (mocked HTTP), quality, freshness, storage."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.domain.market import Adjustment, Bar, Feed, Quote
from app.market_data.alpaca import DATA_BASE_URL, AlpacaMarketData, parse_ts
from app.market_data.freshness import FreshnessPolicy, FreshnessState, assess_freshness
from app.market_data.parquet_store import ParquetBarStore, SeriesKey
from app.market_data.provider import AuthenticationError, DataEntitlementError, MarketDataError
from app.market_data.quality import assess, expected_starts, regular_session_only

NOW = datetime(2026, 10, 16, 18, 0, tzinfo=UTC)
KEY = "PKUNITTESTKEY0000001"
SECRET = "unit-test-secret"


def bar(sym: str = "AAPL", start: datetime | None = None, tf: int = 5, **kw: Any) -> Bar:
    base: dict[str, Any] = dict(open=10.0, high=10.5, low=9.8, close=10.2, volume=1000)
    base.update(kw)
    return Bar(
        symbol=sym,
        start=start or datetime(2026, 10, 15, 13, 30, tzinfo=UTC),
        timeframe_minutes=tf,
        **base,
    )


# --- domain -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"high": 9.0},  # high below open
        {"low": 10.4},  # low above open/close
        {"open": float("nan")},
        {"close": 0.0},
        {"volume": -1},
    ],
)
def test_invalid_bars_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        bar(**bad)


def test_bar_end_and_utc() -> None:
    b = bar(
        start=datetime(
            2026, 10, 15, 9, 30, tzinfo=__import__("zoneinfo").ZoneInfo("America/New_York")
        )
    )
    assert b.start == datetime(2026, 10, 15, 13, 30, tzinfo=UTC)
    assert b.end == datetime(2026, 10, 15, 13, 35, tzinfo=UTC)


def test_quote_spread_fail_closed() -> None:
    q = Quote(symbol="X", ts=NOW, bid=19.99, ask=20.01, bid_size=1, ask_size=1)
    assert q.spread_pct == pytest.approx(0.02 / 20.0)
    crossed = Quote(symbol="X", ts=NOW, bid=20.02, ask=20.01, bid_size=1, ask_size=1)
    one_sided = Quote(symbol="X", ts=NOW, bid=0, ask=20.01, bid_size=0, ask_size=1)
    assert crossed.spread_pct is None and one_sided.spread_pct is None


def test_parse_nanosecond_timestamps() -> None:
    assert parse_ts("2026-10-15T13:30:00Z") == datetime(2026, 10, 15, 13, 30, tzinfo=UTC)
    assert parse_ts("2026-10-15T13:30:00.123456789Z") == datetime(
        2026, 10, 15, 13, 30, 0, 123456, tzinfo=UTC
    )
    assert parse_ts("2026-10-15T09:30:00.5-04:00") == datetime(
        2026, 10, 15, 13, 30, 0, 500000, tzinfo=UTC
    )


# --- Alpaca adapter -------------------------------------------------------------------------


class FakeAlpaca:
    """Mock transport recording requests; responses are queued per path."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.responses: dict[str, list[httpx.Response]] = {}

    def queue(self, path: str, *responses: httpx.Response) -> None:
        self.responses.setdefault(path, []).extend(responses)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses[request.url.path].pop(0)

    def client(self) -> AlpacaMarketData:
        http = httpx.Client(base_url=DATA_BASE_URL, transport=httpx.MockTransport(self.handler))
        return AlpacaMarketData(
            KEY, SECRET, client=http, clock=FixedClock(NOW), sleep=lambda _s: None
        )


def ok(body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=body)


def raw_bar(
    t: str, o: float = 10, h: float = 11, low: float = 9, c: float = 10.5, v: int = 100
) -> dict[str, Any]:
    return {"t": t, "o": o, "h": h, "l": low, "c": c, "v": v, "n": 5, "vw": 10.2}


def test_bars_pagination_params_and_headers() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        ok({"bars": {"AAPL": [raw_bar("2026-10-15T13:30:00Z")]}, "next_page_token": "p2"}),
        ok(
            {
                "bars": {
                    "AAPL": [raw_bar("2026-10-15T13:35:00Z")],
                    "MSFT": [raw_bar("2026-10-15T13:30:00Z")],
                },
                "next_page_token": None,
            }
        ),
    )
    batch = fake.client().get_bars(
        ["msft", "AAPL"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.SIP
    )
    assert [b.start.minute for b in batch.bars["AAPL"]] == [30, 35]
    assert len(batch.bars["MSFT"]) == 1
    assert batch.count() == 3
    assert batch.provenance.feed is Feed.SIP and batch.provenance.received_at == NOW

    first, second = fake.requests
    q = dict(first.url.params)
    assert q["symbols"] == "AAPL,MSFT"
    assert q["timeframe"] == "5Min" and q["feed"] == "sip" and q["adjustment"] == "split"
    assert q["limit"] == "10000" and q["sort"] == "asc"
    assert q["start"].endswith("Z")
    assert "page_token" not in q and second.url.params["page_token"] == "p2"
    assert first.headers["APCA-API-KEY-ID"] == KEY


def test_malformed_bars_are_rejected_not_kept() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        ok(
            {
                "bars": {
                    "X": [
                        raw_bar("2026-10-15T13:30:00Z"),
                        raw_bar("2026-10-15T13:35:00Z", h=1),  # high < low
                        {"t": "2026-10-15T13:40:00Z", "o": 1},  # missing fields
                    ]
                },
                "next_page_token": None,
            }
        ),
    )
    batch = fake.client().get_bars(
        ["X"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.SIP
    )
    assert len(batch.bars["X"]) == 1
    assert len(batch.rejected) == 2


def test_rate_limit_and_server_errors_are_retried() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        httpx.Response(429, headers={"Retry-After": "1"}),
        httpx.Response(503),
        ok({"bars": {}, "next_page_token": None}),
    )
    batch = fake.client().get_bars(
        ["X"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.IEX
    )
    assert batch.count() == 0 and len(fake.requests) == 3


def test_retries_are_bounded() -> None:
    fake = FakeAlpaca()
    fake.queue("/v2/stocks/bars", *[httpx.Response(500) for _ in range(10)])
    with pytest.raises(MarketDataError, match="500"):
        fake.client().get_bars(["X"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.IEX)
    assert len(fake.requests) == 6  # 1 + max_retries(5)


def test_auth_failure_and_missing_credentials() -> None:
    fake = FakeAlpaca()
    fake.queue("/v2/stocks/bars", httpx.Response(403, json={"message": "forbidden"}))
    with pytest.raises(AuthenticationError):
        fake.client().get_bars(["X"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.IEX)
    with pytest.raises(AuthenticationError):
        AlpacaMarketData("", "")


def test_basic_plan_blocks_recent_sip_instead_of_degrading() -> None:
    client = FakeAlpaca().client()
    with pytest.raises(DataEntitlementError):
        client.get_bars(["X"], 5, NOW - timedelta(hours=1), NOW - timedelta(minutes=5), Feed.SIP)
    with pytest.raises(DataEntitlementError):
        client.get_latest_bars(["X"], Feed.SIP)


def test_recent_iex_allowed_on_basic_plan() -> None:
    fake = FakeAlpaca()
    fake.queue("/v2/stocks/bars/latest", ok({"bars": {"AAPL": raw_bar("2026-10-16T17:58:00Z")}}))
    batch = fake.client().get_latest_bars(["AAPL"], Feed.IEX)
    assert batch.bars["AAPL"][0].timeframe_minutes == 1
    assert fake.requests[0].url.params["feed"] == "iex"


def test_quotes_parse_and_reject() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/quotes",
        ok(
            {
                "quotes": {
                    "AAPL": [
                        {
                            "t": "2026-10-15T13:40:00.000123Z",
                            "bp": 20.0,
                            "ap": 20.02,
                            "bs": 3,
                            "as": 4,
                        },
                        {"t": "2026-10-15T13:40:01Z", "bp": -1, "ap": 20.02, "bs": 3, "as": 4},
                    ]
                },
                "next_page_token": None,
            }
        ),
    )
    batch = fake.client().get_quotes(
        ["AAPL"], NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.SIP
    )
    (q,) = batch.quotes["AAPL"]
    assert q.spread_pct == pytest.approx(0.02 / 20.01)
    assert len(batch.rejected) == 1


def test_secret_not_logged_on_retry(capsys: pytest.CaptureFixture[str]) -> None:
    from app.obs.logging import configure_logging

    configure_logging("DEBUG")
    fake = FakeAlpaca()
    fake.queue("/v2/stocks/bars", httpx.Response(500), ok({"bars": {}, "next_page_token": None}))
    fake.client().get_bars(["X"], 5, NOW - timedelta(days=2), NOW - timedelta(days=1), Feed.IEX)
    out = capsys.readouterr().out
    assert "market_data_retry" in out
    assert SECRET not in out and KEY not in out


# --- session filter / quality ---------------------------------------------------------------


@pytest.fixture(scope="module")
def cal() -> MarketCalendar:
    return MarketCalendar()


def test_regular_session_filter_handles_early_close(cal: MarketCalendar) -> None:
    day = date(2026, 11, 27)  # closes 13:00 ET = 18:00 UTC
    bars = [
        bar(start=datetime(2026, 11, 27, 14, 25, tzinfo=UTC)),  # 09:25 ET pre-market
        bar(start=datetime(2026, 11, 27, 14, 30, tzinfo=UTC)),  # 09:30 open
        bar(start=datetime(2026, 11, 27, 17, 55, tzinfo=UTC)),  # last regular bar
        bar(start=datetime(2026, 11, 27, 18, 0, tzinfo=UTC)),  # after early close
    ]
    kept = regular_session_only(bars, cal)
    assert [b.start.hour * 100 + b.start.minute for b in kept] == [1430, 1755]
    assert len(expected_starts(day, 5, cal)) == 42  # 3.5h / 5m
    assert len(expected_starts(date(2026, 10, 16), 5, cal)) == 78


def test_gaps_are_reported_not_filled(cal: MarketCalendar) -> None:
    day = date(2026, 10, 15)
    grid = expected_starts(day, 5, cal)
    bars = [bar(start=t) for t in grid if t not in (grid[3], grid[10])]
    bars.append(bar(start=grid[0]))  # duplicate
    rep = assess("AAPL", bars, 5, [day, date(2026, 10, 17)], cal)  # Saturday adds nothing
    assert rep.sessions == 1
    assert rep.expected_bars == 78
    assert rep.missing == [grid[3], grid[10]]
    assert rep.duplicates == 1
    assert rep.completeness == pytest.approx(76 / 78)


# --- freshness ------------------------------------------------------------------------------


def test_freshness_states() -> None:
    policy = FreshnessPolicy(grace=timedelta(seconds=90))
    b = bar(start=datetime(2026, 10, 16, 14, 0, tzinfo=UTC))  # ends 14:05
    assert assess_freshness(None, NOW, policy).state is FreshnessState.UNAVAILABLE
    at = datetime(2026, 10, 16, 14, 6, tzinfo=UTC)
    assert assess_freshness(b, at, policy).state is FreshnessState.FRESH
    late = datetime(2026, 10, 16, 14, 12, tzinfo=UTC)  # > 5m + 90s after end
    assert assess_freshness(b, late, policy).state is FreshnessState.STALE
    early = datetime(2026, 10, 16, 14, 3, tzinfo=UTC)  # bar not complete: never usable
    assert assess_freshness(b, early, policy).state is FreshnessState.STALE


# --- parquet store --------------------------------------------------------------------------


def key(sym: str = "AAPL") -> SeriesKey:
    return SeriesKey("alpaca", Feed.SIP, 5, Adjustment.SPLIT, sym)


def test_store_roundtrip_merge_and_dedupe(tmp_path: Path) -> None:
    store = ParquetBarStore(tmp_path)
    t0 = datetime(2025, 12, 31, 20, 55, tzinfo=UTC)
    first = [bar(start=t0, close=10.0), bar(start=datetime(2026, 1, 2, 14, 30, tzinfo=UTC))]
    store.write(key(), first, received_at=NOW - timedelta(days=1))
    # Re-fetch of t0 with a corrected close plus a new bar: newest version wins.
    store.write(
        key(),
        [bar(start=t0, close=10.3), bar(start=datetime(2026, 1, 2, 14, 35, tzinfo=UTC))],
        received_at=NOW,
    )

    files = sorted(p.name for p in key().directory(tmp_path).glob("*"))
    assert files == ["2025.parquet", "2026.parquet"]  # partitioned by year, no tmp left
    got = store.read(key(), datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    assert [b.start for b in got] == sorted({b.start for b in got})
    assert len(got) == 3
    assert got[0].close == 10.3
    assert got[0].start.tzinfo is not None

    # Idempotent: writing identical data again changes nothing.
    store.write(key(), got, received_at=NOW)
    assert (
        len(store.read(key(), datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)))
        == 3
    )


def test_store_range_is_half_open_and_empty_safe(tmp_path: Path) -> None:
    store = ParquetBarStore(tmp_path)
    assert store.read(key("MSFT"), NOW - timedelta(days=1), NOW) == []
    assert store.coverage() == []
    t = datetime(2026, 10, 15, 13, 30, tzinfo=UTC)
    store.write(key(), [bar(start=t), bar(start=t + timedelta(minutes=5))], received_at=NOW)
    assert len(store.read(key(), t, t + timedelta(minutes=5))) == 1
    (cov,) = store.coverage()
    assert (cov.symbol, cov.feed, cov.timeframe_minutes, cov.rows) == ("AAPL", "sip", 5, 2)
    assert cov.first_start == t


@pytest.mark.parametrize("bad", ["../etc", "aapl", "AAPL/..", "", "TOOLONGSYMBOL"])
def test_store_rejects_unsafe_symbols(bad: str) -> None:
    with pytest.raises(ValueError):
        key(bad)


def test_store_rejects_foreign_bars(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not belong"):
        ParquetBarStore(tmp_path).write(key("AAPL"), [bar(sym="MSFT")], received_at=NOW)


def test_fixture_json_shape_is_documented() -> None:
    # Guard against accidental drift of the documented response shape used in the mocks.
    assert json.loads(json.dumps(raw_bar("2026-10-15T13:30:00Z"))).keys() >= {
        "t",
        "o",
        "h",
        "l",
        "c",
        "v",
    }


# --- daily bars and quote caps ----------------------------------------------------------------


def test_daily_bars_are_labelled_by_et_session() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        ok(
            {
                "bars": {
                    "AAPL": [
                        raw_bar("2026-10-14T04:00:00Z", v=50_000_000),  # midnight EDT
                        raw_bar("2026-10-15T04:00:00Z", v=60_000_000),
                        raw_bar("2026-10-15T13:30:00Z"),  # not a daily label: rejected
                    ]
                },
                "next_page_token": None,
            }
        ),
    )
    start = datetime(2026, 10, 14, 4, 0, tzinfo=UTC)
    batch = fake.client().get_daily_bars(["AAPL"], start, NOW - timedelta(hours=20), Feed.SIP)
    assert [b.session for b in batch.bars["AAPL"]] == [date(2026, 10, 14), date(2026, 10, 15)]
    assert batch.bars["AAPL"][1].dollar_volume == 10.5 * 60_000_000
    assert len(batch.rejected) == 1 and "midnight ET" in batch.rejected[0].reason
    params = fake.requests[0].url.params
    assert params["timeframe"] == "1Day" and params["adjustment"] == "split"


def test_winter_daily_label_is_midnight_est() -> None:
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        ok({"bars": {"X": [raw_bar("2026-01-15T05:00:00Z")]}, "next_page_token": None}),
    )
    batch = fake.client().get_daily_bars(
        ["X"], datetime(2026, 1, 15, 5, tzinfo=UTC), datetime(2026, 1, 16, tzinfo=UTC), Feed.SIP
    )
    assert batch.bars["X"][0].session == date(2026, 1, 15)


def test_quotes_never_exceed_max_records() -> None:
    def q(i: int) -> dict[str, Any]:
        return {"t": f"2026-10-15T13:40:00.{i:06d}Z", "bp": 10, "ap": 10.01, "bs": 1, "as": 1}

    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/quotes",
        ok({"quotes": {"AAPL": [q(i) for i in range(3)]}, "next_page_token": "p2"}),
        ok({"quotes": {"AAPL": [q(i) for i in range(3, 6)]}, "next_page_token": "p3"}),
    )
    t = NOW - timedelta(days=1)
    batch = fake.client().get_quotes(["AAPL"], t, t + timedelta(seconds=5), Feed.SIP, max_records=4)
    assert len(batch.quotes["AAPL"]) == 4 and batch.truncated
    assert len(fake.requests) == 2  # stops without fetching page 3


def test_inclusive_provider_end_is_made_half_open() -> None:
    """Alpaca returns the bar starting exactly at `end` (verified live); callers must not."""
    end = datetime(2026, 10, 15, 20, 0, tzinfo=UTC)
    fake = FakeAlpaca()
    fake.queue(
        "/v2/stocks/bars",
        ok(
            {
                "bars": {
                    "AAPL": [raw_bar("2026-10-15T19:55:00Z"), raw_bar("2026-10-15T20:00:00Z")],
                    "MSFT": [raw_bar("2026-10-15T20:00:00Z")],
                },
                "next_page_token": None,
            }
        ),
    )
    batch = fake.client().get_bars(["AAPL", "MSFT"], 5, end - timedelta(hours=1), end, Feed.SIP)
    assert [b.start for b in batch.bars["AAPL"]] == [end - timedelta(minutes=5)]
    assert "MSFT" not in batch.bars
