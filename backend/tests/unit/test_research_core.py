"""M4 research gate: validation (fail closed), gate rules, pricing, client, budget, masking,
point-in-time metrics, and the engine hook (Strategy B only ever removes A's trades)."""

import ast
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.backtest.config import BacktestConfig
from app.backtest.engine import collect_days, run_ledger, run_portfolio
from app.domain.market import Bar
from app.research.anonymize import SUBJECT, build_mask
from app.research.client import Budget, BudgetExhausted, ClaudeResearchClient, build_params
from app.research.config import ResearchConfig
from app.research.context import Daily, symbol_metrics
from app.research.gate import BLOCKING_FLAG, MODEL_PASS, gate_from_validation
from app.research.pricing import call_cost
from app.research.validate import validate
from app.strategies.research_gate import INSUFFICIENT, PASS, REJECT, RecordingGate, StaticGate
from tests.m3_fixtures import CAL, FakeQuotes, access_for, sessions, synth_market, write_store
from tests.research_fixtures import BUNDLE, FakeAnthropic, answer, replying

APP = Path(__file__).resolve().parents[2] / "app"
CFG = ResearchConfig()


def v(payload: object, stop: str = "end_turn"):  # type: ignore[no-untyped-def]
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return validate(text, stop, BUNDLE)


# -- validation: every failure fails closed --------------------------------------------------


def test_valid_pass_reject_and_insufficient() -> None:
    assert v(answer()).ok
    assert v(answer(verdict="reject")).ok
    assert v(
        answer(
            verdict="insufficient_data", claims=[], catalyst={"type": "none", "evidence_ids": []}
        )
    ).ok


@pytest.mark.parametrize(
    ("payload", "stop", "code"),
    [
        ("not json", "end_turn", "schema_invalid"),
        (answer(verdict="buy"), "end_turn", "schema_invalid"),
        (answer(extra_field=1), "end_turn", "schema_invalid"),
        (answer(), "max_tokens", "refused_or_truncated"),
        (answer(), "refusal", "refused_or_truncated"),
        (
            answer(catalyst={"type": "guidance", "evidence_ids": ["N9"]}),
            "end_turn",
            "invalid_citation",
        ),
        (
            answer(
                claims=[
                    {
                        "statement": "x",
                        "stance": "neutral",
                        "evidence_ids": ["N1"],
                        "metrics": [{"item_id": "D1", "field": "price"}],
                    }
                ]
            ),
            "end_turn",
            "invalid_metric_field",
        ),
        (
            answer(
                claims=[
                    {
                        "statement": "x",
                        "stance": "neutral",
                        "evidence_ids": ["N1"],
                        "metrics": [{"item_id": "D1", "field": "ret_20d_pct"}],
                    }
                ]
            ),
            "end_turn",
            "invalid_metric_field",  # pointing at a missing (null) value
        ),
        (
            answer(
                claims=[
                    {
                        "statement": "The stock rose 12% yesterday.",
                        "stance": "supports_long",
                        "evidence_ids": ["N1"],
                        "metrics": [],
                    }
                ]
            ),
            "end_turn",
            "unsupported_number",
        ),
        (answer(summary="Positive guidance (see benzinga.com)."), "end_turn", "url_in_output"),
        (answer(claims=[]), "end_turn", "missing_evidence"),
        (
            answer(risk_flags=[{"flag": "other", "evidence_ids": []}]),
            "end_turn",
            "missing_evidence",
        ),
        (answer(catalyst={"type": "guidance", "evidence_ids": []}), "end_turn", "missing_evidence"),
        (answer(summary="x" * 401), "end_turn", "schema_invalid"),
    ],
)
def test_invalid_answers_fail_closed(payload: object, stop: str, code: str) -> None:
    res = v(payload, stop)
    assert not res.ok and res.reason == code
    d = gate_from_validation(res, CFG)
    assert d.gate == INSUFFICIENT and d.reason == f"validation:{code}"


