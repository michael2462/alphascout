"""Gated evaluation (Strategy B) against a canonical walk-forward run on synthetic data:
A is reproduced exactly, B is a subset of A, and the run is labelled contaminated."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.backtest.config import BacktestConfig
from app.backtest.service import run_walkforward
from app.db.models import BacktestRun
from app.experiments.walkforward import SelectionRule, make_folds
from app.research.config import ResearchConfig
from app.research.evaluate import ReferenceMismatch, run_gated_evaluation, stratified_sample
from app.research.gate import NO_RESEARCH_ITEMS, GateDecision
from app.strategies.config import OrbConfig
from app.strategies.research_gate import INSUFFICIENT, PASS, REJECT
from tests.integration.test_backtest_runs import ctx_for, universe
from tests.m3_fixtures import sessions, synth_market

pytestmark = pytest.mark.integration


def fake_fetch(asked: list[date]):  # type: ignore[no-untyped-def]
    def fetch(keys):  # type: ignore[no-untyped-def]
        asked.extend(k[1] for k in keys)
        out = {}
        for i, k in enumerate(sorted(keys)):
            if i % 3 == 0:
                out[k] = GateDecision(PASS, "model_pass", {"called": True, "catalyst": "guidance"})
            elif i % 3 == 1:
                out[k] = GateDecision(REJECT, "model_reject", {"called": True, "catalyst": "other"})
            else:
                out[k] = GateDecision(INSUFFICIENT, NO_RESEARCH_ITEMS, {"called": False})
        return out

    return fetch


def test_stratified_sample_is_seeded_and_proportional() -> None:
    by_fold = {
        1: [("A", date(2025, 1, d)) for d in range(1, 21)],
        2: [("B", date(2025, 2, d)) for d in range(1, 11)],
    }
    s1 = stratified_sample(by_fold, 15, 7)
    assert s1 == stratified_sample(by_fold, 15, 7) and len(s1) == 15
    assert sum(k[0] == "A" for k in s1) == 10
    assert len(stratified_sample(by_fold, None, 7)) == 30


def test_gated_evaluation_reproduces_a_and_only_removes_trades(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    fold = make_folds()[0]
    days = sessions(fold.train_start, fold.test_end)
    market = synth_market(["AAA", "BBB", "CCC"], days)
    name = universe(session_factory, ["AAA", "BBB", "CCC"])
    grid = [BacktestConfig(orb=OrbConfig(volume_multiplier=m)) for m in (1.5, 3.0)]
    ctx = ctx_for(session_factory, tmp_path / "wf", market, name)
    ref = run_walkforward(ctx, grid, SelectionRule(min_trades=1), [fold])
    asked: list[date] = []
    res = run_gated_evaluation(
        ctx_for(session_factory, tmp_path / "g", market, name, allow_dirty=True),
        grid,
        ResearchConfig(),
        fake_fetch(asked),
        reference_run=ref.run_id,
        sample_size=None,
        portfolio=True,
        folds=[fold],
    )
    m = res.metrics
    assert m["contaminated"] is True and asked
    assert all(fold.test_start <= d <= fold.test_end for d in asked)  # only test-window gates
    led = m["ledger"]["baseline"]
    assert led["A"]["trades"] == ref.metrics["out_of_sample"]["baseline"]["ledger"]["trades"]
    assert 0 < led["B"]["trades"] < led["A"]["trades"]
    assert led["B"]["retention"] == round(led["B"]["trades"] / led["A"]["trades"], 6)
    assert led["N"]["trades"] >= led["B"]["trades"] and led["Flat"]["trades"] == 0
    assert m["success_gate"]["verdict"] == "insufficient_evidence"  # tiny synthetic sample
    assert (
        m["portfolio"]["baseline"]["B"]["trades"] <= m["portfolio"]["baseline"]["A"]["trades"] + 10
    )
    with session_factory() as s:
        row = s.get(BacktestRun, res.run_id)
        assert row is not None and row.kind == "gated" and row.contaminated
        assert row.reference_run_id == ref.run_id and "contaminated" in row.warning

    # A wrong reference (different grid) is refused before any gate is fetched.
    other = [BacktestConfig(orb=OrbConfig(volume_multiplier=m)) for m in (1.7, 2.9)]
    asked.clear()
    with pytest.raises(ReferenceMismatch):
        run_gated_evaluation(
            ctx_for(session_factory, tmp_path / "x", market, name, allow_dirty=True),
            other,
            ResearchConfig(),
            fake_fetch(asked),
            reference_run=ref.run_id,
            sample_size=None,
            folds=[fold],
        )
    assert asked == []
