"""Strategy A vs B statistics on the same signals (M4 success gate).

Trades are grouped by session because trades on one day share market conditions; resampling
whole sessions (block bootstrap) keeps that dependence. All randomness is seeded.

- `block_bootstrap_diff`: CI of mean R(B) - mean R(A) (or B - N) over resampled sessions.
- `matched_random_p`: one-sided p-value that a random gate keeping the same number of A trades
  per session reaches B's mean R.
- `success_gate`: the predeclared combined economic + comparative + statistical gate.
"""

import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

BySession = Mapping[date, Sequence[float]]  # R multiples per session

MIN_EFFECT_R = 0.05
MIN_RETAINED = 300
MIN_RETENTION = 0.05
ALPHA = 0.05


def mean_r(by_session: BySession) -> float | None:
    xs = [r for rs in by_session.values() for r in rs]
    return statistics.fmean(xs) if xs else None


def block_bootstrap_diff(
    b: BySession, a: BySession, draws: int = 10_000, seed: int = 20261017
) -> dict[str, Any]:
    """Percentile CI of mean(b) - mean(a), resampling the union of sessions with replacement."""
    days = sorted(set(a) | set(b))
    rng = random.Random(seed)  # noqa: S311 - statistical resampling, not crypto
    diffs = []
    for _ in range(draws):
        pick = [days[rng.randrange(len(days))] for _ in days]
        xb = [r for d in pick for r in b.get(d, ())]
        xa = [r for d in pick for r in a.get(d, ())]
        if xb and xa:
            diffs.append(statistics.fmean(xb) - statistics.fmean(xa))
    point = (mean_r(b) or 0.0) - (mean_r(a) or 0.0)
    if not diffs:
        return {"point": point, "ci95": [None, None], "draws": 0}
    diffs.sort()
    lo, hi = diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs)) - 1]
    return {"point": round(point, 6), "ci95": [round(lo, 6), round(hi, 6)], "draws": len(diffs)}


def matched_random_p(
    a: BySession,
    kept: Mapping[date, int],
    b_mean: float,
    draws: int = 10_000,
    seed: int = 20261018,
) -> dict[str, Any]:
    """Keep `kept[d]` of A's trades on each session at random; p = P(random mean >= B mean)."""
    rng = random.Random(seed)  # noqa: S311 - permutation test, not crypto
    days = [d for d in sorted(a) if kept.get(d, 0) > 0]
    hits, means = 0, []
    for _ in range(draws):
        xs = [r for d in days for r in rng.sample(list(a[d]), kept[d])]
        m = statistics.fmean(xs) if xs else 0.0
        means.append(m)
        hits += m >= b_mean
    return {
        "p_value": round((1 + hits) / (1 + draws), 6),
        "random_mean_r": round(statistics.fmean(means), 6) if means else None,
        "draws": draws,
    }


@dataclass(frozen=True)
class GateInputs:
    a: BySession
    b: BySession
    n: BySession  # news/filings-presence filter (no Claude)


def success_gate(x: GateInputs, draws: int = 10_000) -> dict[str, Any]:
    n_a = sum(len(v) for v in x.a.values())
    n_b = sum(len(v) for v in x.b.values())
    retention = n_b / n_a if n_a else 0.0
    out: dict[str, Any] = {
        "trades_a": n_a,
        "trades_b": n_b,
        "retention": round(retention, 6),
        "criteria": {
            "min_effect_r": MIN_EFFECT_R,
            "alpha": ALPHA,
            "min_retained_trades": MIN_RETAINED,
            "min_retention": MIN_RETENTION,
        },
    }
    if n_b < MIN_RETAINED or retention < MIN_RETENTION:
        out["verdict"] = "insufficient_evidence"
        out["reason"] = "too few retained trades for a reliable comparison"
        return out
    mean_a, mean_b = mean_r(x.a), mean_r(x.b)
    assert mean_a is not None and mean_b is not None
    vs_a = block_bootstrap_diff(x.b, x.a, draws)
    vs_n = block_bootstrap_diff(x.b, x.n, draws)
    kept = {d: len(v) for d, v in x.b.items()}
    vs_r = matched_random_p(x.a, kept, mean_b, draws)
    checks = {
        "effect_at_least_min": mean_b - mean_a >= MIN_EFFECT_R,
        "bootstrap_b_minus_a_ci_above_zero": (vs_a["ci95"][0] or 0) > 0,
        "beats_matched_random_gate": vs_r["p_value"] < ALPHA,
        "bootstrap_b_minus_news_ci_above_zero": (vs_n["ci95"][0] or 0) > 0,
    }
    out.update(
        mean_r_a=round(mean_a, 6),
        mean_r_b=round(mean_b, 6),
        mean_r_news=round(mean_r(x.n) or 0.0, 6),
        b_minus_a=vs_a,
        b_minus_news=vs_n,
        vs_random=vs_r,
        checks=checks,
        verdict="pass" if all(checks.values()) else "fail",
    )
    return out
