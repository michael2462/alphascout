"""A vs B statistics: block bootstrap, matched random gate, and the predeclared success gate."""

from datetime import date, timedelta

from app.analytics.compare import (
    GateInputs,
    block_bootstrap_diff,
    matched_random_p,
    mean_r,
    success_gate,
)

D0 = date(2025, 5, 1)


def days(n: int) -> list[date]:
    return [D0 + timedelta(days=i) for i in range(n)]


def test_mean_and_bootstrap_by_hand() -> None:
    a = {D0: [1.0, -1.0], D0 + timedelta(1): [0.0]}
    b = {D0: [1.0]}
    assert mean_r(a) == 0.0 and mean_r(b) == 1.0
    res = block_bootstrap_diff(b, a, draws=2000, seed=1)
    assert res["point"] == 1.0 and res["draws"] > 0
    lo, hi = res["ci95"]
    assert lo <= res["point"] <= hi
    # Deterministic for a fixed seed.
    assert block_bootstrap_diff(b, a, draws=2000, seed=1) == res


def test_matched_random_gate_p_value() -> None:
    a = {d: [1.0, -1.0] for d in days(30)}
    perfect = {d: [1.0] for d in days(30)}  # always keeps the winner
    p = matched_random_p(a, {d: 1 for d in days(30)}, mean_r(perfect) or 0.0, draws=2000)
    assert p["p_value"] < 0.01  # a random half almost never picks all 30 winners
    worst = matched_random_p(a, {d: 1 for d in days(30)}, -1.0, draws=500)
    assert worst["p_value"] == 1.0


def test_success_gate_needs_effect_ci_random_and_news() -> None:
    sessions = days(400)
    a = {d: [1.0, -1.0] for d in sessions}  # mean 0
    b = {d: [1.0] for d in sessions}  # keeps the winners: +1R, 400 trades, 50% retention
    n = {d: [1.0, -1.0] for d in sessions}  # news filter keeps everything: mean 0
    res = success_gate(GateInputs(a, b, n), draws=500)
    assert res["verdict"] == "pass" and all(res["checks"].values())
    assert res["retention"] == 0.5 and res["trades_b"] == 400

    # Same retention, but no better than A: fails (not "insufficient").
    same = {d: [1.0] if i % 2 else [-1.0] for i, d in enumerate(sessions)}
    res2 = success_gate(GateInputs(a, same, n), draws=500)
    assert res2["verdict"] == "fail" and not res2["checks"]["effect_at_least_min"]

    # Beats A, but no better than the news filter.
    res3 = success_gate(GateInputs(a, b, b), draws=500)
    assert res3["verdict"] == "fail" and not res3["checks"]["bootstrap_b_minus_news_ci_above_zero"]

    # Tiny retained sample: insufficient evidence, never pass or fail.
    few = {d: [1.0] for d in sessions[:50]}
    res4 = success_gate(GateInputs(a, few, n), draws=500)
    assert res4["verdict"] == "insufficient_evidence"
