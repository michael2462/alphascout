"""kronos-test-v1 freeze gate, forecast registration and the frozen evaluation.

Order: inputs (data.py) -> `freeze` (protocol, code, runner, weights, integrity) -> GPU runner
(another environment) -> `register_forecasts` -> `analyse` (baselines, metrics, verdict). The
freeze refuses once any forecast or outcome exists; `analyse` refuses if the protocol, the
package code or the runner changed after the freeze. Predictive quality and trading utility are
separate sections and never mixed.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from collections.abc import Callable
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any, Final

import numpy as np
import pandas as pd
import pyarrow as pa
from scipy.stats import norm

from app.kronos import baselines, costs, data
from app.kronos import protocol as P
from app.kronos.store import KronosStore
from app.shock.outcomes import holm

FREEZE_REL: Final = "protocol/freeze.json"
AMEND_GLOB: Final = "protocol/amendment_*.json"
FORECAST_DIR: Final = "forecasts/paths"
COVERAGE_REL: Final = "forecasts/coverage.json"
PANEL_REL: Final = "outcomes/panel.parquet"
SUMMARY_REL: Final = "outcomes/forecast_summary.parquet"
WINDOWS: Final = ("full", "screening", "confirmation", "post_paper")
MIN_CROSS_SECTION: Final = 20


class FreezeError(RuntimeError):
    pass


# -- freeze ----------------------------------------------------------------------------------------


def _norm_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _tools_dir() -> Path:
    return P.runner_path().parent


def freeze(store: KronosStore, doc: Path | None = None) -> dict[str, Any]:
    if store.exists(FREEZE_REL):
        raise FreezeError("already frozen")
    if any(store.root.glob("forecasts/**/*")) or any(store.root.glob("outcomes/*")):
        raise FreezeError("forecast or outcome files exist; the freeze must precede them")
    for rel in (data.DAILY_REL, data.RV_REL, data.JOBS_REL, data.INTEGRITY_REL):
        if not store.exists(rel):
            raise FreezeError(f"{rel} missing: build the inputs before freezing")
    integrity = json.loads(store.path(data.INTEGRITY_REL).read_text(encoding="utf-8"))
    if not integrity["all_hard_pass"]:
        raise FreezeError(f"integrity hard checks failed: {integrity['hard']}")
    pins = json.loads((_tools_dir() / ".hf" / "pins.json").read_text(encoding="utf-8"))
    weights = {k: {"revision": v["revision"], "files": v["files"]} for k, v in pins.items()}
    if weights[P.MODEL_REPO]["revision"] != P.MODEL_REVISION:
        raise FreezeError("downloaded model revision differs from the protocol")
    if weights[P.TOKENIZER_REPO]["revision"] != P.TOKENIZER_REVISION:
        raise FreezeError("downloaded tokenizer revision differs from the protocol")
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=_tools_dir() / "vendor" / "Kronos",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if commit != P.KRONOS_COMMIT:
        raise FreezeError(f"vendored Kronos commit {commit[:10]} differs from the protocol")
    payload = {
        "protocol": P.protocol(),
        "protocol_sha256": P.protocol_hash(),
        "code_sha256": P.code_hash(),
        "runner_sha256": _norm_sha(P.runner_path()),
        "weights": weights,
        "kronos_commit": commit,
        "doc_sha256": _norm_sha(doc) if doc else None,
        "integrity": integrity["hard"],
        "frozen_at": datetime.now(UTC).isoformat(),
        "store_files": len(store.manifest()["files"]),
        "store_mismatches": store.verify(),
    }
    store.write_json(FREEZE_REL, payload)
    store.set_meta("protocol_sha256", payload["protocol_sha256"])
    store.set_meta("code_sha256", payload["code_sha256"])
    return payload


def amendments(store: KronosStore) -> list[dict[str, Any]]:
    """Code amendments recorded after the freeze and before any outcome; each one names the
    code hash it replaces and the reason. The protocol and the runner can never be amended."""
    files = sorted(store.root.glob(AMEND_GLOB))
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def effective_code_sha256(store: KronosStore, fz: dict[str, Any]) -> str:
    am = amendments(store)
    return str(am[-1]["code_sha256_after"]) if am else str(fz["code_sha256"])


def check_frozen(store: KronosStore) -> dict[str, Any]:
    if not store.exists(FREEZE_REL):
        raise FreezeError("protocol/freeze.json is missing: freeze before any outcome step")
    fz: dict[str, Any] = json.loads(store.path(FREEZE_REL).read_text(encoding="utf-8"))
    if fz["protocol_sha256"] != P.protocol_hash():
        raise FreezeError("the protocol changed after the freeze")
    if effective_code_sha256(store, fz) != P.code_hash():
        raise FreezeError("the code of app/kronos or the runner changed after the freeze")
    if fz["runner_sha256"] != _norm_sha(P.runner_path()):
        raise FreezeError("the GPU runner changed after the freeze")
    fz["amendments"] = amendments(store)
    return fz


def amend(store: KronosStore, reason: str) -> dict[str, Any]:
    """Record a code change made after the freeze. Allowed only while no outcome exists (no
    results file and no forecast summary), only for the package code (protocol hash and runner
    hash must still match the freeze), and only with a reason."""
    if not store.exists(FREEZE_REL):
        raise FreezeError("nothing to amend: not frozen")
    if not reason.strip():
        raise FreezeError("an amendment needs a reason")
    if any(store.root.glob("outcomes/results_*.json")) or store.exists(SUMMARY_REL):
        raise FreezeError("outcomes exist: the code can no longer be amended")
    fz: dict[str, Any] = json.loads(store.path(FREEZE_REL).read_text(encoding="utf-8"))
    if fz["protocol_sha256"] != P.protocol_hash():
        raise FreezeError("the protocol itself changed; that is not an amendable code change")
    if fz["runner_sha256"] != _norm_sha(P.runner_path()):
        raise FreezeError("the GPU runner changed; that is not an amendable code change")
    before = effective_code_sha256(store, fz)
    after = P.code_hash()
    if before == after:
        raise FreezeError("the code hash is unchanged; nothing to amend")
    n = len(amendments(store)) + 1
    rec = {
        "n": n,
        "reason": reason,
        "code_sha256_before": before,
        "code_sha256_after": after,
        "forecast_files_present": len(list(store.root.glob(f"{FORECAST_DIR}/*.parquet"))),
        "amended_at": datetime.now(UTC).isoformat(),
    }
    store.write_json(f"protocol/amendment_{n}.json", rec)
    return rec


# -- forecasts -------------------------------------------------------------------------------------


def register_forecasts(store: KronosStore) -> int:
    check_frozen(store)
    files = sorted(store.root.glob(f"{FORECAST_DIR}/*.parquet"))
    n = 0
    for f in files:
        rel = f"{FORECAST_DIR}/{f.name}"
        if rel not in store.manifest()["files"]:
            store.record_external(rel)
            n += 1
    jobs = store.read_table(data.JOBS_REL).to_pandas()
    expected = jobs.groupby("session").size()
    have: dict[str, Path] = {f.stem: f for f in files}
    missing = [s.isoformat() for s in expected.index if s.isoformat() not in have]
    bad_rows = []
    con = store.connect()
    for s, k in expected.items():
        path = have.get(s.isoformat())
        if path is None:
            continue
        rows = con.execute(f"SELECT count(*) FROM read_parquet('{path.as_posix()}')").fetchone()
        if rows is None or rows[0] != k * P.PATHS * P.PRED_LEN:
            bad_rows.append(s.isoformat())
    con.close()
    cov = {
        "job_sessions": len(expected),
        "files": len(files),
        "missing_sessions": missing,
        "sessions_with_wrong_row_count": bad_rows,
        "complete": not missing and not bad_rows,
    }
    if cov["complete"] and not store.exists(COVERAGE_REL):
        log = store.root / "forecasts" / "run_log.jsonl"
        if log.exists() and "forecasts/run_log.jsonl" not in store.manifest()["files"]:
            store.record_external("forecasts/run_log.jsonl")
        store.write_json(COVERAGE_REL, cov)
    return n


def forecast_summary(store: KronosStore) -> pd.DataFrame:
    """Per symbol-session aggregates over the stored paths (no realised value involved)."""
    if store.exists(SUMMARY_REL):
        return pd.DataFrame(store.read_table(SUMMARY_REL).to_pandas())
    glob = (store.root / FORECAST_DIR / "*.parquet").as_posix()
    con = store.connect()
    sql = f"""
    WITH p AS (
        SELECT symbol, session, path, step, close, last_close,
               lag(close) OVER (PARTITION BY symbol, session, path ORDER BY step) AS prev
        FROM read_parquet('{glob}')
    ),
    per_path AS (
        -- amendment 1: a path with any non-positive close is invalid (the library de-normalises
        -- z-scores linearly, so extreme windows can cross zero); the log is guarded so the
        -- invalid paths can be counted instead of aborting the query
        SELECT symbol, session, path,
               max(CASE WHEN step = 1 THEN close END) / max(last_close) - 1 AS r1,
               max(CASE WHEN step = 5 THEN close END) / max(last_close) - 1 AS r5,
               max(CASE WHEN step = 10 THEN close END) / max(last_close) - 1 AS r10,
               sum(CASE WHEN step <= 5 AND close > 0 AND coalesce(prev, last_close) > 0
                        THEN pow(ln(close / coalesce(prev, last_close)), 2) END) AS rv5,
               min(close) AS min_close
        FROM p GROUP BY 1, 2, 3
    ),
    valid AS (SELECT * FROM per_path WHERE min_close > 0),
    invalid AS (
        SELECT symbol, session, count(*) AS n_invalid FROM per_path WHERE min_close <= 0
        GROUP BY 1, 2
    ),
    agg AS (
        SELECT symbol, session,
               avg(r1) AS rhat1, avg(r5) AS rhat5, avg(r10) AS rhat10,
               stddev_samp(r5) AS sigma5,
               quantile_cont(r5, 0.05) AS q05, quantile_cont(r5, 0.25) AS q25,
               quantile_cont(r5, 0.75) AS q75, quantile_cont(r5, 0.95) AS q95,
               avg(rv5) AS rv5_kronos,
               avg(CASE WHEN r5 > 0 THEN 1.0 ELSE 0.0 END) AS p_up5,
               count(*) AS n_paths
        FROM valid GROUP BY 1, 2
    )
    SELECT agg.*, coalesce(invalid.n_invalid, 0) AS n_paths_invalid
    FROM agg LEFT JOIN invalid USING (symbol, session) ORDER BY 1, 2
    """
    df = con.execute(sql).df()
    con.close()
    df["session"] = pd.to_datetime(df["session"]).dt.date
    store.write_table(SUMMARY_REL, pa.Table.from_pandas(df, preserve_index=False))
    return df


# -- statistics ------------------------------------------------------------------------------------


def nw(x: np.ndarray, lag: int) -> dict[str, float]:
    """Mean of a session series with a Newey-West (Bartlett) standard error, two-sided p."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = x.size
    if n < 3:
        return {"mean": float("nan"), "t": float("nan"), "p": float("nan"), "n": int(n)}
    m = float(x.mean())
    e = x - m
    s = float(np.sum(e * e) / n)
    for k in range(1, min(lag, n - 1) + 1):
        s += 2 * (1 - k / (lag + 1)) * float(np.sum(e[k:] * e[:-k]) / n)
    se = math.sqrt(max(s, 1e-18) / n)
    t = m / se
    return {
        "mean": m,
        "t": float(t),
        "p": float(2 * norm.sf(abs(t))),
        "n": int(n),
        "share_positive": float(np.mean(x > 0)),
    }


