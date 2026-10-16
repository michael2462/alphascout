"""Paper-only guard and settings validation (spec section 3, 55)."""

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config.paper_guard import PAPER_BASE_URL, LiveTradingRejectedError, assert_paper_url
from app.config.settings import Settings

# Build the live URL at runtime so the literal never appears in the source tree.
LIVE_URL = "https://" + "api." + "alpaca.markets"


def make(**overrides: object) -> Settings:
    # _env_file=None: tests must not depend on a developer's local .env
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_defaults_are_paper_and_safe() -> None:
    s = make()
    assert s.alpaca_base_url == PAPER_BASE_URL
    assert s.trading_mode == "paper"
    assert s.initial_capital == Decimal("3000")
    assert s.broker_configured is False


@pytest.mark.parametrize(
    "url",
    [
        LIVE_URL,
        LIVE_URL + "/",
        "http://paper-api.alpaca.markets",  # not https
        "https://paper-api.alpaca.markets.evil.com",
        "https://paper-api.alpaca.markets@evil.com",
        "https://evil.com/?u=https://paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets/v2",  # adapters append paths themselves
        "https://PAPER-API.alpaca.markets:443",
        "",
    ],
)
def test_non_paper_urls_are_rejected(url: str) -> None:
    with pytest.raises(LiveTradingRejectedError):
        assert_paper_url(url)
    with pytest.raises(ValidationError):
        make(alpaca_base_url=url)


def test_single_trailing_slash_is_normalized() -> None:
    assert make(alpaca_base_url=PAPER_BASE_URL + "/").alpaca_base_url == PAPER_BASE_URL


def test_trading_mode_cannot_be_overridden() -> None:
    with pytest.raises(ValidationError):
        make(trading_mode="live")


@pytest.mark.parametrize("capital", ["999.99", "5000.01", "0", "-3000"])
def test_capital_outside_supported_range_rejected(capital: str) -> None:
    with pytest.raises(ValidationError):
        make(initial_capital=capital)


@pytest.mark.parametrize("capital", ["1000", "3000", "5000"])
def test_capital_in_range_accepted(capital: str) -> None:
    assert make(initial_capital=capital).initial_capital == Decimal(capital)


def test_missing_keys_mean_broker_unavailable_not_crash() -> None:
    s = make(alpaca_api_key_id="", alpaca_api_secret_key="")
    assert s.broker_configured is False
    s2 = make(alpaca_api_key_id="PKTEST", alpaca_api_secret_key="secret-value")
    assert s2.broker_configured is True


def test_secrets_never_in_repr_or_public_dump() -> None:
    s = make(
        alpaca_api_key_id="PKTESTKEYID",
        alpaca_api_secret_key="super-secret-value",
        anthropic_api_key="sk-ant-should-not-leak",
        database_url="postgresql+psycopg://u:db-password@h:5432/d",
    )
    text = repr(s) + str(s) + str(s.public_dict())
    for secret in ("PKTESTKEYID", "super-secret-value", "sk-ant-should-not-leak", "db-password"):
        assert secret not in text


def test_no_live_endpoint_literal_in_source_tree() -> None:
    app_dir = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        str(p)
        for p in app_dir.rglob("*.py")
        if "//api.alpaca.markets" in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_env_file_is_the_single_repo_root_env() -> None:
    from app.config.settings import ROOT_ENV_FILE

    repo_root = ROOT_ENV_FILE.parent
    assert ROOT_ENV_FILE.name == ".env"
    assert (repo_root / "docker-compose.yml").is_file()
    assert (repo_root / ".env.example").is_file()
    assert not (repo_root / "backend" / ".env").exists(), "secrets must live only in root .env"
