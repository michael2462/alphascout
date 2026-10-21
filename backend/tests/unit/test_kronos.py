"""kronos-test-v1: protocol and fee schedule, member reconstruction, job windows (missing bars,
eligibility, holdout), the freeze gate, forecast aggregation, the statistics helpers, the
baselines on a synthetic panel, the trading arithmetic and the verdict rules."""

from __future__ import annotations

import json
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.experiments.holdout import DEV_END, DEV_START, HOLDOUT_START
from app.kronos import baselines, costs, data, outcomes
from app.kronos import protocol as P
from app.kronos.store import KronosStore
from app.shock.bars import SCHEMA as DAILY_SCHEMA
from app.shock.outcomes import holm


def test_protocol_and_fees() -> None:
    p = P.protocol()
    assert p["inference"]["paths"] == 10 and p["inference"]["batch_sequences"] == 100
    assert P.BAR_END == DEV_END and date(2024, 6, 30) < P.BAR_START
    assert P.protocol_hash() == P.protocol_hash()
    assert P.runner_path().exists()
    assert costs.sell_fee_fraction(date(2025, 5, 13), 100.0, 1000.0) == pytest.approx(
        27.80 / 1e6 + 10 * 0.000166 / 1000.0
    )
    assert costs.sell_fee_fraction(date(2025, 6, 2), 100.0, 1000.0) == pytest.approx(
        10 * 0.000166 / 1000.0
    )
    assert costs.sell_fee_fraction(date(2026, 4, 6), 100.0, 1000.0) == pytest.approx(
        20.60 / 1e6 + 10 * 0.000195 / 1000.0
    )
    with pytest.raises(costs.FeeScheduleError):
        costs.sell_fee_fraction(date(2026, 6, 1), 100.0, 1000.0)


def test_members_reconstruction_requires_hash(tmp_path: Path) -> None:
    root = tmp_path / "bars" / "provider=alpaca" / "feed=sip" / "tf=5" / "adj=split"
    for s in ("AAA", "SPY"):
        (root / f"symbol={s}").mkdir(parents=True)
    with pytest.raises(RuntimeError):
        data.members(tmp_path)


def _sessions(n: int, start: date = date(2024, 7, 1)) -> list[date]:
    return data.xnys_sessions(start, start + timedelta(days=int(n * 1.6)))[:n]


