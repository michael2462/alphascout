"""Stocks in Play selection (`orb-sip-v1`): a pre-signal gate shared by backtest and runtime.

At 09:35 ET, from the 09:30 bar alone, each universe member gets an opening relative volume:
    rvol = volume(09:30 bar) / mean(volume(09:30 bar) over the prior `lookback_sessions`)
within the same integrity segment, requiring `min_present` of those sessions. The `top_n`
symbols by rvol among those with rvol > `min_rvol` are PASS for the session; every other
symbol is REJECT. Nothing else about the strategy changes (see docs/STOCKS_IN_PLAY_PLAN.md).

Feasibility note: the 09:30 SIP bar is visible 15 minutes late on the Alpaca Basic plan, so a
09:35 decision is not executable live on that feed. This module is retrospective research
until real-time SIP is available; see `DECISION_ET` and the plan.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.strategies.research_gate import PASS, REJECT

DECISION_ET = time(9, 35)


class SelectionConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = "orb-sip-v1"
    method: Literal["open_rvol_1bar", "open_rvol_2bar"] = "open_rvol_1bar"
    lookback_sessions: int = Field(default=14, ge=5)
    min_present: int = Field(default=10, ge=3)
    top_n: int = Field(default=20, ge=1)
    min_rvol: float = Field(default=1.0, ge=0)

    def snapshot(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @property
    def config_hash(self) -> str:
        # Same canonical form as app.db.repositories.canonical_hash; strategy code stays free
        # of database imports (architecture rule).
        blob = json.dumps(self.snapshot(), sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SelectionRow:
    symbol: str
    session: date
    open_volume: float | None  # today's ranking-window volume (None: bar missing)
    lookback_mean: float | None  # None: fewer than min_present prior sessions in segment
    rvol: float | None
    dollar_volume_20d: float | None  # for the liquidity-matched control
    rank: int | None  # 1 = most in play among eligible symbols that day
    selected: bool
    max_source_ts: datetime  # the 09:35 ET decision instant (bar end)

    @property
    def gate(self) -> str:
        return PASS if self.selected else REJECT


def rank_in_play(rvols: dict[str, float | None], cfg: SelectionConfig) -> dict[str, int | None]:
    """Deterministic ranking: eligible = rvol known and > min_rvol; ties broken by symbol."""
    eligible = sorted(
        ((r, s) for s, r in rvols.items() if r is not None and r > cfg.min_rvol),
        key=lambda x: (-x[0], x[1]),
    )
    ranks: dict[str, int | None] = {s: None for s in rvols}
    for i, (_, s) in enumerate(eligible, start=1):
        ranks[s] = i
    return ranks


def select_in_play(rvols: dict[str, float | None], cfg: SelectionConfig) -> set[str]:
    ranks = rank_in_play(rvols, cfg)
    return {s for s, r in ranks.items() if r is not None and r <= cfg.top_n}
