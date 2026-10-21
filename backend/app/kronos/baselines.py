"""Predeclared comparators for kronos-test-v1, computed from the same daily bars and 5-minute
realised variance as the Kronos inputs, strictly chronologically: every fitted model at session
t uses only targets realised by t. The result is one panel (symbol, session) with features,
realised targets and every baseline forecast; Kronos outputs are merged in `outcomes`.

Comparators (protocol section "comparators"): zero and persistence; momentum/reversal/
volatility/dollar-volume controls; pooled expanding ridge per horizon; per-symbol AR(1); the
project's HistGradientBoosting classifier on sign(r5); HAR-RV, EWMA and GARCH(1,1) for the
5-session variance.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.ensemble import HistGradientBoostingClassifier

from app.kronos import protocol as P

FEATURES = list(P.RIDGE_FEATURES)


# -- features and realised targets ---------------------------------------------------------------


def features(daily: pd.DataFrame, rv: pd.DataFrame) -> pd.DataFrame:
    """daily: symbol, session, open, high, low, close, volume, vwap (sorted). rv: symbol,
    session, rv. Returns the panel with features (known at the close of `session`) and realised
    targets (NaN where the future is not stored)."""
    d = daily.sort_values(["symbol", "session"]).reset_index(drop=True).copy()
    g = d.groupby("symbol", sort=False)
    c = d["close"]
    d["r1"] = c / g["close"].shift(1) - 1
    d["rev5"] = c / g["close"].shift(5) - 1
    d["mom21"] = c / g["close"].shift(21) - 1
    d["mom63_5"] = g["close"].shift(5) / g["close"].shift(63) - 1
    d["lr1"] = np.log(c / g["close"].shift(1))
    d["vol21"] = g["r1"].transform(lambda s: s.rolling(21).std())
    d["dollar"] = d["close"] * d["volume"]
    d["dvol21"] = np.log(g["dollar"].transform(lambda s: s.rolling(21).mean()).clip(lower=1.0))
    for h in P.HORIZONS:
        d[f"fwd{h}"] = g["close"].shift(-h) / c - 1
    d["open_next"] = g["open"].shift(-1)
    d["close_h5"] = g["close"].shift(-P.HOLD_SESSIONS)
    d["session_h5"] = g["session"].shift(-P.HOLD_SESSIONS)
    d["session_next"] = g["session"].shift(-1)
    lr2 = d["lr1"] ** 2
    d["rv5_target"] = lr2.groupby(d["symbol"]).transform(
        lambda s: s[::-1].rolling(5).sum()[::-1].shift(-1)
    )
    # EWMA variance known at the close of t (forecast of the next session's variance)
    d["ewma_var"] = g["lr1"].transform(_ewma)
    d["ewma5"] = P.VOL_HORIZON * d["ewma_var"]
    # 5-minute realised variance features
    r = rv[["symbol", "session", "rv", "n_bars"]].copy()
    d = d.merge(r, on=["symbol", "session"], how="left")
    g = d.groupby("symbol", sort=False)
    d["rv5m"] = g["rv"].transform(lambda s: s.rolling(5).mean())
    d["rv22m"] = g["rv"].transform(lambda s: s.rolling(22).mean())
    d["persist1"] = d["r1"]
    return d


def _ewma(lr: pd.Series) -> pd.Series:
    x = lr.to_numpy(dtype=float)
    out = np.full(x.size, np.nan)
    var = np.nan
    lam = P.EWMA_LAMBDA
    for i, v in enumerate(x):
        if np.isnan(v):
            out[i] = var
            continue
        var = v * v if np.isnan(var) else lam * var + (1 - lam) * v * v
        out[i] = var
    return pd.Series(out, index=lr.index)


# -- per-session cross-sectional z-scores ------------------------------------------------------


def zscore_by_session(d: pd.DataFrame, cols: list[str]) -> np.ndarray:
    x = d[cols].to_numpy(dtype=float)
    out = np.full_like(x, np.nan)
    for _, idx in d.groupby("session", sort=False).indices.items():
        block = x[idx]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN columns in a session
            mu = np.nanmean(block, axis=0)
            sd = np.nanstd(block, axis=0)
        sd[sd == 0] = 1.0
        out[idx] = (block - mu) / sd
    return out


# -- expanding pooled fits -----------------------------------------------------------------------


def expanding_fit(
    d: pd.DataFrame,
    x: np.ndarray,
    y: np.ndarray,
    horizon: int,
    fit: Callable[[np.ndarray, np.ndarray], Callable[[np.ndarray], np.ndarray]],
    refit_every: int = P.REFIT_EVERY,
    min_sessions: int = P.MIN_FIT_SESSIONS,
) -> np.ndarray:
    """Predictions for every row: the model is refit every `refit_every` sessions on all rows
    whose target was realised by the fit session (session index <= fit index - horizon), after
    at least `min_sessions` such sessions exist. Rows before the first fit stay NaN."""
    sessions = np.sort(d["session"].unique())
    sidx = {s: i for i, s in enumerate(sessions)}
    row_s = d["session"].map(sidx).to_numpy()
    pred = np.full(len(d), np.nan)
    ok = np.isfinite(x).all(axis=1) & np.isfinite(y)
    model: Callable[[np.ndarray], np.ndarray] | None = None
    last_fit = -(10**9)
    for i in range(len(sessions)):
        if i - horizon + 1 >= min_sessions and i - last_fit >= refit_every:
            train = ok & (row_s <= i - horizon)
            if train.sum() >= 200:
                model = fit(x[train], y[train])
                last_fit = i
        if model is not None:
            rows = (row_s == i) & np.isfinite(x).all(axis=1)
            if rows.any():
                pred[rows] = model(x[rows])
    return pred


def ridge_fit(
    alpha: float,
) -> Callable[[np.ndarray, np.ndarray], Callable[[np.ndarray], np.ndarray]]:
    def fit(x: np.ndarray, y: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
        xa = np.c_[np.ones(len(x)), x]
        pen = alpha * np.eye(xa.shape[1])
        pen[0, 0] = 0.0
        beta = np.linalg.solve(xa.T @ xa + pen, xa.T @ y)
        return lambda z: np.c_[np.ones(len(z)), z] @ beta

    return fit


def har_fit(x: np.ndarray, y: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    """OLS of log target on log features with Duan's smearing correction, returning levels."""
    xa = np.c_[np.ones(len(x)), x]
    beta, *_ = np.linalg.lstsq(xa, y, rcond=None)
    smear = float(np.mean(np.exp(y - xa @ beta)))
    return lambda z: np.exp(np.c_[np.ones(len(z)), z] @ beta) * smear


