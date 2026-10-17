"""Backtest configuration. Every parameter is explicit, and the whole config is content-hashed
(`config_hash`) and stored in `config_snapshots`, so each run names exactly what it used."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.backtest.fees import schedule_dict
from app.db.repositories import canonical_hash
from app.domain.market import Adjustment, Feed
from app.risk.sizing import RiskConfig
from app.strategies.config import OrbConfig


class CostScenario(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    entry_slippage_bps: float = Field(ge=0)
    exit_slippage_bps: float = Field(ge=0)
    stop_slippage_bps: float = Field(ge=0)
    spread_multiplier: float = Field(ge=0)  # x half-spread actually paid
    fallback_spread_pct: float = Field(gt=0)  # exit spread when no exit quote exists


DEFAULT_COST_SCENARIOS: tuple[CostScenario, ...] = (
    CostScenario(
        name="optimistic",
        entry_slippage_bps=2,
        exit_slippage_bps=2,
        stop_slippage_bps=5,
        spread_multiplier=0.5,
        fallback_spread_pct=0.003,
    ),
    CostScenario(
        name="baseline",
        entry_slippage_bps=5,
        exit_slippage_bps=5,
        stop_slippage_bps=10,
        spread_multiplier=1.0,
        fallback_spread_pct=0.003,
    ),
    CostScenario(
        name="conservative",
        entry_slippage_bps=10,
        exit_slippage_bps=10,
        stop_slippage_bps=25,
        spread_multiplier=1.5,
        fallback_spread_pct=0.0045,
    ),
)
BASELINE = "baseline"


class BacktestConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy: Literal["orb_v1"] = "orb_v1"
    orb: OrbConfig = OrbConfig()
    risk: RiskConfig = RiskConfig()
    cost_scenarios: tuple[CostScenario, ...] = DEFAULT_COST_SCENARIOS
    provider: str = "alpaca"
    feed: Feed = Feed.SIP
    timeframe_minutes: int = 5
    adjustment: Adjustment = Adjustment.SPLIT

    @model_validator(mode="after")
    def _scenarios(self) -> "BacktestConfig":
        names = [c.name for c in self.cost_scenarios]
        if len(set(names)) != len(names):
            raise ValueError("cost scenario names must be unique")
        # Cost sensitivity is mandatory (M3 decision 3).
        if not {"optimistic", BASELINE, "conservative"} <= set(names):
            raise ValueError("optimistic, baseline and conservative scenarios are required")
        return self

    def scenario(self, name: str) -> CostScenario:
        return next(c for c in self.cost_scenarios if c.name == name)

    def snapshot(self) -> dict[str, Any]:
        """What gets hashed: the full config plus the fee schedule it is evaluated with."""
        return {"config": self.model_dump(mode="json"), "fee_schedule": schedule_dict()}

    @property
    def config_hash(self) -> str:
        return canonical_hash(self.snapshot())
