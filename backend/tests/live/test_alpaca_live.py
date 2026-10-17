"""Live Alpaca market-data checks. They need real (paper) credentials in the root .env and are
skipped, with a stated reason, when those are absent. Run: pytest -m alpaca
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import httpx
import pytest

from app.config.settings import get_settings
from app.core.calendar import ET, MarketCalendar, SessionPhase
from app.domain.market import Adjustment, Feed
from app.market_data.alpaca import DATA_BASE_URL, AlpacaAssets, AlpacaMarketData
from app.market_data.freshness import FreshnessPolicy, FreshnessState, assess_freshness
from app.market_data.provider import DataEntitlementError

pytestmark = pytest.mark.alpaca

# A past, ordinary trading day (Thursday). Regular open 09:30 ET = 13:30 UTC.
DAY_OPEN = datetime(2026, 10, 15, 13, 30, tzinfo=UTC)
DAY_CLOSE = datetime(2026, 10, 15, 20, 0, tzinfo=UTC)


def _creds() -> tuple[str, str]:
    s = get_settings()
    if not s.market_data_configured:
        pytest.skip("Alpaca credentials not set in root .env (ALPACA_API_KEY_ID/SECRET)")
    assert s.alpaca_api_key_id and s.alpaca_api_secret_key
    return s.alpaca_api_key_id.get_secret_value(), s.alpaca_api_secret_key.get_secret_value()


@pytest.fixture(scope="module")
def alpaca() -> AlpacaMarketData:
    key, secret = _creds()
    return AlpacaMarketData(key, secret, get_settings().alpaca_data_plan)


def test_bar_timestamp_is_bar_start(alpaca: AlpacaMarketData) -> None:
    """Empirically settle the semantics the docs leave open: if `t` is the bar start, the
    5-minute bar at 13:30 aggregates the 1-minute bars 13:30..13:34."""
    end = DAY_OPEN + timedelta(minutes=10)
    five = alpaca.get_bars(["AAPL"], 5, DAY_OPEN, end, Feed.SIP, Adjustment.RAW).bars["AAPL"]
    one = alpaca.get_bars(
        ["AAPL"], 1, DAY_OPEN - timedelta(minutes=1), end, Feed.SIP, Adjustment.RAW
    ).bars["AAPL"]
    b5 = next(b for b in five if b.start == DAY_OPEN)
    start_labeled = [b for b in one if DAY_OPEN <= b.start < DAY_OPEN + timedelta(minutes=5)]
    end_labeled = [b for b in one if DAY_OPEN < b.start <= DAY_OPEN + timedelta(minutes=5)]
    assert sum(b.volume for b in start_labeled) == b5.volume
    assert sum(b.volume for b in end_labeled) != b5.volume
    assert b5.high == max(b.high for b in start_labeled)
    assert b5.open == start_labeled[0].open


def test_daily_bars_are_labelled_midnight_et_on_sessions(alpaca: AlpacaMarketData) -> None:
    cal = MarketCalendar()
    sessions = cal.sessions_ending(DAY_OPEN.date(), 10)
    start = datetime.combine(sessions[0], datetime.min.time(), tzinfo=ET)
    batch = alpaca.get_daily_bars(["AAPL", "MSFT"], start, DAY_CLOSE, Feed.SIP)
    assert batch.rejected == []  # every label was exactly midnight ET
    for sym in ("AAPL", "MSFT"):
        assert [b.session for b in batch.bars[sym]] == sessions


def test_full_regular_session_has_every_5min_bar(alpaca: AlpacaMarketData) -> None:
    # Alpaca itself returns 79 bars here (its `end` is inclusive, so the 20:00 post-close bar
    # comes back); the adapter enforces half-open [start, end).
    bars = alpaca.get_bars(["AAPL"], 5, DAY_OPEN, DAY_CLOSE, Feed.SIP).bars["AAPL"]
    assert len(bars) == 78
    assert bars[0].start == DAY_OPEN and bars[-1].start == DAY_CLOSE - timedelta(minutes=5)


def test_iex_latest_bar_available(alpaca: AlpacaMarketData) -> None:
    batch = alpaca.get_latest_bars(["AAPL", "MSFT"], Feed.IEX)
    assert set(batch.bars) == {"AAPL", "MSFT"}
    assert batch.provenance.feed is Feed.IEX


def test_iex_latest_bar_is_completed_and_fresh_during_session(alpaca: AlpacaMarketData) -> None:
    """The latest-bar endpoint returns the last *completed* minute (never the one in
    progress), so during the session it must be fresh under the freshness policy."""
    now = datetime.now(UTC)
    if MarketCalendar().phase(now) is not SessionPhase.OPEN:
        pytest.skip("needs the regular session to be open")
    batch = alpaca.get_latest_bars(["AAPL", "MSFT", "SPY"], Feed.IEX)
    for sym, (bar,) in batch.bars.items():
        assert bar.end <= batch.provenance.received_at, f"{sym} bar not finished"
        f = assess_freshness(bar, batch.provenance.received_at, FreshnessPolicy())
        assert f.state is FreshnessState.FRESH, (sym, f)


def test_recent_sip_is_403_on_basic_plan_when_end_is_explicit() -> None:
    """Our entitlement guard mirrors real behaviour: Alpaca refuses (403) an explicit end
    inside the last 15 minutes. (Without `end` it silently truncates instead, which is why the
    adapter always sends one.)"""
    key, secret = _creds()
    if get_settings().alpaca_data_plan != "basic":
        pytest.skip("only the basic plan restricts recent SIP")
    now = datetime.now(UTC)
    params = {
        "symbols": "AAPL",
        "timeframe": "1Min",
        "start": (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        "end": (now - timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "feed": "sip",
    }
    r = httpx.get(
        f"{DATA_BASE_URL}/v2/stocks/bars",
        params=params,
        headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
        timeout=30,
    )
    assert r.status_code == 403
    assert "recent SIP" in r.json()["message"]


def test_historical_quotes_have_spreads(alpaca: AlpacaMarketData) -> None:
    t = DAY_OPEN + timedelta(minutes=10)
    batch = alpaca.get_quotes(["AAPL"], t, t + timedelta(seconds=5), Feed.SIP, max_records=200)
    spreads = [q.spread_pct for q in batch.quotes.get("AAPL", []) if q.spread_pct is not None]
    assert spreads, "expected two-sided SIP quotes for AAPL"
    assert 0 <= min(spreads) < 0.01


def test_historical_quotes_paginate_in_order_and_respect_cap(alpaca: AlpacaMarketData) -> None:
    """The M3 on-demand path: quotes around a signal time, across page boundaries."""
    t = DAY_OPEN + timedelta(minutes=5)
    window = timedelta(minutes=2)
    full = alpaca.get_quotes(["AAPL"], t, t + window, Feed.SIP, max_records=200_000)
    quotes = full.quotes["AAPL"]
    assert len(quotes) > 10_000, "window chosen to span more than one 10k page"
    assert not full.truncated
    assert all(a.ts <= b.ts for a, b in pairwise(quotes))
    assert all(t <= q.ts < t + window for q in quotes)

    cap = 10_500  # crosses the 10k page boundary, below the window's total
    assert len(quotes) > cap
    capped = alpaca.get_quotes(["AAPL"], t, t + window, Feed.SIP, max_records=cap)
    assert len(capped.quotes["AAPL"]) == cap and capped.truncated
    assert capped.quotes["AAPL"] == quotes[:cap]


def test_recent_sip_is_refused_before_any_request(alpaca: AlpacaMarketData) -> None:
    if alpaca.plan != "basic":
        pytest.skip("only the basic plan restricts recent SIP")
    now = datetime.now(UTC)
    with pytest.raises(DataEntitlementError):
        alpaca.get_quotes(["AAPL"], now - timedelta(minutes=5), now, Feed.SIP)


def test_asset_master_has_no_security_type_field() -> None:
    """Why ETF exclusion uses the listing directory: Alpaca's asset object cannot tell an ETF
    from a common stock. If this ever fails, Alpaca added such a field: revisit the rules."""
    key, secret = _creds()
    assets = AlpacaAssets(key, secret, get_settings().alpaca_base_url).list_assets()
    by_symbol = {a["symbol"]: a for a in assets}
    assert len(assets) > 5_000
    aapl, spy = by_symbol["AAPL"], by_symbol["SPY"]
    assert aapl["status"] == "active" and aapl["tradable"] is True
    assert aapl["exchange"] == "NASDAQ"
    assert set(spy) == set(aapl)  # same shape for the ETF and the stock
    assert not [k for k in spy if "etf" in k.lower() or "type" in k.lower()]


def test_quote_snapshot_logic_on_real_quotes(alpaca: AlpacaMarketData) -> None:
    """The QuoteCache window semantics on real data: the snapshot for T is the last two-sided
    quote at or before T, within the entry freshness limit."""
    from app.backtest.quotes import EPS, FIRST_PASS, last_valid

    t = datetime(2026, 1, 15, 15, 0, tzinfo=UTC)  # development period, 10:00 ET
    batch = alpaca.get_quotes(["AAPL", "MSFT"], t - FIRST_PASS, t + EPS, Feed.SIP, 5_000_000)
    assert not batch.truncated
    for sym in ("AAPL", "MSFT"):
        snap = last_valid(batch.quotes.get(sym, []), t, 15)
        assert snap is not None and t - timedelta(seconds=15) <= snap.ts <= t
        assert 0 < snap.ask - snap.bid < 0.01 * snap.ask
