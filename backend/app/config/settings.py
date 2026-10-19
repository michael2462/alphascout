"""Server-side configuration. Secrets are SecretStr and never leave the backend."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config.paper_guard import PAPER_BASE_URL, assert_paper_url

MIN_CAPITAL = Decimal("1000")
MAX_CAPITAL = Decimal("5000")

# Single source of truth for secrets: the repository-root .env (backend/app/config -> root).
# Docker Compose loads the same file via `env_file`; inside containers this path does not exist
# and values come from the process environment instead. Real environment variables always win.
ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore", frozen=True)

    # Literal with a single value: "live" is not representable.
    trading_mode: Literal["paper"] = "paper"

    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://alphascout:change-me@127.0.0.1:5433/alphascout"
    )

    alpaca_base_url: str = PAPER_BASE_URL
    alpaca_api_key_id: SecretStr | None = None
    alpaca_api_secret_key: SecretStr | None = None
    # Market data subscription. "basic" (free): real-time IEX only, SIP history excludes the
    # latest 15 minutes. Requests outside the entitlement fail instead of silently degrading.
    alpaca_data_plan: Literal["basic", "algo_trader_plus"] = "basic"

    # Live freshness probe (engine): latest 1-minute IEX bars for these symbols.
    market_data_probe_symbols: str = "AAPL,MSFT,SPY"
    market_data_probe_seconds: float = Field(default=30.0, ge=5)

    # Parquet bar store. Host default: <repo>/data. Containers set DATA_DIR=/data.
    data_dir: Path = ROOT_ENV_FILE.parent / "data"

    anthropic_api_key: SecretStr | None = None
    research_model: str = "claude-opus-5-5"
    # SEC EDGAR fair-access policy: a declared User-Agent with a contact. Kept out of logs and
    # the API like a secret, although it is not one.
    sec_user_agent: SecretStr | None = None

    initial_capital: Decimal = Field(default=Decimal("3000"), ge=MIN_CAPITAL, le=MAX_CAPITAL)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    engine_heartbeat_seconds: float = Field(default=5.0, gt=0)

    @field_validator("alpaca_base_url")
    @classmethod
    def _paper_only(cls, v: str) -> str:
        return assert_paper_url(v)

    @property
    def broker_configured(self) -> bool:
        return _present(self.alpaca_api_key_id) and _present(self.alpaca_api_secret_key)

    @property
    def market_data_configured(self) -> bool:
        # The same Alpaca key pair authorizes the market data API.
        return self.broker_configured

    @property
    def probe_symbols(self) -> list[str]:
        return sorted({x.strip().upper() for x in self.market_data_probe_symbols.split(",") if x})

    @property
    def research_configured(self) -> bool:
        return _present(self.anthropic_api_key)

    @property
    def filings_configured(self) -> bool:
        return _present(self.sec_user_agent)

    def public_dict(self) -> dict[str, Any]:
        """Non-secret configuration safe to expose via the API."""
        return {
            "trading_mode": self.trading_mode,
            "alpaca_base_url": self.alpaca_base_url,
            "broker_configured": self.broker_configured,
            "market_data_configured": self.market_data_configured,
            "alpaca_data_plan": self.alpaca_data_plan,
            "market_data_probe_symbols": self.probe_symbols,
            "research_configured": self.research_configured,
            "research_model": self.research_model,
            "filings_configured": self.filings_configured,
            "initial_capital": str(self.initial_capital),
            "log_level": self.log_level,
        }


def _present(v: SecretStr | None) -> bool:
    return v is not None and v.get_secret_value().strip() != ""


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