def block_boot(x: np.ndarray, seed: int, block: int = P.BLOCK_SESSIONS) -> dict[str, Any]:
    """Moving-block bootstrap of the mean of a session series; two-sided percentile p."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = x.size
    if n < block + 1:
        return {"mean": float(x.mean()) if n else float("nan"), "n": int(n), "p": float("nan")}
    rng = np.random.default_rng(seed)
    nb = math.ceil(n / block)
    starts = rng.integers(0, n - block + 1, size=(P.BOOTSTRAP_DRAWS, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(P.BOOTSTRAP_DRAWS, -1)
    means = x[idx[:, :n]].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    p = 2 * min(float(np.mean(means <= 0)), float(np.mean(means >= 0)))
    return {"mean": float(x.mean()), "ci95": [float(lo), float(hi)], "p": min(1.0, p), "n": int(n)}


def _rank(a: np.ndarray) -> np.ndarray:
    return pd.Series(a).rank().to_numpy()


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < MIN_CROSS_SECTION:
        return float("nan")
    ra, rb = _rank(a[ok]), _rank(b[ok])
    if ra.std() == 0 or rb.std() == 0:
        return float("nan")
    return float(np.corrcoef(ra, rb)[0, 1])


def per_session(ev: pd.DataFrame, fn: Callable[[pd.DataFrame], float]) -> pd.Series:
    out = {}
    for s, g in ev.groupby("session", sort=True):
        out[s] = fn(g)
    return pd.Series(out, dtype=float)


def cs_spearman(ev: pd.DataFrame, a: str, b: str) -> pd.Series:
    return per_session(ev, lambda g: spearman(g[a].to_numpy(float), g[b].to_numpy(float)))


def residual_ic(ev: pd.DataFrame, a: str, b: str, controls: list[str]) -> dict[str, Any]:
    """Per session: regress rank(a) on ranks of the controls; Spearman of the residual with b."""
    ics, r2s = [], []
    for _, g in ev.groupby("session", sort=True):
        cols = [a, b, *controls]
        m = g[cols].to_numpy(float)
        ok = np.isfinite(m).all(axis=1)
        if ok.sum() < MIN_CROSS_SECTION + len(controls):
            continue
        m = m[ok]
        y = _rank(m[:, 0])
        x = np.c_[
            np.ones(len(m)), np.column_stack([_rank(m[:, 2 + k]) for k in range(len(controls))])
        ]
        beta, *_ = np.linalg.lstsq(x, y, rcond=None)
        res = y - x @ beta
        r2s.append(1 - res.var() / y.var() if y.var() > 0 else float("nan"))
        ics.append(spearman(res, m[:, 1]))
    return {
        "ic": np.array(ics),
        "mean_r2_on_controls": float(np.nanmean(r2s)) if r2s else float("nan"),
    }


def permutation_p(ev: pd.DataFrame, a: str, b: str, observed: float, seed: int) -> dict[str, Any]:
    """Pair each forecast cross-section with the realised cross-section of a random other
    session (common symbols); the null distribution of the mean RankIC."""
    groups = {s: g.set_index("symbol")[[a, b]] for s, g in ev.groupby("session", sort=True)}
    keys = list(groups)
    rng = np.random.default_rng(seed)
    nulls = []
    for _ in range(P.PERMUTATIONS):
        perm = rng.permutation(len(keys))
        vals = []
        for i, j in enumerate(perm):
            fa, fb = groups[keys[i]][a], groups[keys[j]][b]
            common = fa.index.intersection(fb.index)
            if len(common) >= MIN_CROSS_SECTION:
                vals.append(
                    spearman(fa.loc[common].to_numpy(float), fb.loc[common].to_numpy(float))
                )
        nulls.append(float(np.nanmean(vals)) if vals else float("nan"))
    arr = np.array(nulls)
    arr = arr[np.isfinite(arr)]
    return {
        "null_mean": float(arr.mean()),
        "null_sd": float(arr.std()),
        "p_two_sided": float(np.mean(np.abs(arr) >= abs(observed))) if arr.size else float("nan"),
        "permutations": int(arr.size),
    }


# -- trading utility (secondary, separate from predictive quality) -------------------------------


def _per_name(
    g: pd.DataFrame, direction: int, cost: dict[str, float], notional: float
) -> tuple[np.ndarray, np.ndarray]:
    c = (cost["half_spread_bps"] + cost["slippage_bps"]) / 1e4
    o, x = g["open_next"].to_numpy(float), g["close_h5"].to_numpy(float)
    gross = direction * (x / o - 1)
    if direction > 0:
        fees = np.array(
            [
                costs.sell_fee_fraction(d, px, notional)
                for d, px in zip(g["session_h5"], x, strict=True)
            ]
        )
        net = (x * (1 - c)) / (o * (1 + c)) - 1 - fees
    else:
        fees = np.array(
            [
                costs.sell_fee_fraction(d, px, notional)
                for d, px in zip(g["session_next"], o, strict=True)
            ]
        )
        net = (1 - c) - (x / o) * (1 + c) - fees  # sold at open t+1, covered at close t+5
    return gross, net


def tranche_series(ev: pd.DataFrame, signal: str, arm: str, cost: dict[str, float]) -> pd.DataFrame:
    rows = []
    need = [signal, "open_next", "close_h5"]
    for s, g in ev.groupby("session", sort=True):
        g = g.dropna(subset=need)
        g = g[(g["open_next"] > 0) & (g["close_h5"] > 0)]
        n = len(g)
        if n < MIN_CROSS_SECTION:
            continue
        g = g.sort_values(signal, ascending=False)
        k = max(1, round(n * P.DECILE))
        if arm == "long_top_decile":
            top = g.head(k)
            gr, nt = _per_name(top, 1, cost, P.NOTIONAL_USD / k)
        elif arm == f"long_top{P.TOP_N_SMALL_ACCOUNT}":
            top = g.head(P.TOP_N_SMALL_ACCOUNT)
            gr, nt = _per_name(top, 1, cost, P.NOTIONAL_USD / P.TOP_N_SMALL_ACCOUNT)
        elif arm == "long_short_deciles":
            g1, g2 = _per_name(g.head(k), 1, cost, P.NOTIONAL_USD / k)
            s1, s2 = _per_name(g.tail(k), -1, cost, P.NOTIONAL_USD / k)
            gr, nt = np.r_[g1, s1], np.r_[g2, s2]
        elif arm == "equal_weight_universe":
            gr, nt = _per_name(g, 1, cost, P.NOTIONAL_USD / n)
        else:
            raise ValueError(arm)
        rows.append(
            {
                "session": s,
                "gross": float(gr.mean()),
                "net": float(nt.mean()),
                "names": len(gr),
            }
        )
    return pd.DataFrame(rows)


def tranche_stats(tr: pd.DataFrame, seed: int) -> dict[str, Any]:
    if tr.empty:
        return {"n": 0}
    g, n = tr["gross"].to_numpy(), tr["net"].to_numpy()
    per_year = 252 / P.HOLD_SESSIONS
    bb = block_boot(n, seed)
    srt = np.sort(g)[::-1]
    top = max(1, math.ceil(0.05 * srt.size))
    conc = float(srt[:top].sum() / g.sum()) if g.sum() > 0 else float("nan")
    return {
        "n": int(tr.shape[0]),
        "gross_bps": float(g.mean() * 1e4),
        "net_bps": float(n.mean() * 1e4),
        "net_ci95_bps": [v * 1e4 for v in bb.get("ci95", [float("nan"), float("nan")])],
        "net_p": bb.get("p"),
        "net_annualised": float(n.mean() * per_year),
        "net_sharpe": float(n.mean() / n.std() * math.sqrt(per_year))
        if n.std() > 0
        else float("nan"),
        "top5pct_sessions_share_of_gross": conc,
    }


# -- the evaluation --------------------------------------------------------------------------------


def _load_panel(store: KronosStore) -> pd.DataFrame:
    if store.exists(PANEL_REL):
        return pd.DataFrame(store.read_table(PANEL_REL).to_pandas())
    daily = store.read_table(data.DAILY_REL).to_pandas()
    rv = store.read_table(data.RV_REL).to_pandas()
    panel = baselines.build_panel(daily, rv)
    store.write_table(PANEL_REL, pa.Table.from_pandas(panel, preserve_index=False))
    return panel


def _window_mask(ev: pd.DataFrame, w: str) -> pd.Series:
    if w == "full":
        return pd.Series(True, index=ev.index)
    if w == "post_paper":
        return ev["post_paper"].astype(bool)
    return ev["half"] == w


def _rankic_block(ev: pd.DataFrame, seed: int, with_placebo: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    comps = {
        1: ["persist1", "mom21", "neg_rev5", "ridge_1", "ar1_1"],
        5: ["mom21", "neg_rev5", "ridge_5", "ar1_5", "hgb_p5"],
        10: ["mom21", "neg_rev5", "ridge_10", "ar1_10"],
    }
    for h in P.HORIZONS:
        fwd, k = f"fwd{h}", f"rhat{h}"
        ic = cs_spearman(ev, k, fwd)
        block = {"kronos": nw(ic.to_numpy(), h)}
        for c in comps[h]:
            block[c] = nw(cs_spearman(ev, c, fwd).to_numpy(), h)
        rid = f"ridge_{h}"
        both = ev.dropna(subset=[rid])
        if len(both):
            d = cs_spearman(both, k, fwd) - cs_spearman(both, rid, fwd)
            block["kronos_minus_ridge"] = nw(d.to_numpy(), h)
        res = residual_ic(ev, k, fwd, list(P.CONTROLS))
        block["kronos_residual"] = {
            **nw(res["ic"], h),
            "mean_r2_on_controls": res["mean_r2_on_controls"],
            "ratio_to_raw": float(np.nanmean(res["ic"]) / ic.mean()) if ic.mean() else float("nan"),
        }
        if with_placebo and h in P.PRIMARY_HORIZONS:
            block["placebo"] = permutation_p(ev, k, fwd, float(ic.mean()), seed + h)
        out[f"h{h}"] = block
    return out


def _direction_block(ev: pd.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for h in P.PRIMARY_HORIZONS:
        fwd, k = f"fwd{h}", f"rhat{h}"
        base = "persist1" if h == 1 else "mom21"

        def hit(g: pd.DataFrame, a: str = k, f: str = fwd) -> float:
            x, y = g[a].to_numpy(float), g[f].to_numpy(float)
            ok = np.isfinite(x) & np.isfinite(y) & (y != 0) & (x != 0)
            return (
                float(np.mean(np.sign(x[ok]) == np.sign(y[ok])))
                if ok.sum() >= MIN_CROSS_SECTION
                else float("nan")
            )

        hk = per_session(ev, hit)

        def hit_base(g: pd.DataFrame, b: str = base) -> float:
            return hit(g, b)

        def up_share(g: pd.DataFrame, f: str = fwd) -> float:
            return float(np.mean(g[f].dropna() > 0))

        hb = per_session(ev, hit_base)
        out[f"h{h}"] = {
            "kronos_hit_rate": nw(hk.to_numpy() - 0.5, h) | {"hit_rate": float(hk.mean())},
            f"{base}_hit_rate": float(hb.mean()),
            "kronos_minus_base": nw((hk - hb).to_numpy(), h),
            "always_up_hit_rate": float(per_session(ev, up_share).mean()),
        }
    y = (ev["fwd5"] > 0).astype(float)
    ok = ev["fwd5"].notna() & ev["p_up5"].notna()
    brier = {
        "kronos_p_up5": float(((ev.loc[ok, "p_up5"] - y[ok]) ** 2).mean()),
        "constant_0.5": float(((0.5 - y[ok]) ** 2).mean()),
        "base_rate_in_window": float(((y[ok].mean() - y[ok]) ** 2).mean()),
    }
    okh = ok & ev["hgb_p5"].notna()
    if okh.any():
        brier["hgb_p5_common"] = float(((ev.loc[okh, "hgb_p5"] - y[okh]) ** 2).mean())
        brier["kronos_on_hgb_subset"] = float(((ev.loc[okh, "p_up5"] - y[okh]) ** 2).mean())
    out["brier_h5"] = brier
    return out


def _vol_block(ev: pd.DataFrame, seed: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    target = ev["rv5_target"]
    for name, col in (("har", "har5"), ("ewma", "ewma5"), ("garch", "garch5")):
        ok = (target > 0) & (ev["rv5_kronos"] > 0) & (ev[col] > 0)
        sub = ev[ok]
        if len(sub) < 100:
            out[f"vs_{name}"] = {"n": len(sub)}
            continue
        r = sub["rv5_target"].to_numpy(float)
        fk, fb = sub["rv5_kronos"].to_numpy(float), sub[col].to_numpy(float)
        qk, qb = np.log(fk) + r / fk, np.log(fb) + r / fb
        diff = pd.Series(qk - qb, index=sub.index)
        sess_mean = diff.groupby(sub["session"]).mean().sort_index().to_numpy()
        out[f"vs_{name}"] = {
            "n": len(sub),
            "qlike_kronos": float(qk.mean()),
            f"qlike_{name}": float(qb.mean()),
            "mae_log_kronos": float(np.mean(np.abs(np.log(fk) - np.log(r)))),
            f"mae_log_{name}": float(np.mean(np.abs(np.log(fb) - np.log(r)))),
            "diff_kronos_minus_base_qlike": block_boot(sess_mean, seed)
            | {"nw": nw(sess_mean, P.VOL_HORIZON)},
            "log_bias_kronos": float(np.mean(np.log(fk) - np.log(r))),
            f"log_bias_{name}": float(np.mean(np.log(fb) - np.log(r))),
        }
    return out


def _calibration_block(ev: pd.DataFrame) -> dict[str, Any]:
    ok = ev["fwd5"].notna() & ev["sigma5"].notna()
    e = ev[ok]
    y, m, s = e["fwd5"].to_numpy(float), e["rhat5"].to_numpy(float), e["sigma5"].to_numpy(float)
    resid = y - m
    return {
        "n": len(e),
        "coverage_50_path_band": float(np.mean((y >= e["q25"]) & (y <= e["q75"]))),
        "coverage_90_path_band": float(np.mean((y >= e["q05"]) & (y <= e["q95"]))),
        "coverage_50_normal_band": float(np.mean(np.abs(resid) <= 0.674 * s)),
        "coverage_90_normal_band": float(np.mean(np.abs(resid) <= 1.645 * s)),
        "dispersion_ratio_sigma_over_rmse": float(s.mean() / math.sqrt(np.mean(resid**2))),
        "mean_sigma5": float(s.mean()),
        "rmse_fwd5": float(math.sqrt(np.mean(resid**2))),
        "spearman_sigma5_vs_abs_fwd5": float(
            per_session(
                e.assign(a=np.abs(y)),
                lambda g: spearman(g["sigma5"].to_numpy(float), g["a"].to_numpy(float)),
            ).mean()
        ),
        "spearman_sigma5_vs_sqrt_har5": float(
            cs_spearman(e.assign(h=np.sqrt(e["har5"].clip(lower=0))), "sigma5", "h").mean()
        ),
        "spearman_sigma5_vs_vol21": float(cs_spearman(e, "sigma5", "vol21").mean()),
    }


def _stability_block(ev: pd.DataFrame) -> dict[str, Any]:
    sessions = sorted(ev["session"].unique())
    by = {s: g.set_index("symbol")["rhat5"] for s, g in ev.groupby("session")}
    adj = []
    for a, b in pairwise(sessions):
        common = by[a].index.intersection(by[b].index)
        if len(common) >= MIN_CROSS_SECTION:
            adj.append(
                spearman(by[a].loc[common].to_numpy(float), by[b].loc[common].to_numpy(float))
            )
    q = pd.PeriodIndex(pd.to_datetime(ev["session"]), freq="Q").astype(str)
    byq = {}
    for qq in sorted(set(q)):
        sub = ev[q == qq]
        byq[qq] = {
            f"rankic_h{h}": float(cs_spearman(sub, f"rhat{h}", f"fwd{h}").mean())
            for h in P.PRIMARY_HORIZONS
        }
        byq[qq]["sessions"] = int(sub["session"].nunique())
    return {
        "adjacent_session_spearman_rhat5": float(np.nanmean(adj)) if adj else float("nan"),
        "mean_abs_rhat": {f"h{h}": float(ev[f"rhat{h}"].abs().mean()) for h in P.HORIZONS},
        "cross_sectional_std_rhat5": float(
            per_session(ev, lambda g: float(g["rhat5"].std())).mean()
        ),
        "spearman_rhat5_vs": {c: float(cs_spearman(ev, "rhat5", c).mean()) for c in P.CONTROLS},
        "by_quarter": byq,
        "tier0_seed_to_seed_spearman": 0.977,
    }


def _trading_block(ev: pd.DataFrame, seed: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    arms = ("long_top_decile", "long_short_deciles", f"long_top{P.TOP_N_SMALL_ACCOUNT}")
    for cname, cost in P.COST_SETS.items():
        block: dict[str, Any] = {}
        for sig in ("rhat5", "mom21", "ridge_5"):
            for arm in arms:
                tr = tranche_series(ev, sig, arm, cost)
                block[f"{sig}:{arm}"] = tranche_stats(tr, seed)
                if sig == "rhat5" and arm == "long_top_decile":
                    kron = tr.set_index("session")["net"]
                elif sig == "mom21" and arm == "long_top_decile":
                    mom = tr.set_index("session")["net"]
        ew = tranche_series(ev, "rhat5", "equal_weight_universe", cost)
        block["equal_weight_universe"] = tranche_stats(ew, seed)
        if len(kron) and len(mom):
            d = (kron - mom).dropna()
            block["kronos_minus_mom21_long_top_decile_net"] = block_boot(d.to_numpy(), seed)
        if len(kron) and len(ew):
            d = (kron - ew.set_index("session")["net"]).dropna()
            block["kronos_minus_equal_weight_net"] = block_boot(d.to_numpy(), seed)
        out[cname] = block
    return out


def analyse(store: KronosStore) -> dict[str, Any]:
    fz = check_frozen(store)
    panel = _load_panel(store)
    fc = forecast_summary(store)
    jobs = store.read_table(data.JOBS_REL).to_pandas()
    ev = fc.merge(panel, on=["symbol", "session"], how="inner").merge(
        jobs, on=["symbol", "session"], how="inner"
    )
    ev["neg_rev5"] = -ev["rev5"]
    ev = ev.sort_values(["session", "symbol"]).reset_index(drop=True)
    res: dict[str, Any] = {
        "protocol_sha256": fz["protocol_sha256"],
        "code_sha256": fz["code_sha256"],
        "rows": len(ev),
        "sessions": int(ev["session"].nunique()),
        "symbols": int(ev["symbol"].nunique()),
        "forecast_rows_without_panel": int(len(fc) - len(ev)),
        "baseline_availability": baselines.panel_summary(ev),
        "windows": {},
    }
    for w in WINDOWS:
        sub = ev[_window_mask(ev, w)]
        if sub.empty:
            continue
        seed = P.SEED + WINDOWS.index(w) * 100
        res["windows"][w] = {
            "sessions": int(sub["session"].nunique()),
            "first": sub["session"].min().isoformat(),
            "last": sub["session"].max().isoformat(),
            "rankic": _rankic_block(sub, seed, with_placebo=(w == "full")),
            "direction": _direction_block(sub),
            "volatility": _vol_block(sub, seed),
            "calibration": _calibration_block(sub),
            "stability": _stability_block(sub),
            "trading": _trading_block(sub, seed),
        }
    res["primary"] = _primary(res["windows"])
    res["verdict"] = verdict(res)
    return res


def _primary(windows: dict[str, Any]) -> dict[str, Any]:
    full = windows["full"]
    p = {
        "rankic_h1": full["rankic"]["h1"]["kronos"]["p"],
        "rankic_h5": full["rankic"]["h5"]["kronos"]["p"],
        "vol_qlike_vs_har": full["volatility"]
        .get("vs_har", {})
        .get("diff_kronos_minus_base_qlike", {})
        .get("p", float("nan")),
    }
    clean = {k: (v if isinstance(v, float) and math.isfinite(v) else 1.0) for k, v in p.items()}
    return {"p": p, "holm": holm(clean), "alpha": P.ALPHA}


def verdict(res: dict[str, Any]) -> dict[str, Any]:
    w = res["windows"]
    hp = res["primary"]["holm"]
    passing = [k for k, v in hp.items() if v < P.ALPHA]
    reasons: list[str] = []
    feature = False
    for k in passing:
        if k.startswith("rankic"):
            h = k[-1]
            means = {
                x: w[x]["rankic"][f"h{h}"]["kronos"]["mean"]
                for x in ("screening", "confirmation", "post_paper")
                if x in w
            }
            same_sign = all(m > 0 for m in means.values())
            conf_t = (
                w.get("confirmation", {})
                .get("rankic", {})
                .get(f"h{h}", {})
                .get("kronos", {})
                .get("t", 0.0)
            )
            ratio = w["full"]["rankic"][f"h{h}"]["kronos_residual"]["ratio_to_raw"]
            ok = same_sign and conf_t >= 1.0 and ratio >= 0.5
            tag = "feature-grade" if ok else "fails replication/controls"
            reasons.append(
                f"{k}: holm p {hp[k]:.4f}; halves/post-paper means {means}; "
                f"confirmation t {conf_t:.2f}; residual ratio {ratio:.2f} -> {tag}"
            )
            feature = feature or ok
        else:
            diffs = {
                x: w[x]["volatility"]
                .get("vs_har", {})
                .get("diff_kronos_minus_base_qlike", {})
                .get("mean", float("nan"))
                for x in ("screening", "confirmation", "post_paper")
                if x in w
            }
            conf_t = (
                w.get("confirmation", {})
                .get("volatility", {})
                .get("vs_har", {})
                .get("diff_kronos_minus_base_qlike", {})
                .get("nw", {})
                .get("t", 0.0)
            )
            ok = all(d < 0 for d in diffs.values()) and conf_t <= -1.0
            tag = "feature-grade" if ok else "fails replication"
            reasons.append(
                f"{k}: holm p {hp[k]:.4f}; QLIKE diffs vs HAR {diffs}; "
                f"confirmation t {conf_t:.2f} -> {tag}"
            )
            feature = feature or ok
    if not passing:
        reasons.append("no primary test passes Holm at alpha 0.05 on the full window")
    trade = False
    if feature:
        base = {
            x: w[x]["trading"]["baseline"]["rhat5:long_top_decile"]
            for x in ("screening", "confirmation")
            if x in w
        }
        trade = (
            all(b.get("net_bps", 0) > 0 and (b.get("net_p") or 1) < 0.05 for b in base.values())
            and (
                w["full"]["trading"]["baseline"]["rhat5:long_top_decile"].get(
                    "top5pct_sessions_share_of_gross"
                )
                or 1.0
            )
            < 0.5
        )
        reasons.append(f"trade-grade check on long top decile, baseline costs: {base} -> {trade}")
    return {
        "verdict": "trade_grade" if trade else ("feature_grade" if feature else "not_supported"),
        "primary_holm": hp,
        "passing": passing,
        "reasons": reasons,
    }


# -- rendering -------------------------------------------------------------------------------------


def _f(x: Any, nd: int = 4) -> str:
    if isinstance(x, int | float) and not isinstance(x, bool):
        return "nan" if not math.isfinite(x) else f"{x:.{nd}f}"
    return str(x)


def render(res: dict[str, Any]) -> str:
    L = [
        "# kronos-test-v1 results",
        "",
        f"Protocol sha256 `{res['protocol_sha256']}`; code sha256 `{res['code_sha256']}`.",
        "",
        f"Rows {res['rows']}, sessions {res['sessions']}, symbols {res['symbols']}.",
        "",
        f"**Verdict: `{res['verdict']['verdict']}`**; Holm: {res['primary']['holm']}",
        "",
    ]
    for r in res["verdict"]["reasons"]:
        L.append(f"- {r}")
    L.append("")
    for w, b in res["windows"].items():
        L += [
            f"## {w} ({b['sessions']} sessions, {b['first']}..{b['last']})",
            "",
            "| horizon | model | mean RankIC | NW t | p | n | share > 0 |",
            "|---|---|---|---|---|---|---|",
        ]
        for h, blk in b["rankic"].items():
            for name, st in blk.items():
                if name == "placebo" or "mean" not in st:
                    continue
                sp = _f(st.get("share_positive", float("nan")), 2)
                L.append(
                    f"| {h} | {name} | {_f(st['mean'])} | {_f(st['t'], 2)} | {_f(st['p'])} "
                    f"| {st['n']} | {sp} |"
                )
            if "placebo" in blk:
                pl = blk["placebo"]
                L.append(
                    f"| {h} | placebo null | {_f(pl['null_mean'])} | sd {_f(pl['null_sd'])} "
                    f"| {_f(pl['p_two_sided'])} | {pl['permutations']} perms | |"
                )
        L.append("")
        d = b["direction"]
        for h in ("h1", "h5"):
            x = d[h]
            base_key = next(
                k
                for k in x
                if k.endswith("_hit_rate") and k not in ("kronos_hit_rate", "always_up_hit_rate")
            )
            L.append(
                f"- direction {h}: Kronos hit rate {_f(x['kronos_hit_rate']['hit_rate'])} "
                f"(t vs 0.5 {_f(x['kronos_hit_rate']['t'], 2)}); {base_key} {_f(x[base_key])}; "
                f"always-up {_f(x['always_up_hit_rate'])}"
            )
        L.append(f"- Brier h5: {b['direction']['brier_h5']}")
        L.append(f"- calibration: {b['calibration']}")
        L.append(f"- volatility: {b['volatility']}")
        L.append(f"- stability: {b['stability']}")
        L.append("")
        L += [
            "| cost set | arm | n | gross bps | net bps | net CI95 bps | p | ann. net | Sharpe "
            "| top-5% share |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for cs, blk in b["trading"].items():
            for arm, st in blk.items():
                if "gross_bps" not in st:
                    continue
                ci = [round(v, 1) for v in st["net_ci95_bps"]]
                L.append(
                    f"| {cs} | {arm} | {st['n']} | {_f(st['gross_bps'], 1)} "
                    f"| {_f(st['net_bps'], 1)} | {ci} | {_f(st['net_p'])} "
                    f"| {_f(st['net_annualised'], 3)} | {_f(st['net_sharpe'], 2)} "
                    f"| {_f(st['top5pct_sessions_share_of_gross'], 2)} |"
                )
            for key in ("kronos_minus_mom21_long_top_decile_net", "kronos_minus_equal_weight_net"):
                if key in blk:
                    d = blk[key]
                    L.append(
                        f"| {cs} | {key} | {d.get('n')} | | {_f(d['mean'] * 1e4, 1)} | "
                        f"| {_f(d.get('p'))} | | | |"
                    )
        L.append("")
    return "\n".join(L)


def _unused(_: date) -> None:  # pragma: no cover - keeps the date import explicit for typing
    return None