def _daily_rows(
    symbol: str, sessions: list[date], seed: int, skip: set[date] | None = None
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    px = 100.0
    rows = []
    for s in sessions:
        px *= float(np.exp(rng.normal(0, 0.015)))
        if skip and s in skip:
            continue
        rows.append(
            {
                "symbol": symbol,
                "session": s,
                "open": px * 0.999,
                "high": px * 1.01,
                "low": px * 0.99,
                "close": px,
                "volume": 1e6,
                "trade_count": 1000,
                "vwap": px,
                "adj": "split",
            }
        )
    return rows


def _store_with_bars(tmp_path: Path, rows: list[dict[str, Any]]) -> KronosStore:
    store = KronosStore(tmp_path)
    store.write_table(data.DAILY_REL, pa.Table.from_pylist(rows, schema=DAILY_SCHEMA))
    return store


def test_jobs_require_complete_window_eligibility_and_dev_range(tmp_path: Path) -> None:
    sessions = data.xnys_sessions(date(2024, 7, 1), date(2025, 6, 30))
    first_dev = next(s for s in sessions if s >= DEV_START)
    gap = sessions[sessions.index(first_dev) + 10]
    rows = _daily_rows("AAA", sessions, 1) + _daily_rows("BBB", sessions, 2, skip={gap})
    rows += _daily_rows("FIG", sessions, 3)  # eligible only from 2025-07-31 (integrity registry)
    store = _store_with_bars(tmp_path, rows)
    info = data.build_jobs(store)
    jobs = store.read_table(data.JOBS_REL).to_pandas()
    assert info["symbols"] == 3
    assert set(jobs["symbol"]) == {"AAA", "BBB"}
    assert jobs["session"].min() >= DEV_START and jobs["session"].max() < HOLDOUT_START
    # the first forecast session needs 90 bars from 2024-07-01: not the first dev session
    assert jobs["session"].min() > first_dev
    # BBB loses every window that spans the missing bar (90 sessions), then returns
    bbb = jobs[jobs["symbol"] == "BBB"]["session"]
    assert gap not in set(bbb) and all(
        s < gap or (sessions.index(s) - sessions.index(gap)) >= P.LOOKBACK for s in bbb
    )
    assert set(jobs["half"]) <= {"screening", "confirmation"}


def test_freeze_requires_inputs_and_blocks_after_forecasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = data.xnys_sessions(date(2024, 7, 1), date(2025, 2, 28))
    store = _store_with_bars(tmp_path, _daily_rows("AAA", sessions, 1))
    with pytest.raises(outcomes.FreezeError):
        outcomes.freeze(store)
    store.write_table(data.RV_REL, pa.Table.from_pylist([], schema=data.RV_SCHEMA))
    data.build_jobs(store)
    store.write_json(data.INTEGRITY_REL, {"all_hard_pass": False, "hard": {"x": False}})
    with pytest.raises(outcomes.FreezeError, match="integrity"):
        outcomes.freeze(store)
    # with passing integrity the freeze needs the pinned weights and vendored commit
    store.retract(data.INTEGRITY_REL, "test")
    store.write_json(data.INTEGRITY_REL, {"all_hard_pass": True, "hard": {}})
    fake_tools = tmp_path / "tools"
    (fake_tools / ".hf").mkdir(parents=True)
    (fake_tools / ".hf" / "pins.json").write_text(
        json.dumps(
            {
                P.MODEL_REPO: {
                    "revision": P.MODEL_REVISION,
                    "path": "x",
                    "files": {"model.safetensors": {"sha256": "a", "bytes": 1}},
                },
                P.TOKENIZER_REPO: {"revision": P.TOKENIZER_REVISION, "path": "y", "files": {}},
            }
        )
    )
    monkeypatch.setattr(outcomes, "_tools_dir", lambda: fake_tools)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: type("R", (), {"stdout": P.KRONOS_COMMIT + "\n"})(),
    )
    fz = outcomes.freeze(store)
    assert fz["protocol_sha256"] == P.protocol_hash() and fz["code_sha256"] == P.code_hash()
    assert outcomes.check_frozen(store)["runner_sha256"] == fz["runner_sha256"]
    with pytest.raises(outcomes.FreezeError, match="already"):
        outcomes.freeze(store)
    # amendment: a code change after the freeze is refused until it is recorded with a reason,
    # and it can no longer be recorded once an outcome exists
    monkeypatch.setattr(P, "code_hash", lambda package_dir=None: "f" * 64)
    with pytest.raises(outcomes.FreezeError, match="code"):
        outcomes.check_frozen(store)
    with pytest.raises(outcomes.FreezeError, match="reason"):
        outcomes.amend(store, "  ")
    rec = outcomes.amend(store, "test fix")
    assert rec["n"] == 1 and rec["code_sha256_before"] == fz["code_sha256"]
    assert outcomes.check_frozen(store)["amendments"][0]["code_sha256_after"] == "f" * 64
    with pytest.raises(outcomes.FreezeError, match="unchanged"):
        outcomes.amend(store, "again")
    store.write_json("outcomes/results_1.json", {})
    monkeypatch.setattr(P, "code_hash", lambda package_dir=None: "e" * 64)
    with pytest.raises(outcomes.FreezeError, match="outcomes exist"):
        outcomes.amend(store, "too late")