def test_gate_rules_are_deterministic() -> None:
    assert gate_from_validation(v(answer()), CFG).gate == PASS
    assert gate_from_validation(v(answer()), CFG).reason == MODEL_PASS
    assert gate_from_validation(v(answer(verdict="reject")), CFG).gate == REJECT
    assert gate_from_validation(v(answer(verdict="insufficient_data")), CFG).gate == INSUFFICIENT
    blocked = answer(risk_flags=[{"flag": "offering_or_dilution", "evidence_ids": ["N1"]}])
    d = gate_from_validation(v(blocked), CFG)
    assert (d.gate, d.reason) == (REJECT, BLOCKING_FLAG)
    nonblocking = answer(risk_flags=[{"flag": "legal_regulatory", "evidence_ids": ["N1"]}])
    assert gate_from_validation(v(nonblocking), CFG).gate == PASS
    assert d.metadata["risk_flags"] == ["offering_or_dilution"] and d.metadata["called"]


def test_config_hash_covers_prompt_schema_and_rules() -> None:
    assert CFG.config_hash == ResearchConfig().config_hash
    assert ResearchConfig(effort="low").config_hash != CFG.config_hash
    assert ResearchConfig(blocking_flags=()).config_hash != CFG.config_hash
    snap = CFG.snapshot()
    assert len(snap["prompt_sha256"]) == 64 and len(snap["schema_sha256"]) == 64
    assert CFG.model == "claude-opus-5-5" and CFG.effort == "medium"


# -- pricing, request, client, budget ------------------------------------------------------


def test_cost_from_usage_uses_dated_opus_prices() -> None:
    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 0},
    }
    day = date(2026, 10, 17)
    assert call_cost("claude-opus-5-5", day, usage, batch=False) == Decimal("29.200000")
    assert call_cost("claude-opus-5-5", day, usage, batch=True) == Decimal("14.600000")
    assert call_cost("claude-opus-5-5", day, {**usage, "inference_geo": "us"}, False) == Decimal(
        "32.120000"
    )


