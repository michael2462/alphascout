"""ORB v1 rules, sizing and limits (pure functions)."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.risk.sizing import RiskConfig, size_position
from app.strategies.config import OrbConfig
from app.strategies.orb import (
    EntryPlan,
    QuoteView,
    Rejection,
    Trigger,
    adjustment_factor,
    entry_fill,
    manage_bar,
    open_position,
    plan_entry,
    session_rules,
    trigger_reason,
)
from tests.m3_fixtures import CAL

CFG = OrbConfig()
DAY = date(2025, 3, 12)  # regular session, EDT
RULES = session_rules(CAL.session(DAY), CFG)  # type: ignore[arg-type]
OPEN = RULES.open_utc  # 13:30 UTC
M5 = timedelta(minutes=5)


def at(minutes_after_open: int) -> datetime:
    return OPEN + timedelta(minutes=minutes_after_open)


def test_session_rules_follow_the_live_schedule() -> None:
    assert RULES.first_signal_close == datetime(2025, 3, 12, 13, 40, tzinfo=UTC)
    assert RULES.entry_cutoff == datetime(2025, 3, 12, 19, 30, tzinfo=UTC)  # 15:30 ET
    assert RULES.eod_exit == datetime(2025, 3, 12, 19, 45, tzinfo=UTC)  # 15:45 ET
    early = session_rules(CAL.session(date(2025, 11, 28)), CFG)  # type: ignore[arg-type]
    assert early.entry_cutoff.astimezone(UTC).hour == 17  # 12:30 ET
    assert early.eod_exit == datetime(2025, 11, 28, 17, 45, tzinfo=UTC)  # 12:45 ET


@pytest.mark.parametrize(
    "start_min, o, c, vol, orh, median, reason",
    [
        (5, 100.0, 101.5, 5000, 101.0, 1000.0, None),  # 09:35 bar closes 09:40: first signal
        (0, 100.0, 101.5, 5000, 101.0, 1000.0, "outside_signal_window"),  # 09:30 bar
        (355, 100.0, 101.5, 5000, 101.0, 1000.0, "outside_signal_window"),  # closes 15:30
        (350, 100.0, 101.5, 5000, 101.0, 1000.0, None),  # closes 15:25
        (10, 100.0, 101.05, 5000, 101.0, 1000.0, "no_breakout"),  # needs > ORH * 1.0005
        (10, 101.6, 101.5, 5000, 101.0, 1000.0, "not_up_bar"),
        (10, 100.0, 101.5, 5000, 101.0, None, "insufficient_slot_history"),
        (10, 100.0, 101.5, 1499, 101.0, 1000.0, "low_volume"),  # < 1.5 x median
        (10, 100.0, 101.5, 1500, 101.0, 1000.0, None),
        (10, 100.0, 101.5, 5000, None, 1000.0, "no_opening_range"),
    ],
)
def test_trigger_conditions(
    start_min: int,
    o: float,
    c: float,
    vol: int,
    orh: float | None,
    median: float | None,
    reason: str | None,
) -> None:
    s = at(start_min)
    assert trigger_reason(s, s + M5, o, c, vol, orh, median, RULES, CFG) == reason


def trig(close: float = 101.5, orl: float = 99.0, volume: int = 5000) -> Trigger:
    return Trigger(
        "XYZ",
        DAY,
        at(30),
        at(35),
        100.0,
        close,
        volume,
        101.0,
        orl,
        close / 101.0 - 1,
        1000.0,
        volume / 1000.0,
    )


def q(bid: float, ask: float, age_s: float = 0.5) -> QuoteView:
    return QuoteView(at(35) - timedelta(seconds=age_s), bid, ask)


def test_entry_quote_freshness_is_15_seconds() -> None:
    assert isinstance(plan_entry(trig(), q(101.49, 101.51, age_s=15.0), CFG), EntryPlan)
    assert plan_entry(trig(), q(101.49, 101.51, age_s=15.001), CFG) == Rejection(
        "stale_entry_quote"
    )
    assert plan_entry(trig(), None, CFG) == Rejection("no_entry_quote")
    with pytest.raises(ValueError, match="lookahead"):
        plan_entry(trig(), q(101.49, 101.51, age_s=-0.001), CFG)


def test_spread_and_stop_distance_checks() -> None:
    wide = plan_entry(trig(), q(101.2, 101.6), CFG)  # 0.39% > 0.30%
    assert isinstance(wide, Rejection) and wide.reason == "spread_too_wide"
    tight = plan_entry(trig(orl=101.4), q(101.49, 101.51), CFG)  # stop 101.39: 0.12%
    assert isinstance(tight, Rejection) and tight.reason == "stop_too_tight"
    far = plan_entry(trig(orl=97.0), q(101.49, 101.51), CFG)  # 4.4%
    assert isinstance(far, Rejection) and far.reason == "stop_too_wide"
    ok = plan_entry(trig(), q(101.49, 101.51), CFG)
    assert isinstance(ok, EntryPlan)
    assert ok.stop_raw == pytest.approx(98.99) and ok.est_entry_raw == 101.51
    assert ok.limit_adj == pytest.approx(101.51 * 1.001)
    assert ok.risk_per_share_raw == pytest.approx(101.51 - 98.99)


def test_split_adjusted_bars_are_executed_in_raw_prices() -> None:
    # Pre-split day of a 10:1 split: stored bars are raw / 10, the quote is the real price.
    t = Trigger(
        "XYZ", DAY, at(30), at(35), 10.0, 10.15, 50_000, 10.1, 9.9, 10.15 / 10.1 - 1, 10_000.0, 5.0
    )
    plan = plan_entry(t, q(101.49, 101.51), CFG)
    assert isinstance(plan, EntryPlan) and plan.factor == pytest.approx(0.1)
    assert plan.stop_raw == pytest.approx(98.99)  # raw ORL 99.00 - $0.01
    assert plan.stop_adj == pytest.approx(9.899)
    assert plan.limit_adj == pytest.approx(101.51 * 1.001 * 0.1)
    assert adjustment_factor(10.15, 101.5) == pytest.approx(0.1)
    assert adjustment_factor(10.15, 1015.0) == pytest.approx(0.01)  # 100:1 is a split ratio
    assert adjustment_factor(10.15, 45.0) is None  # not a split ratio: fail closed
    mismatch = plan_entry(t, q(44.99, 45.01), CFG)
    assert isinstance(mismatch, Rejection) and mismatch.reason == "adjustment_mismatch"


def test_entry_fill_at_next_open_within_limit() -> None:
    plan = plan_entry(trig(), q(101.49, 101.51), CFG)
    assert isinstance(plan, EntryPlan)
    assert entry_fill(plan, at(35), 101.55) == 101.55
    assert entry_fill(plan, at(35), 101.70) == Rejection(
        "limit_not_filled", f"open 101.7 > limit {plan.limit_adj:.4f}"
    )
    assert entry_fill(plan, None, None) == Rejection("next_bar_missing")
    assert entry_fill(plan, at(40), 101.5) == Rejection("next_bar_missing")  # gap: not next


def test_position_management_order_is_conservative() -> None:
    pos = open_position(entry_ref=100.0, stop=99.0)  # R = 1.0
    # A bar that reaches +1R and also touches the stop: the stop wins.
    ex, _ = manage_bar(pos, at(60), 100.0, 101.2, 98.9, 101.0, 0.3, RULES, CFG)
    assert ex is not None and ex.reason == "stop" and ex.ref_price == 99.0
    # A gap below the stop fills at the open, not at the stop.
    ex, _ = manage_bar(pos, at(60), 98.5, 98.8, 98.2, 98.6, 0.3, RULES, CFG)
    assert ex is not None and ex.ref_price == 98.5
    # +1R arms breakeven, then the ATR trail takes over from the highest close.
    _, p1 = manage_bar(pos, at(60), 100.2, 101.0, 100.1, 100.8, 0.3, RULES, CFG)
    assert p1.breakeven_armed and p1.stop == pytest.approx(100.5)  # max(BE 100, 100.8-0.3)
    _, p2 = manage_bar(p1, at(65), 100.8, 100.9, 100.6, 100.7, 0.9, RULES, CFG)
    assert p2.stop == pytest.approx(100.5)  # never lowered
    _, p3 = manage_bar(p2, at(70), 100.7, 101.8, 100.7, 101.6, 0.3, RULES, CFG)
    assert p3.stop == pytest.approx(101.3)
    # Forced exit at the 15:45 bar open (reported as a stop if it opens below the stop).
    ex, _ = manage_bar(p3, RULES.eod_exit, 101.9, 102.0, 101.8, 101.9, 0.3, RULES, CFG)
    assert ex is not None and (ex.reason, ex.ref_price) == ("eod", 101.9)
    ex, _ = manage_bar(p3, RULES.eod_exit, 101.0, 101.1, 100.9, 101.0, 0.3, RULES, CFG)
    assert ex is not None and (ex.reason, ex.ref_price) == ("stop", 101.0)


def test_trailing_needs_an_atr_and_breakeven_first() -> None:
    pos = open_position(entry_ref=100.0, stop=99.0)
    _, p = manage_bar(pos, at(60), 100.0, 100.9, 99.8, 100.9, 0.1, RULES, CFG)
    assert not p.breakeven_armed and p.stop == 99.0  # below +1R: untouched
    _, p = manage_bar(pos, at(60), 100.0, 101.0, 99.8, 100.9, None, RULES, CFG)
    assert p.breakeven_armed and p.stop == 100.0  # no ATR yet: breakeven only


RISK = RiskConfig()


@pytest.mark.parametrize(
    "equity, rps, entry, vol, cash, expected",
    [
        (3000.0, 1.0, 50.0, 1e6, None, 7),  # floor(7.5 / 1.0)
        (3000.0, 0.05, 50.0, 1e6, None, 30),  # slot cap: 1500 / 50
        (3000.0, 0.05, 50.0, 1500, None, 15),  # 1% of signal-bar volume
        (3000.0, 0.05, 50.0, 1e6, 600.0, 12),  # settled cash
        (3000.0, 9.0, 900.0, 1e6, None, 0),  # cannot risk $7.50 on one share
    ],
)
def test_sizing_caps(
    equity: float, rps: float, entry: float, vol: float, cash: float | None, expected: int
) -> None:
    assert size_position(equity, rps, entry, vol, cash, RISK) == expected