def test_forecast_summary_and_register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = KronosStore(tmp_path)
    sess = date(2025, 1, 15)
    rows = []
    for sym, last in (("AAA", 100.0), ("BBB", 50.0)):
        for path in range(P.PATHS):
            for step in range(1, P.PRED_LEN + 1):
                close = last * (1 + 0.01 * step * (1 if sym == "AAA" else -1)) + 0.1 * path
                rows.append(
                    {
                        "symbol": sym,
                        "session": sess,
                        "path": path,
                        "step": step,
                        "seed": 1,
                        "last_close": last,
                        "open": close,
                        "high": close,
                        "low": close,
                        "close": close,
                    }
                )
    # amendment 1: one BBB path crosses zero at step 7 and must be dropped, not crash the query
    bad = next(r for r in rows if r["symbol"] == "BBB" and r["path"] == 9 and r["step"] == 7)
    bad["close"] = -0.5
    (store.root / "forecasts" / "paths").mkdir(parents=True)
    pq.write_table(
        pa.Table.from_pylist(rows), store.root / "forecasts" / "paths" / f"{sess}.parquet"
    )
    fc = outcomes.forecast_summary(store)
    assert set(fc["symbol"]) == {"AAA", "BBB"}
    a = fc[fc["symbol"] == "AAA"].iloc[0]
    b = fc[fc["symbol"] == "BBB"].iloc[0]
    assert a["n_paths"] == P.PATHS and a["n_paths_invalid"] == 0
    assert b["n_paths"] == P.PATHS - 1 and b["n_paths_invalid"] == 1 and b["rv5_kronos"] > 0
    assert a["rhat5"] > 0 > fc[fc["symbol"] == "BBB"].iloc[0]["rhat5"]
    assert a["p_up5"] == 1.0 and a["rv5_kronos"] > 0 and a["q05"] <= a["q95"]
    # registration needs the freeze and checks row counts against the jobs
    monkeypatch.setattr(outcomes, "check_frozen", lambda s: {})
    store.write_table(
        data.JOBS_REL,
        pa.Table.from_pylist(
            [
                {"session": sess, "symbol": "AAA", "half": "screening", "post_paper": False},
                {"session": sess, "symbol": "BBB", "half": "screening", "post_paper": False},
            ],
            schema=data.JOBS_SCHEMA,
        ),
    )
    assert outcomes.register_forecasts(store) == 1
    cov = json.loads(store.path(outcomes.COVERAGE_REL).read_text(encoding="utf-8"))
    assert cov["complete"] and cov["missing_sessions"] == []
    assert outcomes.register_forecasts(store) == 0


def test_statistics_helpers() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(0.02, 0.1, 400)
    s = outcomes.nw(x, 5)
    assert s["n"] == 400 and 0 < s["p"] < 1 and s["t"] > 0
    b = outcomes.block_boot(x, 1)
    assert b["ci95"][0] < b["mean"] < b["ci95"][1]
    null = outcomes.block_boot(rng.normal(0, 0.1, 400), 2)
    assert null["p"] > 0.05
    a, c = rng.normal(size=50), rng.normal(size=50)
    assert outcomes.spearman(a, a) == pytest.approx(1.0)
    assert abs(outcomes.spearman(a, c)) < 0.5
    assert np.isnan(outcomes.spearman(a[:10], c[:10]))
    assert holm({"a": 0.01, "b": 0.04, "c": 0.5}) == {"a": 0.03, "b": 0.08, "c": 0.5}


def _synthetic_panel(
    n_sym: int = 30, n_sess: int = 160, seed: int = 0
) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    sessions = _sessions(n_sess)
    rows, rv = [], []
    for k in range(n_sym):
        px = 50.0 + k
        for s in sessions:
            px *= float(np.exp(rng.normal(0, 0.02)))
            rows.append(
                {
                    "symbol": f"S{k:02d}",
                    "session": s,
                    "open": px * 0.998,
                    "high": px * 1.01,
                    "low": px * 0.99,
                    "close": px,
                    "volume": 1e6 * (1 + k),
                    "vwap": px,
                }
            )
            rv.append(
                {"symbol": f"S{k:02d}", "session": s, "rv": float(rng.gamma(2, 1e-4)), "n_bars": 78}
            )
    return pd.DataFrame(rows), pd.DataFrame(rv)


def test_baselines_are_chronological_and_available() -> None:
    daily, rv = _synthetic_panel()
    panel = baselines.build_panel(daily, rv)
    assert {
        "fwd1",
        "fwd5",
        "rv5_target",
        "ridge_5",
        "ar1_5",
        "har5",
        "ewma5",
        "garch5",
        "hgb_p5",
    } <= set(panel.columns)
    # targets are NaN at the end (no future stored); ridge/HAR appear only after the warm-up
    last = panel.sort_values("session").groupby("symbol").tail(1)
    assert last["fwd5"].isna().all() and last["rv5_target"].isna().all()
    first_ridge = panel.loc[panel["ridge_5"].notna(), "session"].min()
    assert first_ridge > panel["session"].min() + timedelta(days=80)
    assert (panel["ewma5"].dropna() > 0).all() and (panel["garch5"].dropna() > 0).all()
    assert panel["hgb_p5"].dropna().between(0, 1).all()
    summ = baselines.panel_summary(panel)
    assert summ["ridge_5"] > 0 and summ["har5"] > 0


