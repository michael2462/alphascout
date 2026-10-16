"""Logs are JSON and never contain secrets."""

import io
import json

import pytest
from pydantic import SecretStr

from app.obs.logging import REDACTED, configure_logging, get_logger


@pytest.fixture
def log_stream() -> io.StringIO:
    stream = io.StringIO()
    configure_logging("DEBUG", stream=stream)
    return stream


def _lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_log_is_json_with_searchable_fields(log_stream: io.StringIO) -> None:
    get_logger("test").info("order_submitted", symbol="AAPL", trade_intent_id="abc", qty=25)
    (line,) = _lines(log_stream)
    assert line["event"] == "order_submitted"
    assert line["symbol"] == "AAPL"
    assert line["trade_intent_id"] == "abc"
    assert line["level"] == "info"
    assert "timestamp" in line


def test_sensitive_keys_and_values_are_redacted(log_stream: io.StringIO) -> None:
    secrets = [
        "sk-ant-api03-abcdefSECRET",
        "PKABCDEFGHIJKLMNOP12",
        "hunter2-db-password",
        "plain-secret-value",
        "bearer-token-xyz",
    ]
    get_logger("test").warning(
        "config_loaded",
        alpaca_api_secret_key=secrets[3],
        headers={"Authorization": "Bearer " + secrets[4], "accept": "json"},
        note=f"key={secrets[0]} id={secrets[1]}",
        database_url=f"postgresql://alphascout:{secrets[2]}@db:5432/x",
        nested=[{"password": "p"}, SecretStr("s")],
    )
    raw = log_stream.getvalue()
    for s in secrets:
        assert s not in raw, s
    (line,) = _lines(log_stream)
    assert line["alpaca_api_secret_key"] == REDACTED
    assert line["headers"] == {"Authorization": REDACTED, "accept": "json"}
    assert "alphascout:" + REDACTED + "@db" in str(line["database_url"])


def test_level_filtering() -> None:
    stream = io.StringIO()
    configure_logging("WARNING", stream=stream)
    get_logger("t").info("hidden")
    get_logger("t").error("shown")
    assert [line["event"] for line in _lines(stream)] == ["shown"]
