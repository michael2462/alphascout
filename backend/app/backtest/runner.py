"""`OrbSymbolRunner`: the single driver of the ORB rules for one symbol.

It consumes completed bars in time order (refusing any bar that has not ended at `now`) and
emits triggers. The backtest feeds it stored bars; the M7 live runtime will feed it streamed
bars with the same call, so signal logic exists once.

Boundaries: state (opening range, slot-volume history, ATR) resets whenever the integrity
segment changes, so every lookback restarts from the boundary (fresh warm-up). Bars before an
identity start are never accepted.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.core.calendar import ET, MarketCalendar
from app.market_data.integrity import BOUNDARIES, SeriesBoundary, check_window, segment_start
from app.strategies.config import OrbConfig
from app.strategies.indicators import RollingATR, SlotVolumeHistory
from app.strategies.orb import SessionRules, Trigger, session_rules, trigger_reason


class LookaheadError(RuntimeError):
    """A bar was offered before it had completed."""


@dataclass
class BarEval:
    """What the runner concluded about one bar (kept for the signal ledger and path sims)."""

    start: datetime
    atr: float | None
    trigger: Trigger | None
    reason: str | None  # why the bar is not a trigger (None when it is)


class OrbSymbolRunner:
    def __init__(
        self,
        symbol: str,
        cfg: OrbConfig,
        calendar: MarketCalendar,
        boundaries: tuple[SeriesBoundary, ...] = BOUNDARIES,
    ) -> None:
        self.symbol, self.cfg, self.calendar = symbol, cfg, calendar
        self.boundaries = boundaries
        self._atr = RollingATR(cfg.atr_period)
        self._slots = SlotVolumeHistory()
        self._segment: date | None = None
        self._session: date | None = None
        self._rules: SessionRules | None = None
        self._window: list[date] = []
        self._warm = False
        self._orh: float | None = None
        self._orl: float | None = None
        self._last_start: datetime | None = None

    @property
    def rules(self) -> SessionRules | None:
        return self._rules

    def on_bar(
        self,
        start: datetime,
        o: float,
        h: float,
        low: float,
        c: float,
        volume: int,
        now: datetime,
        timeframe_minutes: int = 5,
    ) -> BarEval:
        end = start + timedelta(minutes=timeframe_minutes)
        if end > now:
            raise LookaheadError(f"{self.symbol} bar {start.isoformat()} not complete at {now}")
        if self._last_start is not None and start <= self._last_start:
            raise ValueError(f"{self.symbol}: bars must arrive in strictly increasing order")
        self._last_start = start

        session = start.astimezone(ET).date()
        if session != self._session:
            self._new_session(session)
        if self._rules is None:  # ineligible history: never evaluated
            return BarEval(start, None, None, "ineligible")

        atr = self._atr.update(start, h, low, c)
        if atr is not None:
            first, last = self._atr.window_starts  # type: ignore[misc]
            check_window(self.symbol, first, last, self.boundaries)

        if start == self._rules.open_utc:
            self._orh, self._orl = h, low

        slot = start.astimezone(ET).strftime("%H:%M")
        slot_median: float | None = None
        if self._warm:
            m, n = self._slots.median(slot, self._window)
            slot_median = m if n >= self.cfg.min_slot_observations else None
        reason = trigger_reason(
            start, end, o, c, volume, self._orh, slot_median, self._rules, self.cfg
        )
        trigger = None
        if reason is None:
            assert self._orh is not None and self._orl is not None and slot_median is not None
            trigger = Trigger(
                symbol=self.symbol,
                session=session,
                bar_start=start,
                decision_at=end,
                open=o,
                close=c,
                volume=volume,
                orh=self._orh,
                orl=self._orl,
                breakout_ratio=c / self._orh - 1,
                slot_median=slot_median,
                volume_ratio=volume / slot_median,
            )
        # Today's volume only ever feeds *later* sessions' baselines.
        self._slots.add(slot, session, volume)
        return BarEval(start, atr, trigger, reason)

    def _new_session(self, session: date) -> None:
        self._session = session
        self._orh = self._orl = None
        seg = segment_start(self.symbol, session, self.boundaries)
        if seg is None:
            self._rules = None
            return
        if seg != self._segment:
            # New integrity segment: nothing from before it may be used (fresh warm-up).
            self._segment = seg
            self._atr.reset()
            self._slots.reset()
        times = self.calendar.session(session)
        if times is None:
            raise ValueError(f"{self.symbol}: bar on non-session day {session}")
        self._rules = session_rules(times, self.cfg)
        prev = self.calendar.previous_session(session)
        self._window = self.calendar.sessions_ending(prev, self.cfg.volume_lookback_sessions)
        self._warm = self._window[0] >= seg
        if self._warm:
            first = self.calendar.session(self._window[0])
            assert first is not None
            check_window(self.symbol, first.open_utc, times.open_utc, self.boundaries)