def test_trading_arithmetic_and_tranches() -> None:
    day = date(2025, 3, 3)
    g = pd.DataFrame(
        {
            "open_next": [100.0],
            "close_h5": [102.0],
            "session_h5": [day + timedelta(days=7)],
            "session_next": [day + timedelta(days=1)],
        }
    )
    touch = P.COST_SETS["touch"]
    gross, net = outcomes._per_name(g, 1, touch, 1000.0)
    assert gross[0] == pytest.approx(0.02)
    fee = costs.sell_fee_fraction(day + timedelta(days=7), 102.0, 1000.0)
    assert net[0] == pytest.approx(102.0 * (1 - 1.5e-4) / (100.0 * (1 + 1.5e-4)) - 1 - fee)
    gross_s, net_s = outcomes._per_name(g, -1, touch, 1000.0)
    assert gross_s[0] == pytest.approx(-0.02) and net_s[0] < gross_s[0]
    fee_s = costs.sell_fee_fraction(day + timedelta(days=1), 100.0, 1000.0)
    assert net_s[0] == pytest.approx((1 - 1.5e-4) - 1.02 * (1 + 1.5e-4) - fee_s)
    # tranches: top decile of 30 names by a signal that equals the realised return
    sessions = _sessions(3, date(2025, 1, 2))
    rows = []
    for s in sessions:
        for k in range(30):
            rows.append(
                {
                    "session": s,
                    "symbol": f"S{k}",
                    "rhat5": k / 100,
                    "open_next": 100.0,
                    "close_h5": 100.0 * (1 + k / 100),
                    "session_h5": s + timedelta(days=7),
                    "session_next": s + timedelta(days=1),
                }
            )
    tr = outcomes.tranche_series(pd.DataFrame(rows), "rhat5", "long_top_decile", touch)
    assert len(tr) == 3 and tr["names"].eq(3).all() and tr["gross"].iloc[0] == pytest.approx(0.28)
    st = outcomes.tranche_stats(tr, 1)
    assert st["gross_bps"] == pytest.approx(2800.0) and st["net_bps"] < st["gross_bps"]


def test_verdict_rules() -> None:
    def win(ic1: float, t1: float, vol_mean: float = 0.01, vol_t: float = 1.0) -> dict[str, Any]:
        return {
            "rankic": {
                "h1": {
                    "kronos": {"mean": ic1, "t": t1, "p": 0.001},
                    "kronos_residual": {"ratio_to_raw": 0.9},
                },
                "h5": {
                    "kronos": {"mean": 0.0, "t": 0.0, "p": 0.9},
                    "kronos_residual": {"ratio_to_raw": 0.0},
                },
            },
            "volatility": {
                "vs_har": {
                    "diff_kronos_minus_base_qlike": {"mean": vol_mean, "p": 0.9, "nw": {"t": vol_t}}
                }
            },
            "trading": {
                "baseline": {
                    "rhat5:long_top_decile": {
                        "net_bps": 5.0,
                        "net_p": 0.01,
                        "top5pct_sessions_share_of_gross": 0.3,
                    }
                }
            },
        }

    res = {"windows": {w: win(0.03, 3.0) for w in outcomes.WINDOWS}}
    res["primary"] = {
        "p": {},
        "holm": {"rankic_h1": 0.003, "rankic_h5": 0.9, "vol_qlike_vs_har": 0.9},
    }
    assert outcomes.verdict(res)["verdict"] == "trade_grade"
    res["windows"]["confirmation"] = win(-0.01, -0.5)
    assert outcomes.verdict(res)["verdict"] == "not_supported"
    res["windows"]["confirmation"] = win(0.02, 1.5)
    res["windows"]["full"]["trading"]["baseline"]["rhat5:long_top_decile"]["net_p"] = 0.5
    res["windows"]["screening"]["trading"]["baseline"]["rhat5:long_top_decile"]["net_bps"] = -1.0
    assert outcomes.verdict(res)["verdict"] == "feature_grade"
    res["primary"]["holm"] = {"rankic_h1": 0.2, "rankic_h5": 0.9, "vol_qlike_vs_har": 0.9}
    assert outcomes.verdict(res)["verdict"] == "not_supported"


