"""features-test-v1: the predeclared zero-LLM screen.

Frozen before any outcome-conditioned statistic was computed. Nothing here is tuned: the
hypotheses, directions, cut-point rule, statistics, model hyper-parameters and the keep rule
are fixed below, and the report contains every result (no result is dropped).

Design
- Signals: one walk-forward run's out-of-sample ledger entries (baseline costs).
- Screening half: folds 1-3. Confirmation half: folds 4-6. Tercile cut-points are computed on
  the screening half only and reused unchanged in confirmation.
- Each hypothesis compares a predeclared "favorable" group with an "unfavorable" group.
  Statistic: difference in mean R, session-block bootstrap (sessions resampled with
  replacement; sufficient statistics per session), one-sided p in the predeclared direction.
- Family H1-H6: Holm correction on screening p-values. H7 is exploratory and reported as such.
- "Supported" = Holm-adjusted screening p < 0.05 and confirmation one-sided p < 0.05 with the
  same sign.
- Each hypothesis is also read as a filter ("drop the unfavorable group"): R per available
  signal, retention, and a retention-matched random filter (per-session matching).
- D2: HistGradientBoostingClassifier with fixed hyper-parameters, target net R > 0, trained
  strictly on earlier folds (rolling origin) and, separately, on folds 1-3 for folds 4-6.
  Keep rule: predicted probability >= the 30th percentile of the model's own training-set
  predictions (about 70% retention in sample). Never refit on the test fold.
"""

import hashlib
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

PROTOCOL_VERSION = "features-test-v1"
SCREEN_FOLDS = (1, 2, 3)
CONFIRM_FOLDS = (4, 5, 6)
BOOTSTRAP_DRAWS = 10_000
RANDOM_DRAWS = 5_000
SEED = 20261018
ALPHA = 0.05
FAMILY = ("H1", "H2", "H3", "H4", "H5", "H6")
D2_PARAMS: dict[str, Any] = {
    "max_iter": 200,
    "learning_rate": 0.05,
    "max_depth": 3,
    "min_samples_leaf": 50,
    "l2_regularization": 1.0,
    "random_state": 0,
}
D2_FEATURES = (
    "open_rvol",
    "gap_pct",
    "gap_atr",
    "cost_to_risk_r",
    "spread_pct",
    "spy_ret",
    "spy_vol20",
    "rel_strength",
    "minutes_since_open",
    "news_fresh",
    "news_count",
    "results_8k_24h",
    "material_filing_24h",
    "novelty_new",
)
D2_KEEP_PERCENTILE = 30.0

HYPOTHESES: dict[str, str] = {
    "H1": "higher opening relative volume (F1, top vs bottom tercile) -> higher net R",
    "H2": "lower ex-ante cost-to-risk (F3, bottom vs top tercile) -> higher net R",
    "H3": "among no-news signals, top-tercile gap (F2 in ATR units) -> lower net R",
    "H4": "fresh symbol news or a results 8-K within 24 h (F6) -> higher net R",
    "H5": "SPY up from the prior close to the decision (F4) -> higher net R",
    "H6": "equal-weight sign score of H1, H3, H4, H5: score >= +1 vs score <= -1 -> higher net R",
    "H7": "(exploratory) among fresh-news signals, novel news (F7) -> higher net R",
}


