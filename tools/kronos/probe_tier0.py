"""kronos-test-v1 Tier 0 probe: synthetic data only, no market data, no outcome.

Measures on this machine: load time, system RAM and GPU memory, latency per batch, determinism
with a fixed seed, seed-to-seed stability, and checks that the library's outputs are interpreted
as intended (shape, index, denormalisation, averaging) and that the windowing contract never
exposes rows after the decision index. Aborts before loading anything if available RAM is below
MIN_AVAILABLE_MB (the user's memory-safety condition).

Usage (from tools/kronos, inside its own venv):
    python probe_tier0.py --device cuda --out ../../data/research/kronos/tier0
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import psutil

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor" / "Kronos"
sys.path.insert(0, str(VENDOR))  # the vendored package imports `model.module` as a top-level name

MIN_AVAILABLE_MB = 3000
LOOKBACK, PRED_LEN = 90, 10
T, TOP_P = 0.6, 0.9
N_SERIES, N_PATHS = 60, 10


def mb(x: float) -> float:
    return round(x / 2**20, 1)


def mem() -> dict[str, float]:
    vm, sw, p = psutil.virtual_memory(), psutil.swap_memory(), psutil.Process().memory_info()
    return {"rss_mb": mb(p.rss), "available_mb": mb(vm.available), "swap_used_mb": mb(sw.used), "swap_total_mb": mb(sw.total)}


def guard(stage: str, minimum_mb: int = MIN_AVAILABLE_MB) -> None:
    """3 GB must be available before anything is loaded (the user's start condition); after the
    torch import has taken its share, the later checks only abort on real pressure (1.5 GB)."""
    avail = psutil.virtual_memory().available / 2**20
    print(f"memory check {stage}: {avail:,.0f} MB available (minimum {minimum_mb} MB)")
    if avail < minimum_mb:
        print(f"ABORT at {stage}: {avail:,.0f} MB available < {minimum_mb} MB minimum")
        sys.exit(3)


def synthetic(n: int, rows: int, seed: int) -> list[pd.DataFrame]:
    """Random-walk daily OHLCV with business-day stamps (2010 onward, no relation to any market)."""
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        r = rng.normal(0.0, 0.015, rows)
        close = 100.0 * np.exp(np.cumsum(r)) * rng.uniform(0.2, 5.0)
        open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, rows))
        hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.005, rows)))
        lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.005, rows)))
        vol = np.exp(rng.normal(13.5, 0.6, rows))
        ts = pd.bdate_range("2010-01-04", periods=rows, freq="B") + pd.DateOffset(days=7 * i)
        out.append(pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close, "volume": vol, "amount": close * vol}, index=ts))
    return out


def window_at(df: pd.DataFrame, t: int, lookback: int) -> pd.DataFrame:
    """The only way inputs are cut: rows (t-lookback, t], never a row after position t."""
    assert t >= lookback - 1
    w = df.iloc[t - lookback + 1 : t + 1]
    assert len(w) == lookback and w.index[-1] == df.index[t]
    return w


def seed_all(torch, s: int) -> None:
    torch.manual_seed(s)
    torch.cuda.manual_seed_all(s)
    np.random.seed(s)


def spearman(a: np.ndarray, b: np.ndarray) -> float:
    ra, rb = pd.Series(a).rank().to_numpy(), pd.Series(b).rank().to_numpy()
    return float(np.corrcoef(ra, rb)[0, 1])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--out", default=str(HERE.parents[1] / "data" / "research" / "kronos" / "tier0"))
    ap.add_argument("--batches", default="10,100,500")
    ap.add_argument("--skip-cpu", action="store_true")
    a = ap.parse_args()
    res: dict[str, object] = {"stage_mem": {"start": mem()}, "platform": platform.platform()}

    guard("before torch import")
    import torch

    res["torch"] = {"version": torch.__version__, "cuda": torch.version.cuda, "cuda_available": torch.cuda.is_available(),
                    "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None}
    if torch.cuda.is_available():
        # Windows lets CUDA spill into system RAM silently; cap the process so a spill raises OOM
        # and the measurements stay honest.
        torch.cuda.set_per_process_memory_fraction(0.85)
        res["torch"]["vram_total_mb"] = mb(torch.cuda.get_device_properties(0).total_memory)
    res["stage_mem"]["after_torch"] = mem()
    out_dir = Path(a.out); out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"probe_{time.strftime('%Y%m%dT%H%M%S')}.json"

    def save() -> None:
        path.write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
    pins = json.loads((HERE / ".hf" / "pins.json").read_text(encoding="utf-8"))
    res["pins"] = {k: {"revision": v["revision"], "files": v["files"]} for k, v in pins.items()}
    res["kronos_commit"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=VENDOR, capture_output=True, text=True, check=True).stdout.strip()

    from model import Kronos, KronosPredictor, KronosTokenizer

    device = a.device if (a.device != "cuda" or torch.cuda.is_available()) else "cpu"
    guard("before model load", 1500)
    t0 = time.perf_counter()
    tok = KronosTokenizer.from_pretrained(pins["NeoQuasar/Kronos-Tokenizer-base"]["path"]).eval()
    mdl = Kronos.from_pretrained(pins["NeoQuasar/Kronos-small"]["path"]).eval()
    pred = KronosPredictor(mdl, tok, device=device, max_context=512)
    res["load_seconds"] = round(time.perf_counter() - t0, 2)
    res["params"] = {"model": sum(p.numel() for p in mdl.parameters()), "tokenizer": sum(p.numel() for p in tok.parameters())}
    res["device"] = device
    res["stage_mem"]["after_load"] = mem()
    if device.startswith("cuda"):
        res["vram_after_load_mb"] = mb(torch.cuda.memory_allocated())

    rows = LOOKBACK + PRED_LEN + 20
    series = synthetic(N_SERIES, rows, 12345)
    t_idx = LOOKBACK - 1 + 5  # decision position; 20+ rows exist after it and must never be read
    xs = [window_at(s, t_idx, LOOKBACK) for s in series]
    ys = [s.index[t_idx + 1 : t_idx + 1 + PRED_LEN] for s in series]  # future stamps only (no values)

    def run(dfs, yts, seed, sample_count=1, predictor=None):
        seed_all(torch, seed)
        return (predictor or pred).predict_batch(
            [d for d in dfs], [pd.Series(d.index) for d in dfs], [pd.Series(y) for y in yts],
            pred_len=PRED_LEN, T=T, top_k=0, top_p=TOP_P, sample_count=sample_count, verbose=False)

    def run_chunked(dfs, yts, seed, chunk=100, sample_count=1):
        """Seed once, then consume the RNG stream chunk by chunk (how Tier 1 would batch)."""
        seed_all(torch, seed)
        outs = []
        for i in range(0, len(dfs), chunk):
            outs += pred.predict_batch(list(dfs[i:i + chunk]), [pd.Series(d.index) for d in dfs[i:i + chunk]],
                                       [pd.Series(y) for y in yts[i:i + chunk]], pred_len=PRED_LEN, T=T, top_k=0,
                                       top_p=TOP_P, sample_count=sample_count, verbose=False)
        return outs

    # --- interpretation checks on one series -------------------------------------------------
    out = run(xs[:1], ys[:1], 1)[0]
    chk: dict[str, object] = {
        "columns": list(out.columns), "shape": list(out.shape), "index_equals_y_timestamp": bool((out.index == ys[0]).all()),
        "all_prices_positive": bool((out[["open", "high", "low", "close"]] > 0).all().all()),
        "pred_close_h10_over_last_close": round(float(out["close"].iloc[-1] / xs[0]["close"].iloc[-1]), 4),
        "ohlc_order_violations": int(((out["high"] < out[["open", "close"]].max(axis=1)) | (out["low"] > out[["open", "close"]].min(axis=1))).sum()),
    }
    # no-future contract: perturb every row after t in the source, re-cut, same seed -> identical output
    pert = series[0].copy()
    pert.iloc[t_idx + 1 :, :4] *= 1.5
    out_p = run([window_at(pert, t_idx, LOOKBACK)], ys[:1], 1)[0]
    chk["identical_after_future_perturbation"] = bool(np.array_equal(out.to_numpy(), out_p.to_numpy()))
    # the window itself never contains a row after t
    chk["window_last_stamp_is_t"] = bool(window_at(series[0], t_idx, LOOKBACK).index[-1] == series[0].index[t_idx])
    # future stamps matter (time features are used): shifted y stamps -> different output
    out_s = run(xs[:1], [ys[0] + pd.DateOffset(days=400)], 1)[0]
    chk["output_changes_with_future_stamps"] = bool(not np.array_equal(out.to_numpy(), out_s.to_numpy()))
    res["interpretation"] = chk
    save()

    # --- determinism and stability on N_SERIES x N_PATHS ---------------------------------------
    dfs10 = [d for d in xs for _ in range(N_PATHS)]
    yts10 = [y for y in ys for _ in range(N_PATHS)]

    def rhat(outs):
        c = np.array([o["close"].iloc[-1] for o in outs]).reshape(N_SERIES, N_PATHS)
        last = np.array([d["close"].iloc[-1] for d in xs])[:, None]
        paths = c / last - 1
        return paths.mean(axis=1), paths.std(axis=1)

    r1, s1 = rhat(run_chunked(dfs10, yts10, 7))
    r1b, _ = rhat(run_chunked(dfs10, yts10, 7))
    r2, s2 = rhat(run_chunked(dfs10, yts10, 8))
    res["stability"] = {
        "same_seed_max_abs_diff_rhat": float(np.max(np.abs(r1 - r1b))),
        "seed_to_seed_spearman_rhat_h10": spearman(r1, r2),
        "seed_to_seed_mean_abs_diff_over_xs_std": float(np.mean(np.abs(r1 - r2)) / (np.std(r1) + 1e-12)),
        "rhat_cross_sectional_std": float(np.std(r1)),
        "mean_path_dispersion_h10": float(np.mean(s1)),
        "mean_abs_rhat_h10": float(np.mean(np.abs(r1))),
    }
    # averaging equivalence: library sample_count=10 vs our 10 duplicated entries
    outs_sc = run(xs[:20], ys[:20], 7, sample_count=N_PATHS)
    r_sc = np.array([o["close"].iloc[-1] for o in outs_sc]) / np.array([d["close"].iloc[-1] for d in xs[:20]]) - 1
    res["stability"]["dup_vs_sample_count_corr_first20"] = float(np.corrcoef(r1[:20], r_sc)[0, 1])
    res["stability"]["dup_vs_sample_count_mean_abs_diff"] = float(np.mean(np.abs(r1[:20] - r_sc)))
    if device.startswith("cuda"):
        res["stability"]["vram_reserved_after_stability_mb"] = mb(torch.cuda.memory_reserved())
    save()

    # --- timing ------------------------------------------------------------------------------
    timing: dict[str, object] = {}
    res["timing"] = timing
    sizes = [int(b) for b in a.batches.split(",")]
    run(dfs10[:10], yts10[:10], 1)  # warm-up
    is_cuda = device.startswith("cuda")

    def timed(key, dfs, yts, n, predictor=None, lookback=LOOKBACK):
        if is_cuda and predictor is None:
            torch.cuda.empty_cache(); torch.cuda.reset_peak_memory_stats(); torch.cuda.synchronize()
        t0 = time.perf_counter()
        try:
            run(dfs, yts, 1, predictor=predictor)
        except torch.cuda.OutOfMemoryError as e:  # the cap turns a silent spill into an error
            timing[key] = {"oom": str(e)[:160]}
            print(key, "OOM"); torch.cuda.empty_cache(); save(); return
        if is_cuda and predictor is None:
            torch.cuda.synchronize()
        dt = time.perf_counter() - t0
        timing[key] = {"seconds": round(dt, 3), "sequences_per_s": round(n / dt, 1), "lookback": lookback,
                       "rss_mb": mem()["rss_mb"], "available_mb": mem()["available_mb"],
                       **({"vram_peak_alloc_mb": mb(torch.cuda.max_memory_allocated()),
                           "vram_peak_reserved_mb": mb(torch.cuda.max_memory_reserved())} if is_cuda and predictor is None else {})}
        print(key, timing[key]); save()

    for b in sizes:
        timed(f"{device}_b{b}", (dfs10 * (b // len(dfs10) + 1))[:b], (yts10 * (b // len(yts10) + 1))[:b], b)
    if is_cuda:
        # intraday-like context (400 bars) at batch 100, for the Tier 2 estimate only
        long_series = synthetic(10, 400 + PRED_LEN + 5, 99)
        xl = [window_at(s, 399, 400) for s in long_series for _ in range(10)]
        yl = [s.index[400:410] for s in long_series for _ in range(10)]
        timed("cuda_ctx400_b100", xl, yl, 100, lookback=400)
    if is_cuda and not a.skip_cpu:
        # fresh objects: Kronos caches rotary tensors on the first device, so .to("cpu") is unsafe
        del pred; torch.cuda.empty_cache()
        tok_c = KronosTokenizer.from_pretrained(pins["NeoQuasar/Kronos-Tokenizer-base"]["path"]).eval()
        mdl_c = Kronos.from_pretrained(pins["NeoQuasar/Kronos-small"]["path"]).eval()
        pred_cpu = KronosPredictor(mdl_c, tok_c, device="cpu", max_context=512)
        res["cpu_threads"] = torch.get_num_threads()
        for b in [10, 50]:
            timed(f"cpu_b{b}", dfs10[:b], yts10[:b], b, predictor=pred_cpu)
    best = max((v["sequences_per_s"] for k, v in timing.items()
                if k.startswith(device) and "ctx400" not in k and "sequences_per_s" in v), default=0)
    res["tier1_projection"] = {"sequences": 214 * 374 * N_PATHS, "best_sequences_per_s": best,
                               "hours_at_best_rate": round(214 * 374 * N_PATHS / best / 3600, 2) if best else None}
    res["stage_mem"]["end"] = mem()
    save()
    print(json.dumps({k: res[k] for k in ("interpretation", "stability", "tier1_projection", "load_seconds", "params")}, indent=2, default=str))
    print("written", path)


if __name__ == "__main__":
    main()