def test_request_has_no_tools_and_pins_model_effort_and_schema() -> None:
    p = build_params("claude-opus-5-5", "medium", 16000, "PROMPT", {"type": "object"}, BUNDLE)
    assert "tools" not in p and "tool_choice" not in p
    assert p["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": {"type": "object"}},
    }
    assert p["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert json.loads(p["messages"][0]["content"]) == BUNDLE
    assert "web_search" not in json.dumps(p)


def test_client_records_usage_cost_latency_and_served_model() -> None:
    fake = replying(answer())
    client = ClaudeResearchClient("k", client=fake, today=lambda: date(2026, 10, 17))
    budget = Budget("t", Decimal("5"), Decimal(0))
    res = client.call(build_params("claude-opus-5-5", "medium", 16000, "P", {}, BUNDLE), budget)
    assert res.status == "ok" and res.model_served == "claude-opus-5-5"
    assert res.request_id == "req_test" and res.latency_ms is not None
    assert res.cost_usd == Decimal("0.023200")  # (1200*4 + 2000*0.2 + 900*20) / 1e6
    assert budget.spent == res.cost_usd and budget.reserved == 0
    assert json.loads(res.text or "")["verdict"] == "pass"


def test_budget_refuses_before_calling() -> None:
    fake = replying(answer())
    client = ClaudeResearchClient("k", client=fake)
    budget = Budget("t", Decimal("0.10"), Decimal("0.05"))
    with pytest.raises(BudgetExhausted):  # worst case (16k output tokens) exceeds what is left
        client.call(build_params("claude-opus-5-5", "medium", 16000, "P", {}, BUNDLE), budget)
    assert fake.requests == []


def test_api_errors_are_returned_not_swallowed() -> None:
    import anthropic
    import httpx

    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    client = ClaudeResearchClient("k", client=FakeAnthropic(lambda _p: err))
    res = client.call(
        build_params("m", "medium", 1000, "P", {}, BUNDLE), Budget("t", Decimal(5), Decimal(0))
    )
    assert res.status == "error" and res.cost_usd == 0 and "APIConnectionError" in (res.error or "")


# -- anonymization ------------------------------------------------------------------------------


def test_mask_hides_ticker_name_aliases_and_dates() -> None:
    m = build_mask("AAPL", "Apple Inc. Common Stock")
    assert m.aliases == ("Apple Inc.", "Apple")
    text = "Apple's results beat; $AAPL and NASDAQ:AAPL up (AAPL) on October 14, 2024 and Monday."
    out = m.apply(text)
    assert "Apple" not in out and "AAPL" not in out
    assert out.count(SUBJECT) == 4  # "NASDAQ:AAPL" is masked as one token
    assert "2024" not in out and "October 14" not in out and "Monday" not in out
    assert build_mask("BRK.B", "Berkshire Hathaway Inc. Class B Common Stock").aliases == (
        "Berkshire Hathaway Inc.",
        "Berkshire Hathaway",
        "Berkshire",
    )
    # Pilot leaks (2026-10-18): a distinctive leading word and a leading "The" are masked.
    ford = build_mask("F", "Ford Motor Company Common Stock")
    assert "Ford" not in ford.apply("NHTSA Says Ford Is Recalling 272,817 U.S. Vehicles")
    kroger = build_mask("KR", "The Kroger Co. Common Stock")
    assert "Kroger" not in kroger.apply("Evercore ISI Maintains Outperform on Kroger")
    # Generic leading words are not masked on their own.
    amex = build_mask("AXP", "American Express Company Common Stock")
    assert "American" not in amex.aliases
    assert amex.apply("American Airlines and American Express") == "American Airlines and SUBJECT"
    assert m.mask_hash == build_mask("AAPL", "Apple Inc. Common Stock").mask_hash


# -- point-in-time metrics -----------------------------------------------------------------------


def _daily(i: int, close: float, seg: int = 0, vol: float = 1e6) -> Daily:
    return Daily(date(2025, 1, 1 + i), close, close * 1.01, close * 0.99, close, vol, seg)


def test_metrics_use_only_the_segment_of_d1_and_never_impute() -> None:
    w = [_daily(i, 100 + i) for i in range(21)]
    m = symbol_metrics(w)
    assert m["ret_d1_pct"] == round(100 * (120 / 119 - 1), 2)
    assert m["ret_20d_pct"] == round(100 * (120 / 100 - 1), 2)
    assert m["sessions_available"] == 21 and m["volume_ratio_d1"] == 1.0
    gapped = [*w[:19], None, w[20]]  # D-2 missing
    g = symbol_metrics(gapped)
    assert g["ret_d1_pct"] is None and g["ret_d2_pct"] is None and g["gap_d1_pct"] is None
    split = [_daily(i, 100 + i, seg=0 if i < 18 else 1) for i in range(21)]  # boundary at D-3
    s = symbol_metrics(split)
    assert (
        s["sessions_available"] == 3
        and s["ret_20d_pct"] is None
        and s["volatility_20d_pct"] is None
    )
    assert s["ret_d1_pct"] is not None and s["ret_d3_pct"] is None


# -- engine hook: B only removes A's trades; a rejection never uses capacity -------------------

FIRST, LAST = date(2025, 1, 2), date(2025, 3, 31)
SYMS = ["AAA", "BBB", "CCC"]
BT = BacktestConfig()


@pytest.fixture(scope="module")
def market() -> dict[str, list[Bar]]:
    return synth_market(SYMS, sessions(FIRST, LAST))


@pytest.fixture
def days(tmp_path: Path, market: dict[str, list[Bar]]):  # type: ignore[no-untyped-def]
    return collect_days(SYMS, access_for(write_store(tmp_path, market)), BT.orb, CAL, FIRST, LAST)


def _keys(trades):  # type: ignore[no-untyped-def]
    return [(t.symbol, t.session) for t in trades]


def test_gate_none_and_all_pass_are_identical_to_strategy_a(days, market) -> None:  # type: ignore[no-untyped-def]
    q = FakeQuotes(market)
    a = run_ledger(days, BT, q)
    every = {(d.symbol, d.session): PASS for d in days}
    b = run_ledger(days, BT, q, gate=StaticGate(every))
    assert [t.flat() for t in a.trades["baseline"]] == [t.flat() for t in b.trades["baseline"]]
    assert [s.outcome for s in a.signals] == [s.outcome for s in b.signals]
    sess = sessions(FIRST, LAST)
    pa = run_portfolio(days, BT, q, BT.scenario("baseline"), sess, 3000.0)
    pb = run_portfolio(days, BT, q, BT.scenario("baseline"), sess, 3000.0, gate=StaticGate(every))
    assert [t.flat() for t in pa.trades] == [t.flat() for t in pb.trades] and pa.equity == pb.equity


def test_ledger_b_is_an_exact_subset_of_a(days, market) -> None:  # type: ignore[no-untyped-def]
    q = FakeQuotes(market)
    a = run_ledger(days, BT, q)
    keys = _keys(a.trades["baseline"])
    assert keys, "fixture must produce trades"
    decisions = {(d.symbol, d.session): (PASS if i % 2 else REJECT) for i, d in enumerate(days)}
    gate = StaticGate(decisions)
    b = run_ledger(days, BT, q, gate=gate)
    kept = [k for k in keys if decisions[k] == PASS]
    assert _keys(b.trades["baseline"]) == kept
    a_by_key = {(t.symbol, t.session): t.flat() for t in a.trades["baseline"]}
    assert all(t.flat() == a_by_key[(t.symbol, t.session)] for t in b.trades["baseline"])
    assert gate.requested == set(keys)  # asked only for would-be entries
    rejected = [s for s in b.signals if s.outcome.startswith("research_")]
    assert len(rejected) == len(keys) - len(kept)  # sticky: one rejection per symbol-day


def test_portfolio_rejection_never_uses_capacity(days, market) -> None:  # type: ignore[no-untyped-def]
    q = FakeQuotes(market)
    sess = sessions(FIRST, LAST)
    sc = BT.scenario("baseline")
    pa = run_portfolio(days, BT, q, sc, sess, 3000.0)
    taken = {(t.symbol, t.session) for t in pa.trades}
    decisions = {
        (d.symbol, d.session): (REJECT if (d.symbol, d.session) in taken else PASS) for d in days
    }
    pb = run_portfolio(days, BT, q, sc, sess, 3000.0, gate=StaticGate(decisions))
    assert not taken & {(t.symbol, t.session) for t in pb.trades}
    assert pb.skipped.get("research_reject", 0) >= len(taken)
    # Freed capacity lets B take signals A had to skip (if any existed in the fixture).
    assert pb.candidates == pa.candidates


def test_recording_gate_reports_missing_verdicts(days, market) -> None:  # type: ignore[no-untyped-def]
    g = RecordingGate({})
    b = run_ledger(days, BT, FakeQuotes(market), gate=g)
    assert b.trades["baseline"] == [] and g.missing


# -- architecture -------------------------------------------------------------------------------


def test_only_the_client_talks_to_anthropic_and_no_tool_is_ever_offered() -> None:
    for path in (APP / "research").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        mods = {
            n.module if isinstance(n, ast.ImportFrom) else a.name
            for n in ast.walk(tree)
            if isinstance(n, ast.Import | ast.ImportFrom)
            for a in (n.names if isinstance(n, ast.Import) else [n])  # type: ignore[attr-defined]
        }
        if path.name != "client.py":
            assert not any(str(m).startswith("anthropic") for m in mods), path
        text = path.read_text(encoding="utf-8")
        assert "web_search" not in text and '"tools":' not in text, path
    strat = (APP / "strategies" / "research_gate.py").read_text(encoding="utf-8")
    assert "import app.research" not in strat and "from app.research" not in strat


def test_v2_veto_needs_research_citations_and_keeps_three_outcomes() -> None:
    from app.research.config import V1, V2
    from app.research.gate import NO_RESEARCH_CITATION

    assert V1.config_hash != V2.config_hash and V2.config_hash == ResearchConfig().config_hash
    assert V1.prompt_file == "orb_gate_v1.md" and V2.prompt_file == "orb_gate_v2.md"
    price_only = [
        {
            "statement": "The prior session was weak.",
            "stance": "against_long",
            "evidence_ids": ["D1"],
            "metrics": [],
        }
    ]
    for verdict in ("pass", "reject"):
        out = v(
            answer(
                verdict=verdict, claims=price_only, catalyst={"type": "none", "evidence_ids": []}
            )
        )
        assert out.ok
        d2 = gate_from_validation(out, V2)
        assert (d2.gate, d2.reason) == (INSUFFICIENT, NO_RESEARCH_CITATION)
        assert gate_from_validation(out, V1).gate == (PASS if verdict == "pass" else REJECT)
    # With a cited news item the three outcomes stay distinct.
    assert gate_from_validation(v(answer()), V2).gate == PASS
    assert gate_from_validation(v(answer(verdict="reject")), V2).gate == REJECT
    assert gate_from_validation(v(answer(verdict="insufficient_data")), V2).gate == INSUFFICIENT