def code_hash(package_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(package_dir.glob("*.py")):
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


# -- data ---------------------------------------------------------------------------------------


@dataclass
class Frame:
    """Column store of feature rows (lists aligned by index)."""

    rows: list[dict[str, Any]]

    def col(self, name: str) -> list[Any]:
        return [r[name] for r in self.rows]

    def mask(self, fn: Any) -> np.ndarray:
        return np.array([bool(fn(r)) for r in self.rows])

    def r(self, outcome: str) -> np.ndarray:
        return np.array([float(r[outcome]) for r in self.rows])

    def sessions(self) -> np.ndarray:
        days = sorted({r["session"] for r in self.rows})
        idx = {d: i for i, d in enumerate(days)}
        return np.array([idx[r["session"]] for r in self.rows])

    def subset(self, keep: np.ndarray) -> "Frame":
        return Frame([r for r, k in zip(self.rows, keep, strict=True) if k])


def terciles(values: list[float | None]) -> tuple[float, float]:
    xs = sorted(v for v in values if v is not None and not math.isnan(v))
    if len(xs) < 30:
        raise ValueError("too few values for tercile cut-points")
    return float(np.percentile(xs, 100 / 3)), float(np.percentile(xs, 200 / 3))


# -- statistics ---------------------------------------------------------------------------------


def block_bootstrap_diff(
    r: np.ndarray, sess: np.ndarray, fav: np.ndarray, unf: np.ndarray, rng: np.random.Generator
) -> dict[str, Any]:
    """mean(fav) - mean(unf) with a session-block bootstrap (sufficient statistics)."""
    n_s = int(sess.max()) + 1
    sf = np.bincount(sess, weights=r * fav, minlength=n_s)
    nf = np.bincount(sess, weights=fav.astype(float), minlength=n_s)
    su = np.bincount(sess, weights=r * unf, minlength=n_s)
    nu = np.bincount(sess, weights=unf.astype(float), minlength=n_s)
    point = (sf.sum() / max(nf.sum(), 1)) - (su.sum() / max(nu.sum(), 1))
    w = rng.multinomial(n_s, np.full(n_s, 1.0 / n_s), size=BOOTSTRAP_DRAWS).astype(float)
    mf = (w @ sf) / np.maximum(w @ nf, 1e-9)
    mu = (w @ su) / np.maximum(w @ nu, 1e-9)
    d = mf - mu
    lo, hi = np.percentile(d, [2.5, 97.5])
    return {
        "n_favorable": int(nf.sum()),
        "n_unfavorable": int(nu.sum()),
        "mean_favorable": round(float(sf.sum() / max(nf.sum(), 1)), 5),
        "mean_unfavorable": round(float(su.sum() / max(nu.sum(), 1)), 5),
        "diff": round(float(point), 5),
        "ci95": [round(float(lo), 5), round(float(hi), 5)],
        "p_one_sided": round(float(np.mean(d <= 0.0)), 5),  # predicted direction: diff > 0
        "draws": BOOTSTRAP_DRAWS,
    }


def filter_view(
    r: np.ndarray, sess: np.ndarray, keep: np.ndarray, rng: np.random.Generator
) -> dict[str, Any]:
    """The hypothesis as a filter: keep everything except the unfavorable group."""
    n = len(r)
    per_available = float(r[keep].sum() / n)
    baseline = float(r.mean())
    # Retention-matched random filter: same number kept per session, chosen at random.
    n_s = int(sess.max()) + 1
    by_s = [np.flatnonzero(sess == s) for s in range(n_s)]
    kept_s = [int(keep[ix].sum()) for ix in by_s]
    sims = np.empty(RANDOM_DRAWS)
    for i in range(RANDOM_DRAWS):
        total = 0.0
        for ix, k in zip(by_s, kept_s, strict=True):
            if k:
                total += r[rng.permutation(ix)[:k]].sum()
        sims[i] = total / n
    return {
        "retention": round(float(keep.mean()), 5),
        "r_per_available_signal": round(per_available, 5),
        "baseline_r_per_signal": round(baseline, 5),
        "improvement_per_available_signal": round(per_available - baseline, 5),
        "matched_random_mean": round(float(sims.mean()), 5),
        "p_vs_matched_random": round(
            float((1 + np.sum(sims >= per_available)) / (1 + RANDOM_DRAWS)), 5
        ),
    }


def holm(pvals: dict[str, float]) -> dict[str, float]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    out: dict[str, float] = {}
    running = 0.0
    for i, (k, p) in enumerate(items):
        adj = min(1.0, (m - i) * p)
        running = max(running, adj)
        out[k] = round(running, 5)
    return out


# -- hypotheses ---------------------------------------------------------------------------------


@dataclass
class Cuts:
    rvol: tuple[float, float]
    cost: tuple[float, float]
    gap_nonews: tuple[float, float]

    def as_dict(self) -> dict[str, Any]:
        return {
            "open_rvol": self.rvol,
            "cost_to_risk_r": self.cost,
            "gap_atr_no_news": self.gap_nonews,
        }


def cut_points(screen: Frame) -> Cuts:
    nonews = screen.subset(~screen.mask(lambda r: r["news_fresh"]))
    return Cuts(
        terciles(screen.col("open_rvol")),
        terciles(screen.col("cost_to_risk_r")),
        terciles(nonews.col("gap_atr")),
    )


def _has_news(r: dict[str, Any]) -> bool:
    return bool(r["news_fresh"]) or bool(r["results_8k_24h"])


def groups(f: Frame, c: Cuts) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """(favorable, unfavorable) masks per hypothesis."""

    def v(name: str) -> np.ndarray:
        return np.array([math.nan if r[name] is None else float(r[name]) for r in f.rows])

    rvol, cost, gap = v("open_rvol"), v("cost_to_risk_r"), v("gap_atr")
    news = f.mask(_has_news)
    spy_up = np.array([r["spy_ret"] is not None and r["spy_ret"] > 0 for r in f.rows])
    spy_known = np.array([r["spy_ret"] is not None for r in f.rows])
    with np.errstate(invalid="ignore"):
        g: dict[str, tuple[np.ndarray, np.ndarray]] = {
            "H1": (rvol >= c.rvol[1], rvol <= c.rvol[0]),
            "H2": (cost <= c.cost[0], cost >= c.cost[1]),
            "H3": ((~news) & (gap < c.gap_nonews[1]), (~news) & (gap >= c.gap_nonews[1])),
            "H4": (news, ~news),
            "H5": (spy_up, spy_known & ~spy_up),
        }
        score = (
            (rvol >= c.rvol[1]).astype(int)
            - (rvol <= c.rvol[0]).astype(int)
            - ((~news) & (gap >= c.gap_nonews[1])).astype(int)
            + news.astype(int)
            + np.where(spy_known, np.where(spy_up, 1, -1), 0)
        )
    g["H6"] = (score >= 1, score <= -1)
    fresh = f.mask(lambda r: r["news_fresh"])
    novel = f.mask(lambda r: r["novelty_new"] is True)
    g["H7"] = (fresh & novel, fresh & ~novel)
    return g


def run_hypotheses(frame: Frame, cuts: Cuts, outcome: str, seed: int) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    r, sess = frame.r(outcome), frame.sessions()
    out: dict[str, Any] = {}
    for h, (fav, unf) in groups(frame, cuts).items():
        stat = block_bootstrap_diff(r, sess, fav, unf, rng)
        stat["as_filter_drop_unfavorable"] = filter_view(r, sess, ~unf, rng)
        out[h] = stat
    return out


# -- D2: walk-forward gradient boosting ---------------------------------------------------------


def _matrix(frame: Frame) -> np.ndarray:
    def val(x: Any) -> float:
        if x is None:
            return math.nan
        if isinstance(x, bool):
            return float(x)
        return float(x)

    return np.array([[val(r[k]) for k in D2_FEATURES] for r in frame.rows], dtype=float)


def d2_fit_predict(train: Frame, test: Frame, outcome: str) -> tuple[np.ndarray, float]:
    from sklearn.ensemble import HistGradientBoostingClassifier

    x_tr, y_tr = _matrix(train), train.r(outcome) > 0
    model = HistGradientBoostingClassifier(**D2_PARAMS)
    model.fit(x_tr, y_tr)
    threshold = float(np.percentile(model.predict_proba(x_tr)[:, 1], D2_KEEP_PERCENTILE))
    return model.predict_proba(_matrix(test))[:, 1], threshold


def run_d2(frame: Frame, outcome: str, seed: int) -> dict[str, Any]:
    rng = np.random.default_rng(seed + 1)
    folds = sorted({r["fold"] for r in frame.rows})
    out: dict[str, Any] = {
        "params": D2_PARAMS,
        "features": list(D2_FEATURES),
        "keep_percentile": D2_KEEP_PERCENTILE,
    }

    def evaluate(test: Frame, p: np.ndarray, thr: float) -> dict[str, Any]:
        r, sess = test.r(outcome), test.sessions()
        keep = p >= thr
        stat = block_bootstrap_diff(r, sess, keep, ~keep, rng)
        stat["as_filter_drop_unfavorable"] = filter_view(r, sess, keep, rng)
        stat["threshold"] = round(thr, 5)
        return stat

    rolling = {}
    for k in folds[1:]:
        train = frame.subset(np.array([r["fold"] < k for r in frame.rows]))
        test = frame.subset(np.array([r["fold"] == k for r in frame.rows]))
        p, thr = d2_fit_predict(train, test, outcome)
        rolling[str(k)] = evaluate(test, p, thr)
    out["rolling_by_fold"] = rolling
    train = frame.subset(np.array([r["fold"] in SCREEN_FOLDS for r in frame.rows]))
    test = frame.subset(np.array([r["fold"] in CONFIRM_FOLDS for r in frame.rows]))
    p, thr = d2_fit_predict(train, test, outcome)
    out["train_1_3_test_4_6"] = evaluate(test, p, thr)
    return out


# -- the protocol -------------------------------------------------------------------------------


def run_protocol(rows: list[dict[str, Any]], package_dir: Path) -> dict[str, Any]:
    frame = Frame(rows)
    screen = frame.subset(np.array([r["fold"] in SCREEN_FOLDS for r in rows]))
    confirm = frame.subset(np.array([r["fold"] in CONFIRM_FOLDS for r in rows]))
    cuts = cut_points(screen)
    report: dict[str, Any] = {
        "protocol": PROTOCOL_VERSION,
        "code_sha256": code_hash(package_dir),
        "hypotheses": HYPOTHESES,
        "signals": {
            "total": len(rows),
            "screening": len(screen.rows),
            "confirmation": len(confirm.rows),
            "sessions_screening": int(screen.sessions().max()) + 1,
            "sessions_confirmation": int(confirm.sessions().max()) + 1,
        },
        "cut_points_from_screening_half": cuts.as_dict(),
        "bootstrap": {
            "draws": BOOTSTRAP_DRAWS,
            "random_draws": RANDOM_DRAWS,
            "seed": SEED,
            "alpha": ALPHA,
        },
    }
    for outcome in ("net_r", "gross_r"):
        s_res = run_hypotheses(screen, cuts, outcome, SEED)
        c_res = run_hypotheses(confirm, cuts, outcome, SEED + 7)
        adj = holm({h: s_res[h]["p_one_sided"] for h in FAMILY})
        verdicts = {}
        for h in HYPOTHESES:
            screen_ok = (
                (adj.get(h, s_res[h]["p_one_sided"]) < ALPHA)
                if h in FAMILY
                else s_res[h]["p_one_sided"] < ALPHA
            )
            confirm_ok = (
                c_res[h]["p_one_sided"] < ALPHA and c_res[h]["diff"] > 0 and s_res[h]["diff"] > 0
            )
            verdicts[h] = (
                "supported"
                if screen_ok and confirm_ok
                else "screen_only"
                if screen_ok
                else "confirm_only"
                if confirm_ok
                else "not_supported"
            ) + ("" if h in FAMILY else " (exploratory)")
        report[outcome] = {
            "screening": s_res,
            "holm_adjusted_screening_p": adj,
            "confirmation": c_res,
            "verdicts": verdicts,
            "d2_gradient_boosting": run_d2(frame, outcome, SEED),
        }
    return report


def summarize(report: dict[str, Any]) -> list[str]:
    lines = []
    for outcome in ("net_r", "gross_r"):
        blk = report[outcome]
        lines.append(f"== {outcome}")
        for h in report["hypotheses"]:
            s, c = blk["screening"][h], blk["confirmation"][h]
            adj = blk["holm_adjusted_screening_p"].get(h)
            holm_txt = "" if adj is None else f" holm {adj:.4f}"
            lines.append(
                f"{h:3s} {blk['verdicts'][h]:<28s} screen {s['diff']:+.4f} CI {s['ci95']}"
                f" p {s['p_one_sided']:.4f}{holm_txt} | confirm {c['diff']:+.4f} CI {c['ci95']}"
                f" p {c['p_one_sided']:.4f} | n {s['n_favorable']}/{s['n_unfavorable']}"
                f" -> {c['n_favorable']}/{c['n_unfavorable']}"
            )
        d2 = blk["d2_gradient_boosting"]["train_1_3_test_4_6"]
        fv = d2["as_filter_drop_unfavorable"]
        lines.append(
            f"D2  train 1-3 -> test 4-6: kept-vs-vetoed {d2['diff']:+.4f} CI {d2['ci95']}"
            f" p {d2['p_one_sided']:.4f}; retention {fv['retention']:.3f};"
            f" R/available {fv['r_per_available_signal']:+.4f} vs A"
            f" {fv['baseline_r_per_signal']:+.4f}; p vs random {fv['p_vs_matched_random']:.4f}"
        )
        for k, v in blk["d2_gradient_boosting"]["rolling_by_fold"].items():
            f2 = v["as_filter_drop_unfavorable"]
            lines.append(
                f"    rolling fold {k}: diff {v['diff']:+.4f} p {v['p_one_sided']:.4f}"
                f" retention {f2['retention']:.3f} R/avail {f2['r_per_available_signal']:+.4f}"
                f" vs {f2['baseline_r_per_signal']:+.4f}"
            )
    return lines


def pooled_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Outcome-free descriptives of the feature table (coverage and distributions)."""
    out: dict[str, Any] = {}
    for k in (
        "open_rvol",
        "gap_pct",
        "gap_atr",
        "cost_to_risk_r",
        "spy_ret",
        "spy_vol20",
        "rel_strength",
        "novelty_sim",
        "pm_rvol",
        "pm_ret",
        "minutes_since_open",
    ):
        xs = [float(r[k]) for r in rows if r[k] is not None]
        if xs:
            out[k] = {
                "n": len(xs),
                "p10": round(float(np.percentile(xs, 10)), 4),
                "p50": round(float(np.percentile(xs, 50)), 4),
                "p90": round(float(np.percentile(xs, 90)), 4),
                "mean": round(statistics.fmean(xs), 4),
            }
    for k in ("news_fresh", "results_8k_24h", "material_filing_24h", "novelty_new"):
        vals = [r[k] for r in rows if r[k] is not None]
        out[k] = {
            "n_known": len(vals),
            "share_true": round(sum(bool(v) for v in vals) / len(vals), 4) if vals else None,
        }
    by_fold: dict[int, int] = defaultdict(int)
    for r in rows:
        by_fold[int(r["fold"])] += 1
    out["rows_by_fold"] = dict(sorted(by_fold.items()))
    out["benchmarks"] = dict(
        sorted(
            defaultdict(
                int,
                {
                    b: sum(1 for r in rows if r["benchmark"] == b)
                    for b in {r["benchmark"] for r in rows}
                },
            ).items()
        )
    )
    return out


__all__ = ["PROTOCOL_VERSION", "code_hash", "date", "pooled_summary", "run_protocol", "summarize"]
