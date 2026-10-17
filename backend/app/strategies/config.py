"""ORB v1 parameters, shared by the backtest and the future live runtime."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class OrbConfig(BaseModel):
    """ORB v1 (docs/TRADING_STRATEGY.md). Shared by the backtest and the future live runtime."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    breakout_buffer: float = Field(default=0.0005, ge=0)  # close > ORH * (1 + buffer)
    volume_multiplier: float = Field(default=1.5, gt=0)  # vs same-slot median
    volume_lookback_sessions: int = Field(default=20, ge=1)
    min_slot_observations: int = Field(default=15, ge=1)  # of the lookback sessions
    first_signal_close_minutes: int = Field(default=10, ge=10)  # 09:40 = open + 10m
    max_spread_pct: float = Field(default=0.003, gt=0)  # quoted spread / mid at decision
    entry_quote_max_age_s: int = Field(default=15, gt=0)
    exit_quote_max_age_s: int = Field(default=30, gt=0)
    entry_limit_offset: float = Field(default=0.001, ge=0)  # limit = ask * (1 + offset)
    stop_offset_usd: float = Field(default=0.01, ge=0)  # stop = ORL - offset
    min_stop_pct: float = Field(default=0.002, gt=0)
    max_stop_pct: float = Field(default=0.03, gt=0)
    breakeven_at_r: float = Field(default=1.0, gt=0)
    trail_atr_mult: float = Field(default=1.0, gt=0)
    atr_period: int = Field(default=14, ge=1)

    @model_validator(mode="after")
    def _consistent(self) -> "OrbConfig":
        if self.min_slot_observations > self.volume_lookback_sessions:
            raise ValueError("min_slot_observations cannot exceed volume_lookback_sessions")
        if self.min_stop_pct >= self.max_stop_pct:
            raise ValueError("min_stop_pct must be below max_stop_pct")
        return self
