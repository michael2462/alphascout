"""Statistical power of the prospective experiment, from observed signal variance.

Uses outcomes only (no feature relationships): the canonical ledger's net R per signal, its
session clustering, and the portfolio's trade count. Standard errors are estimated
empirically by resampling actual sessions and planting null filters, so they include the
clustering of signals within sessions.

Reported for several prospective designs (signals per session x sessions):
- kept-vs-vetoed difference in mean R at 70% retention (random veto under the null);
- R per available signal difference between two arms that disagree on 20% of signals;
- the $3,000 portfolio (2 trades per day, iid approximation from the canonical portfolio sd).
Minimum detectable effect (MDE) = (z_0.95 + z_0.80) x SE = 2.486 x SE (one-sided, 80% power).
"""

from collections import defaultdict
from datetime import date
from typing import Any

import numpy as np

Z_SUM = 1.645 + 0.842
DESIGNS = ((25, 40), (25, 80), (25, 160), (57, 40), (57, 80), (57, 160), (57, 250))


def power_report(
    net_r: list[float], sessions: list[date], portfolio_sd: float, draws: int = 4000, seed: int = 11
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    r = np.array(net_r)
    by_s: dict[date, list[int]] = defaultdict(list)
    for i, d in enumerate(sessions):
        by_s[d].append(i)
    groups = [np.array(ix) for ix in by_s.values()]
    sizes = np.array([len(g) for g in groups])
    means = np.array([r[g].mean() for g in groups])
    sd = float(r.std(ddof=1))
    m = float(sizes.mean())
    # ANOVA intra-class correlation (unbalanced approximation).
    msb = float(np.sum(sizes * (means - r.mean()) ** 2) / (len(groups) - 1))
    msw = float(
        np.sum([((r[g] - r[g].mean()) ** 2).sum() for g in groups]) / (len(r) - len(groups))
    )
    icc = max(0.0, (msb - msw) / (msb + (m - 1) * msw))
    out: dict[str, Any] = {
        "observed": {
            "signals": len(r),
            "sessions": len(groups),
            "signals_per_session": round(m, 1),
            "sd_net_r": round(sd, 4),
            "icc_session": round(icc, 4),
            "design_effect_full_session": round(1 + (m - 1) * icc, 2),
            "portfolio_sd_r": portfolio_sd,
        },
        "designs": [],
    }
    for per_session, n_sessions in DESIGNS:
        se_diff = np.empty(draws)
        se_arm = np.empty(draws)
        for k in range(draws):
            pick = rng.integers(0, len(groups), size=n_sessions)
            idx = np.concatenate(
                [
                    rng.permutation(groups[p])[:per_session]
                    if len(groups[p]) > per_session
                    else groups[p]
                    for p in pick
                ]
            )
            x = r[idx]
            n = len(x)
            veto = rng.random(n) < 0.30
            kept, vet = x[~veto], x[veto]
            se_diff[k] = kept.mean() - vet.mean() if len(vet) and len(kept) else 0.0
            disagree = rng.random(n) < 0.20
            se_arm[k] = -x[disagree].sum() / n  # arm Y vetoes 20% that arm X keeps
        s_diff, s_arm = float(se_diff.std(ddof=1)), float(se_arm.std(ddof=1))
        n_port = 2 * n_sessions
        se_port = portfolio_sd / np.sqrt(n_port)
        out["designs"].append(
            {
                "signals_per_session": per_session,
                "sessions": n_sessions,
                "ledger_signals": per_session * n_sessions,
                "se_kept_vs_vetoed_70pct": round(s_diff, 4),
                "mde_kept_vs_vetoed_r": round(Z_SUM * s_diff, 3),
                "se_r_per_available_20pct_disagreement": round(s_arm, 4),
                "mde_per_available_signal_r": round(Z_SUM * s_arm, 4),
                "mde_per_disagreed_trade_r": round(Z_SUM * s_arm / 0.20, 3),
                "portfolio_trades": n_port,
                "se_portfolio_mean_r": round(float(se_port), 3),
                "mde_portfolio_mean_r": round(float(Z_SUM * se_port), 3),
            }
        )
    return out
