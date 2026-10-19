"""Live research checks.

- Alpaca news (free): entitlement and the fields the point-in-time rules rely on.
- SEC EDGAR (free, needs SEC_USER_AGENT): ticker map and submissions shape.
- Claude (paid, opt-in with RUN_PAID_LIVE=1): one real gate call on a tiny bundle, validated,
  with served model, usage and cost recorded. Never part of the default suite.
"""

import os
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.config.settings import get_settings
from app.research.client import Budget, ClaudeResearchClient, build_params, load_prompt
from app.research.config import ResearchConfig
from app.research.filings import SecClient, parse_acceptance
from app.research.news import AlpacaNews
from app.research.validate import validate
from tests.research_fixtures import BUNDLE


@pytest.mark.alpaca
def test_alpaca_news_fields_and_history() -> None:
    s = get_settings()
    if not s.market_data_configured:
        pytest.skip("Alpaca credentials not set in root .env")
    assert s.alpaca_api_key_id and s.alpaca_api_secret_key
    news = AlpacaNews(
        s.alpaca_api_key_id.get_secret_value(), s.alpaca_api_secret_key.get_secret_value()
    )
    items = news.fetch(
        "AAPL", datetime(2024, 10, 14, tzinfo=UTC), datetime(2024, 10, 17, 12, tzinfo=UTC)
    )
    assert items, "news history for the development period"
    for k in ("id", "created_at", "updated_at", "headline", "summary", "symbols", "source"):
        assert k in items[0]
    assert all(r["created_at"] < "2024-10-17T12:00:00Z" for r in items)  # half-open end


@pytest.mark.sec
def test_edgar_ticker_map_and_submissions() -> None:
    s = get_settings()
    if not s.filings_configured:
        pytest.skip("SEC_USER_AGENT not set in root .env")
    assert s.sec_user_agent
    sec = SecClient(s.sec_user_agent.get_secret_value())
    tickers = sec.get_json("https://www.sec.gov/files/company_tickers.json")
    assert any(v["ticker"] == "AAPL" and v["cik_str"] == 320193 for v in tickers.values())
    body = sec.get_json("https://data.sec.gov/submissions/CIK0000320193.json")
    recent = body["filings"]["recent"]
    assert {"accessionNumber", "form", "items", "acceptanceDateTime"} <= set(recent)
    assert parse_acceptance(recent["acceptanceDateTime"][0]).tzinfo is not None


@pytest.mark.paid
def test_one_real_gate_call_is_valid_and_fully_recorded() -> None:
    s = get_settings()
    if os.environ.get("RUN_PAID_LIVE") != "1" or not s.research_configured:
        pytest.skip("paid Claude call: set RUN_PAID_LIVE=1 and ANTHROPIC_API_KEY")
    assert s.anthropic_api_key
    cfg = ResearchConfig()
    prompt, schema = load_prompt(cfg.prompt_file, cfg.schema_file)
    client = ClaudeResearchClient(s.anthropic_api_key.get_secret_value())
    res = client.call(
        build_params(cfg.model, cfg.effort, cfg.max_tokens, prompt, schema, BUNDLE),
        Budget("live-test", Decimal("1"), Decimal(0)),
    )
    assert res.status == "ok", res.error
    assert res.model_served and res.request_id and res.latency_ms and res.cost_usd > 0
    print(  # visible with -s: the spend must be accounted for
        f"model={res.model_served} cost_usd={res.cost_usd} latency_ms={res.latency_ms} "
        f"usage={res.usage}"
    )
    v = validate(res.text, res.stop_reason, BUNDLE)
    assert v.output is not None  # schema-conformant; the verdict itself may be anything
