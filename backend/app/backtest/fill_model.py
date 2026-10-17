"""Bar data of one symbol-session and the price path of a position through it.

The path depends only on bars and strategy rules (adjusted domain), never on cost
assumptions, so the same path is priced under every cost scenario (`backtest.costs`).
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from app.strategies.config import OrbConfig
from app.strategies.orb import (
    EntryPlan,
    Rejection,
    SessionRules,
    Trigger,
    entry_fill,
    manage_bar,
    open_position,
)

BAR = timedelta(minutes=5)


@dataclass
class SymbolDay:
    """All eligible bars of one symbol-session that had at least one trigger. Missing bars are
    simply absent; nothing here is filled."""

    symbol: str
    rank: int  # universe rank (dollar volume), used to order simultaneous signals
    session: date
    rules: SessionRules
    starts: list[datetime]
    o: list[float]
    h: list[float]
    low: list[float]
    c: list[float]
    v: list[int]
    atr: list[float | None]
    triggers: list[tuple[int, Trigger]] = field(default_factory=list)  # (row, trigger)

    def row_after(self, row: int) -> tuple[datetime | None, float | None]:
        nxt = row + 1
        return (self.starts[nxt], self.o[nxt]) if nxt < len(self.starts) else (None, None)

    def mark(self, at: datetime) -> float | None:
        """Close of the last bar that has ended by `at` (adjusted domain)."""
        best = None
        for i, s in enumerate(self.starts):
            if s + BAR <= at:
                best = self.c[i]
            else:
                break
        return best


@dataclass(frozen=True, slots=True)
class Path:
    entry_row: int
    entry_at: datetime
    entry_ref: float  # adjusted next-bar open
    exit_row: int
    exit_at: datetime  # start of the exit bar
    exit_reason: str  # stop | eod | forced_exit_fallback
    exit_ref: float  # adjusted, before costs
    release_at: datetime  # when the position slot frees up

    def held_bars(self) -> int:
        return self.exit_row - self.entry_row + 1


def simulate_path(
    day: SymbolDay, plan: EntryPlan, trig_row: int, cfg: OrbConfig
) -> Path | Rejection:
    nxt_start, nxt_open = day.row_after(trig_row)
    fill = entry_fill(plan, nxt_start, nxt_open)
    if isinstance(fill, Rejection):
        return fill
    entry_row = trig_row + 1
    pos = open_position(fill, plan.stop_adj)
    for i in range(entry_row, len(day.starts)):
        ex, pos = manage_bar(
            pos, day.starts[i], day.o[i], day.h[i], day.low[i], day.c[i], day.atr[i], day.rules, cfg
        )
        if ex is not None:
            at_open = ex.reason == "eod" or ex.ref_price == day.o[i]
            release = day.starts[i] if at_open else day.starts[i] + BAR
            return Path(
                entry_row,
                day.starts[entry_row],
                fill,
                i,
                ex.bar_start,
                ex.reason,
                ex.ref_price,
                release,
            )
    last = len(day.starts) - 1
    # No bar at or after the EOD exit time exists: exit at the last available close (flagged).
    return Path(
        entry_row,
        day.starts[entry_row],
        fill,
        last,
        day.starts[last],
        "forced_exit_fallback",
        day.c[last],
        day.starts[last] + BAR,
    )


def epoch(dt: datetime) -> float:
    return dt.astimezone(UTC).timestamp()
