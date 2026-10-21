"""kronos-test-v1 GPU runner (runs in the tools/kronos venv, never in the backend venv).

Reads the frozen record `protocol/freeze.json`, refuses to run unless its own sha256, the weight
hashes and the vendored commit match it, enforces the 3 GB start condition and the 85% VRAM cap,
then forecasts every job session by session: for each symbol the last LOOKBACK daily bars ending
at t (never a later row), 10 duplicated entries at sample_count 1 so every path is stored, batches
of BATCH_SEQUENCES sequences, a deterministic seed per batch. One Parquet file per session under
`forecasts/paths/` is the checkpoint: a session whose file exists is skipped, so an interrupted
run resumes. Nothing here reads a realised outcome.

    python run_forecasts.py --store ../../data/research/kronos
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import psutil
import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor" / "Kronos"
sys.path.insert(0, str(VENDOR))


def sha256_path(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mb(x: float) -> float:
    return round(x / 2**20, 1)


def check_frozen(store: Path) -> dict:
    fz = json.loads((store / "protocol" / "freeze.json").read_text(encoding="utf-8"))
    mine = hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if fz["runner_sha256"] != mine:
        sys.exit("runner changed after the freeze; refusing to run")
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=VENDOR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if commit != fz["protocol"]["model"]["kronos_commit"]:
        sys.exit(f"vendored Kronos commit {commit[:10]} != frozen")
    pins = json.loads((HERE / ".hf" / "pins.json").read_text(encoding="utf-8"))
    for repo, rec in fz["weights"].items():
        for name, meta in rec["files"].items():
            local = Path(pins[repo]["path"]) / name
            if sha256_path(local) != meta["sha256"]:
                sys.exit(f"weight file {repo}/{name} does not match the frozen sha256")
    return fz


def load_inputs(store: Path):
    bars = pq.read_table(store / "bars" / "daily.parquet").to_pandas()
    bars = bars.sort_values(["symbol", "session"]).reset_index(drop=True)
    bars["amount"] = bars["vwap"] * bars["volume"]
    jobs = pq.read_table(store / "inputs" / "jobs.parquet").to_pandas()
    cal = pq.read_table(store / "inputs" / "sessions.parquet").column("session").to_pylist()
    return bars, jobs, cal


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", required=True)
    ap.add_argument(
        "--max-sessions", type=int, default=0, help="stop after N sessions (resume later)"
    )
    a = ap.parse_args()
    store = Path(a.store).resolve()
    fz = check_frozen(store)
    inf = fz["protocol"]["inference"]
    avail = psutil.virtual_memory().available / 2**20
    if avail < inf["min_available_ram_mb"]:
        sys.exit(
            f"ABORT: {avail:,.0f} MB available < {inf['min_available_ram_mb']} MB start condition"
        )

    import torch

    if not torch.cuda.is_available():
        sys.exit("ABORT: CUDA not available (the protocol fixes the GPU path)")
    torch.cuda.set_per_process_memory_fraction(inf["vram_fraction"])
    from model import Kronos, KronosPredictor, KronosTokenizer

    pins = json.loads((HERE / ".hf" / "pins.json").read_text(encoding="utf-8"))
    m = fz["protocol"]["model"]
    tok = KronosTokenizer.from_pretrained(pins[m["tokenizer"]]["path"]).eval()
    mdl = Kronos.from_pretrained(pins[m["repo"]]["path"]).eval()
    pred = KronosPredictor(
        mdl, tok, device="cuda:0", max_context=inf["max_context"], clip=inf["clip"]
    )

    bars, jobs, cal = load_inputs(store)
    pos = {d: i for i, d in enumerate(cal)}
    by_sym = {s: g for s, g in bars.groupby("symbol", sort=False)}
    out_dir = store / "forecasts" / "paths"
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = store / "forecasts" / "run_log.jsonl"
    L, H, K, B = inf["lookback"], inf["pred_len"], inf["paths"], inf["batch_sequences"]
    per_batch = B // K
    cols = ["open", "high", "low", "close", "volume", "amount"]
    proto_sha = fz["protocol_sha256"]
    done = 0
    for sess, group in jobs.groupby("session", sort=True):
        sess_d: date = sess if isinstance(sess, date) else pd.Timestamp(sess).date()
        target = out_dir / f"{sess_d.isoformat()}.parquet"
        if target.exists():
            continue
        t0 = time.perf_counter()
        syms = sorted(group["symbol"].tolist())
        y_dates = cal[pos[sess_d] + 1 : pos[sess_d] + 1 + H]
        if len(y_dates) != H:
            sys.exit(f"not enough future stamps after {sess_d}")
        y_ts = pd.Series(pd.to_datetime(y_dates))
        windows = []
        for s in syms:
            g = by_sym[s]
            g = g[g["session"] <= sess_d]  # never a row after the decision session
            w = g.iloc[-L:]
            if len(w) != L or w["session"].iloc[-1] != sess_d:
                sys.exit(f"window invariant broken for {s} at {sess_d}")
            windows.append(w)
        rows = []
        for i in range(0, len(syms), per_batch):
            bs, bw = syms[i : i + per_batch], windows[i : i + per_batch]
            seed = int(
                hashlib.sha256(f"{proto_sha}:{sess_d.isoformat()}:{bs[0]}".encode()).hexdigest(), 16
            ) % (2**31)
            torch.manual_seed(seed)
            torch.cuda.manual_seed_all(seed)
            np.random.seed(seed % (2**32 - 1))
            dfs = [w[cols].reset_index(drop=True) for w in bw for _ in range(K)]
            xts = [pd.Series(pd.to_datetime(w["session"].to_numpy())) for w in bw for _ in range(K)]
            yts = [y_ts for _ in range(len(bw) * K)]
            outs = pred.predict_batch(
                dfs,
                xts,
                yts,
                pred_len=H,
                T=inf["temperature"],
                top_k=inf["top_k"],
                top_p=inf["top_p"],
                sample_count=1,
                verbose=False,
            )
            for j, o in enumerate(outs):
                sym, path = bs[j // K], j % K
                last_close = float(bw[j // K]["close"].iloc[-1])
                for step in range(H):
                    rows.append(
                        (
                            sym,
                            sess_d,
                            path,
                            step + 1,
                            seed,
                            last_close,
                            float(o["open"].iloc[step]),
                            float(o["high"].iloc[step]),
                            float(o["low"].iloc[step]),
                            float(o["close"].iloc[step]),
                        )
                    )
        table = pa.Table.from_arrays(
            [
                pa.array([r[0] for r in rows], pa.string()),
                pa.array([r[1] for r in rows], pa.date32()),
                pa.array([r[2] for r in rows], pa.int8()),
                pa.array([r[3] for r in rows], pa.int8()),
                pa.array([r[4] for r in rows], pa.int64()),
                pa.array([r[5] for r in rows], pa.float64()),
                pa.array([r[6] for r in rows], pa.float64()),
                pa.array([r[7] for r in rows], pa.float64()),
                pa.array([r[8] for r in rows], pa.float64()),
                pa.array([r[9] for r in rows], pa.float64()),
            ],
            names=[
                "symbol",
                "session",
                "path",
                "step",
                "seed",
                "last_close",
                "open",
                "high",
                "low",
                "close",
            ],
        )
        tmp = target.with_suffix(".parquet.tmp")
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, target)
        dt = time.perf_counter() - t0
        rec = {
            "session": sess_d.isoformat(),
            "symbols": len(syms),
            "rows": len(rows),
            "seconds": round(dt, 2),
            "sequences_per_s": round(len(syms) * K / dt, 1),
            "rss_mb": mb(psutil.Process().memory_info().rss),
            "available_mb": mb(psutil.virtual_memory().available),
            "vram_peak_alloc_mb": mb(torch.cuda.max_memory_allocated()),
            "sha256": sha256_path(target),
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        print(rec, flush=True)
        done += 1
        if a.max_sessions and done >= a.max_sessions:
            break
    print("done", done, "sessions this run")


if __name__ == "__main__":
    main()