def hgb_fit(x: np.ndarray, y: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    m = HistGradientBoostingClassifier(**P.HGB_PARAMS)
    m.fit(x, y > 0)
    return lambda z: np.asarray(m.predict_proba(z)[:, 1], dtype=float)


# -- per-symbol models ---------------------------------------------------------------------------


def ar1_forecasts(d: pd.DataFrame) -> dict[str, np.ndarray]:
    """Expanding AR(1) on daily simple returns per symbol (phi from all returns up to t)."""
    out = {f"ar1_{h}": np.full(len(d), np.nan) for h in P.HORIZONS}
    for _, idx in d.groupby("symbol", sort=False).indices.items():
        r = d["r1"].to_numpy()[idx]
        valid = np.isfinite(r)
        n = np.cumsum(valid)
        rr = np.where(valid, r, 0.0)
        s1 = np.cumsum(rr)
        s2 = np.cumsum(rr * rr)
        lagged = np.r_[0.0, rr[:-1]] * (valid & np.r_[False, valid[:-1]])
        s12 = np.cumsum(rr * np.r_[0.0, rr[:-1]] * np.r_[False, valid[:-1]])
        s1l = np.cumsum(lagged)
        mean = s1 / np.maximum(n, 1)
        var = s2 / np.maximum(n, 1) - mean**2
        cov = s12 / np.maximum(n, 1) - mean * (s1l / np.maximum(n, 1))
        phi = np.where((n >= P.AR_MIN_OBS) & (var > 0), cov / np.where(var > 0, var, 1.0), np.nan)
        phi = np.clip(phi, -0.99, 0.99)
        for h in P.HORIZONS:
            mult = sum(phi**k for k in range(1, h + 1))
            out[f"ar1_{h}"][idx] = np.where(valid, mult * rr, np.nan)
    return out


def _garch_nll(params: np.ndarray, r: np.ndarray) -> float:
    omega, alpha, beta = params
    if omega <= 0 or alpha < 0 or beta < 0 or alpha + beta >= 0.999:
        return 1e10
    var = np.empty_like(r)
    var[0] = np.var(r)
    for i in range(1, r.size):
        var[i] = omega + alpha * r[i - 1] ** 2 + beta * var[i - 1]
    var = np.maximum(var, 1e-12)
    return float(0.5 * np.sum(np.log(var) + r * r / var))


def garch_forecasts(d: pd.DataFrame) -> np.ndarray:
    """GARCH(1,1) per symbol on demeaned log returns, refit every GARCH_REFIT_EVERY sessions on
    the expanding history (min GARCH_MIN_OBS), 5-step variance sum forecast from each t."""
    out = np.full(len(d), np.nan)
    for _, idx in d.groupby("symbol", sort=False).indices.items():
        lr = d["lr1"].to_numpy()[idx]
        params: np.ndarray | None = None
        last_fit = -(10**9)
        for i in range(lr.size):
            hist = lr[: i + 1]
            hist = hist[np.isfinite(hist)]
            if hist.size < P.GARCH_MIN_OBS:
                continue
            if i - last_fit >= P.GARCH_REFIT_EVERY:
                r = hist - hist.mean()
                v = np.var(r)
                x0 = np.array([v * 0.05, 0.05, 0.90])
                res = minimize(
                    _garch_nll,
                    x0,
                    args=(r,),
                    method="Nelder-Mead",
                    options={"maxiter": 2000, "xatol": 1e-8, "fatol": 1e-8},
                )
                params = res.x if res.fun < 1e9 else np.array([v * 0.05, 0.05, 0.90])
                last_fit = i
            if params is None:
                continue
            omega, alpha, beta = params
            r = hist - hist.mean()
            var = np.var(r)
            for k in range(1, r.size):
                var = omega + alpha * r[k - 1] ** 2 + beta * var
            # var is the conditional variance of the last observed return; roll forward
            v_next = omega + alpha * r[-1] ** 2 + beta * var
            total, vk = 0.0, v_next
            uncond = omega / max(1 - alpha - beta, 1e-6)
            for _ in range(P.VOL_HORIZON):
                total += vk
                vk = uncond + (alpha + beta) * (vk - uncond)
            out[idx[i]] = total
    return out


# -- the panel ------------------------------------------------------------------------------------


def build_panel(daily: pd.DataFrame, rv: pd.DataFrame) -> pd.DataFrame:
    d = features(daily, rv)
    z = zscore_by_session(d, FEATURES)
    for h in P.HORIZONS:
        d[f"ridge_{h}"] = expanding_fit(d, z, d[f"fwd{h}"].to_numpy(), h, ridge_fit(P.RIDGE_ALPHA))
    d["hgb_p5"] = expanding_fit(d, z, d["fwd5"].to_numpy(), 5, hgb_fit)
    for k, v in ar1_forecasts(d).items():
        d[k] = v
    hx = np.log(d[["rv", "rv5m", "rv22m"]].clip(lower=1e-10).to_numpy())
    hy = np.log(d["rv5_target"].clip(lower=1e-10).to_numpy())
    hx[~np.isfinite(d[["rv", "rv5m", "rv22m"]].to_numpy()).all(axis=1)] = np.nan
    hy[~np.isfinite(d["rv5_target"].to_numpy())] = np.nan
    d["har5"] = expanding_fit(d, hx, hy, P.VOL_HORIZON, har_fit)
    d["garch5"] = garch_forecasts(d)
    return d


def panel_summary(d: pd.DataFrame) -> dict[str, Any]:
    cols = [
        c for c in d.columns if c.startswith(("ridge_", "ar1_", "har", "garch", "hgb", "ewma5"))
    ]
    return {c: int(np.isfinite(d[c].to_numpy(dtype=float)).sum()) for c in cols}