def test_full_pipeline_on_synthetic_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """freeze -> synthetic runner output -> register -> analyse -> render, end to end, with the
    same file layout the GPU runner produces. Forecast paths carry a weak real signal so the
    positive branches of the verdict logic are exercised."""
    rng = np.random.default_rng(7)
    sessions = data.xnys_sessions(date(2024, 7, 1), date(2025, 6, 30))
    n_sym = 30
    rows: list[dict[str, Any]] = []
    rv_rows: list[dict[str, Any]] = []
    for k in range(n_sym):
        rows += _daily_rows(f"S{k:02d}", sessions, 100 + k)
        rv_rows += [
            {
                "symbol": f"S{k:02d}",
                "session": s,
                "rv": float(rng.gamma(2, 1e-4)),
                "n_bars": 78,
                "first_open": 1.0,
                "last_close": 1.0,
            }
            for s in sessions
        ]
    store = _store_with_bars(tmp_path, rows)
    store.write_table(data.RV_REL, pa.Table.from_pylist(rv_rows, schema=data.RV_SCHEMA))
    data.build_jobs(store)
    store.write_json(data.INTEGRITY_REL, {"all_hard_pass": True, "hard": {}})
    fake_tools = tmp_path / "tools"
    (fake_tools / ".hf").mkdir(parents=True)
    (fake_tools / ".hf" / "pins.json").write_text(
        json.dumps(
            {
                P.MODEL_REPO: {"revision": P.MODEL_REVISION, "path": "x", "files": {}},
                P.TOKENIZER_REPO: {"revision": P.TOKENIZER_REVISION, "path": "y", "files": {}},
            }
        )
    )
    monkeypatch.setattr(outcomes, "_tools_dir", lambda: fake_tools)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: type("R", (), {"stdout": P.KRONOS_COMMIT})()
    )
    # a cheaper statistics budget for the test, patched before the freeze so the hashes agree
    monkeypatch.setattr(P, "PERMUTATIONS", 25)
    monkeypatch.setattr(P, "BOOTSTRAP_DRAWS", 300)
    outcomes.freeze(store)
    # synthetic runner output: paths = last_close * exp(cumsum(drift + noise)), drift leaks a
    # little of the realised 5-session return so the IC is positive by construction
    daily = pd.DataFrame(rows).sort_values(["symbol", "session"])
    daily["fwd5"] = daily.groupby("symbol")["close"].shift(-5) / daily["close"] - 1
    close = daily.set_index(["symbol", "session"])
    jobs = store.read_table(data.JOBS_REL).to_pandas()
    (store.root / "forecasts" / "paths").mkdir(parents=True)
    for s, g in jobs.groupby("session"):
        out = []
        for sym in g["symbol"]:
            last = float(close.loc[(sym, s), "close"])
            f5 = close.loc[(sym, s), "fwd5"]
            drift = 0.0 if pd.isna(f5) else 0.3 * float(f5) / 5
            for path in range(P.PATHS):
                steps = np.exp(np.cumsum(drift + rng.normal(0, 0.012, P.PRED_LEN)))
                for step in range(1, P.PRED_LEN + 1):
                    c = last * steps[step - 1]
                    out.append(
                        {
                            "symbol": sym,
                            "session": s,
                            "path": path,
                            "step": step,
                            "seed": 1,
                            "last_close": last,
                            "open": c,
                            "high": c * 1.005,
                            "low": c * 0.995,
                            "close": c,
                        }
                    )
        pq.write_table(
            pa.Table.from_pylist(out), store.root / "forecasts" / "paths" / f"{s}.parquet"
        )
    assert outcomes.register_forecasts(store) == jobs["session"].nunique()
    cov = json.loads(store.path(outcomes.COVERAGE_REL).read_text(encoding="utf-8"))
    assert cov["complete"]
    res = outcomes.analyse(store)
    full = res["windows"]["full"]
    assert res["rows"] == len(jobs) and set(res["windows"]) >= {"full", "screening", "confirmation"}
    assert full["rankic"]["h5"]["kronos"]["mean"] > 0.1  # the injected signal is recovered
    assert full["rankic"]["h5"]["placebo"]["permutations"] == 25
    assert 0 < full["calibration"]["coverage_90_path_band"] <= 1
    assert (
        full["direction"]["brier_h5"]["kronos_p_up5"]
        < full["direction"]["brier_h5"]["constant_0.5"]
    )
    assert full["trading"]["baseline"]["rhat5:long_top_decile"]["n"] > 0
    assert res["verdict"]["verdict"] in {"not_supported", "feature_grade", "trade_grade"}
    text = outcomes.render(res)
    assert "kronos_minus_ridge" in text and "| touch |" in text
    assert json.dumps(res, default=str)
