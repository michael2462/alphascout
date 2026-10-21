"""Inputs for kronos-test-v1, all written once into the kronos store:

- `bars/daily.parquet`: Alpaca SIP split-adjusted daily bars for the 200 m2-dev members,
  sessions 2024-07-01..2026-04-15 (never a holdout session). Canonical datasets are not touched.
- `inputs/rv.parquet`: per symbol-session realised variance from 5-minute bars, read through the
  eligible research read path (integrity boundaries, holdout guard).
- `inputs/sessions.parquet`: XNYS session dates (for the runner's future stamps).
- `inputs/jobs.parquet`: the symbol-sessions to forecast (complete 90-session window inside the
  eligible segment), with their half and post-paper flags.
- `inputs/integrity.json`: the checks below; the freeze refuses if any hard check fails.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Final

import exchange_calendars as xc
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from app.backtest.data_access import ResearchDataAccess
from app.core.calendar import ET
from app.experiments.holdout import DEV_END, DEV_START
from app.kronos import protocol as P
from app.kronos.store import KronosStore
from app.market_data.integrity import eligible_from
from app.shock.bars import SCHEMA as DAILY_SCHEMA
from app.shock.bars import Pager, fetch_chunk

DAILY_REL: Final = "bars/daily.parquet"
RV_REL: Final = "inputs/rv.parquet"
SESSIONS_REL: Final = "inputs/sessions.parquet"
JOBS_REL: Final = "inputs/jobs.parquet"
INTEGRITY_REL: Final = "inputs/integrity.json"
CHUNK: Final = 100

RV_SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("session", pa.date32()),
        ("rv", pa.float64()),
        ("n_bars", pa.int32()),
        ("first_open", pa.float64()),
        ("last_close", pa.float64()),
    ]
)
JOBS_SCHEMA: Final = pa.schema(
    [
        ("session", pa.date32()),
        ("symbol", pa.string()),
        ("half", pa.string()),
        ("post_paper", pa.bool_()),
    ]
)


# -- universe -------------------------------------------------------------------------------------


def symbols_hash(symbols: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(symbols)).encode("ascii")).hexdigest()


def members(data_dir: Path) -> list[str]:
    """The m2-dev members, reconstructed from the 5-minute bar store (its partitions are the
    members plus the known ETFs) and verified against the frozen universe's symbols hash."""
    root = Path(data_dir) / "bars" / "provider=alpaca" / "feed=sip" / "tf=5" / "adj=split"
    syms = sorted(
        p.name.split("=", 1)[1]
        for p in root.iterdir()
        if p.is_dir() and p.name.startswith("symbol=")
    )
    out = [s for s in syms if s not in P.NON_MEMBERS_IN_BAR_STORE]
    got = symbols_hash(out)
    if got != P.UNIVERSE_SYMBOLS_HASH:
        raise RuntimeError(f"member reconstruction hash {got[:12]} != frozen m2-dev symbols hash")
    return out


# -- calendar -------------------------------------------------------------------------------------


def xnys_sessions(start: date, end: date) -> list[date]:
    cal = xc.get_calendar("XNYS")
    return [d.date() for d in cal.sessions_in_range(start.isoformat(), end.isoformat())]


# -- daily bars -----------------------------------------------------------------------------------


def pull_daily(
    store: KronosStore,
    pager: Pager,
    symbols: Sequence[str],
    start: date = P.BAR_START,
    end: date = P.BAR_END,
    log: Callable[[str], None] = print,
) -> None:
    if store.exists(DAILY_REL):
        return
    if end > DEV_END:
        raise ValueError("daily bars must end inside the development window")
    rows: list[dict[str, Any]] = []
    syms = sorted(set(symbols))
    for i in range(0, len(syms), CHUNK):
        chunk = syms[i : i + CHUNK]
        rows.extend(fetch_chunk(pager, chunk, start, end, P.ADJUSTMENT))
        log(f"daily bars: {len(rows)} rows after {min(i + CHUNK, len(syms))}/{len(syms)} symbols")
    rows.sort(key=lambda r: (r["symbol"], r["session"]))
    store.write_table(
        DAILY_REL,
        pa.Table.from_pylist(rows, schema=DAILY_SCHEMA),
        symbols=len(syms),
        symbols_hash=symbols_hash(syms),
        start=start.isoformat(),
        end=end.isoformat(),
        adjustment=P.ADJUSTMENT,
    )


# -- realised variance from 5-minute bars ----------------------------------------------------


def build_rv(
    store: KronosStore,
    access: ResearchDataAccess,
    symbols: Sequence[str],
    first: date = P.RV_FIRST_SESSION,
    last: date = P.BAR_END,
    log: Callable[[str], None] = print,
) -> None:
    """Sum of squared 5-minute log close returns per session (first bar's open-to-close return
    included), from eligible bars only. Sessions with fewer than 30 regular bars are kept but
    flagged by `n_bars`."""
    if store.exists(RV_REL):
        return
    out: list[dict[str, Any]] = []
    for k, sym in enumerate(sorted(set(symbols))):
        for seg in access.read_segments(sym, first, last):
            by_day: dict[date, list[Any]] = {}
            for b in seg:
                by_day.setdefault(b.start.astimezone(ET).date(), []).append(b)
            for day, bars in by_day.items():
                closes = np.array([b.close for b in bars], dtype=float)
                opens = np.array([b.open for b in bars], dtype=float)
                prev = np.r_[opens[0], closes[:-1]]
                ok = (closes > 0) & (prev > 0)
                lr = np.log(closes[ok] / prev[ok])
                out.append(
                    {
                        "symbol": sym,
                        "session": day,
                        "rv": float(np.sum(lr * lr)),
                        "n_bars": len(bars),
                        "first_open": float(opens[0]),
                        "last_close": float(closes[-1]),
                    }
                )
        if (k + 1) % 25 == 0:
            log(f"rv: {k + 1}/{len(symbols)} symbols, {len(out)} rows")
    out.sort(key=lambda r: (r["symbol"], r["session"]))
    store.write_table(RV_REL, pa.Table.from_pylist(out, schema=RV_SCHEMA))


# -- sessions, jobs, integrity ----------------------------------------------------------------


def _daily_frame(store: KronosStore) -> dict[str, tuple[list[date], np.ndarray]]:
    """symbol -> (sessions ascending, close array) from the stored daily bars."""
    t = store.read_table(DAILY_REL).sort_by([("symbol", "ascending"), ("session", "ascending")])
    syms = t.column("symbol").to_pylist()
    sess = t.column("session").to_pylist()
    close = t.column("close").to_numpy()
    out: dict[str, tuple[list[date], np.ndarray]] = {}
    i = 0
    while i < len(syms):
        j = i
        while j < len(syms) and syms[j] == syms[i]:
            j += 1
        out[syms[i]] = (sess[i:j], close[i:j])
        i = j
    return out


def build_sessions(store: KronosStore) -> list[date]:
    if store.exists(SESSIONS_REL):
        return list(store.read_table(SESSIONS_REL).column("session").to_pylist())
    days = xnys_sessions(P.BAR_START, P.STAMP_END)
    store.write_table(SESSIONS_REL, pa.table({"session": pa.array(days, pa.date32())}))
    return days


def build_jobs(store: KronosStore) -> dict[str, Any]:
    """Symbol-sessions with a complete window: the last LOOKBACK bars end at t, are exactly the
    last LOOKBACK calendar sessions (no missing bar), start at or after the symbol's eligibility
    date and after BAR_START, and t lies in the development window."""
    if store.exists(JOBS_REL):
        return {"skipped": True}
    cal = build_sessions(store)
    pos = {d: i for i, d in enumerate(cal)}
    frames = _daily_frame(store)
    rows: list[dict[str, Any]] = []
    for sym, (sess, _close) in frames.items():
        elig = eligible_from(sym)
        for i in range(P.LOOKBACK - 1, len(sess)):
            t = sess[i]
            if t < DEV_START or t > DEV_END:
                continue
            w0 = sess[i - P.LOOKBACK + 1]
            if w0 < P.BAR_START or (elig is not None and w0 < elig):
                continue
            if pos[t] - pos[w0] != P.LOOKBACK - 1:
                continue  # a bar is missing inside the window
            rows.append({"session": t, "symbol": sym})
    sessions = sorted({r["session"] for r in rows})
    mid = len(sessions) // 2
    half = {d: ("screening" if k < mid else "confirmation") for k, d in enumerate(sessions)}
    for r in rows:
        r["half"] = half[r["session"]]
        r["post_paper"] = r["session"] >= P.POST_PAPER_START
    rows.sort(key=lambda r: (r["session"], r["symbol"]))
    store.write_table(
        JOBS_REL,
        pa.Table.from_pylist(rows, schema=JOBS_SCHEMA),
        sessions=len(sessions),
        screening_end=sessions[mid - 1].isoformat() if sessions else None,
        confirmation_start=sessions[mid].isoformat() if sessions else None,
    )
    return {"jobs": len(rows), "sessions": len(sessions), "symbols": len(frames)}


def integrity(store: KronosStore, symbols: Sequence[str]) -> dict[str, Any]:
    """Hard checks (any failure blocks the freeze) and descriptive checks on the stored inputs."""
    if store.exists(INTEGRITY_REL):
        loaded: dict[str, Any] = json.loads(store.path(INTEGRITY_REL).read_text(encoding="utf-8"))
        return loaded
    t = store.read_table(DAILY_REL)
    sess = t.column("session").to_pylist()
    o, h, lo, c, v = (t.column(k).to_numpy() for k in ("open", "high", "low", "close", "volume"))
    syms = set(t.column("symbol").to_pylist())
    cal = set(xnys_sessions(P.BAR_START, P.BAR_END))
    hard = {
        "max_session_le_dev_end": max(sess) <= DEV_END,
        "min_session_ge_bar_start": min(sess) >= P.BAR_START,
        "all_symbols_are_members": syms <= set(symbols),
        "no_nan_prices": bool(np.isfinite(np.c_[o, h, lo, c]).all()),
        "prices_positive": bool((np.c_[o, h, lo, c] > 0).all()),
        "sessions_are_xnys": set(sess) <= cal,
        "no_duplicate_symbol_session": len(
            {(s, d) for s, d in zip(t.column("symbol").to_pylist(), sess, strict=True)}
        )
        == t.num_rows,
        "adjustment_split": set(t.column("adj").to_pylist()) == {P.ADJUSTMENT},
    }
    ohlc_bad = int(((h < np.maximum(o, c)) | (lo > np.minimum(o, c))).sum())
    per_symbol = pc.value_counts(t.column("symbol")).to_pylist()
    counts = {d["values"]: d["counts"] for d in per_symbol}
    expected = len(cal)
    desc: dict[str, Any] = {
        "rows": t.num_rows,
        "symbols": len(syms),
        "members_missing_entirely": sorted(set(symbols) - syms),
        "expected_sessions": expected,
        "symbols_with_full_coverage": sum(1 for n in counts.values() if n == expected),
        "min_sessions_per_symbol": min(counts.values()) if counts else 0,
        "ohlc_order_violations": ohlc_bad,
        "zero_volume_rows": int((v <= 0).sum()),
    }
    # cross-check against the 5-minute store (eligible read path): last 5-minute close vs the
    # official daily close, in bps, over the overlap
    if store.exists(RV_REL):
        rv = store.read_table(RV_REL)
        key = {
            (s, d): lc
            for s, d, lc in zip(
                rv.column("symbol").to_pylist(),
                rv.column("session").to_pylist(),
                rv.column("last_close").to_numpy(),
                strict=True,
            )
        }
        diffs = []
        for s, d, cl in zip(t.column("symbol").to_pylist(), sess, c, strict=True):
            lc = key.get((s, d))
            if lc and cl > 0:
                diffs.append(abs(lc / cl - 1) * 1e4)
        arr = np.array(diffs)
        desc["five_minute_cross_check"] = {
            "pairs": int(arr.size),
            "median_abs_bps": float(np.median(arr)) if arr.size else None,
            "p99_abs_bps": float(np.percentile(arr, 99)) if arr.size else None,
            "share_over_100bps": float(np.mean(arr > 100)) if arr.size else None,
        }
        hard["five_minute_close_agrees"] = bool(arr.size and np.percentile(arr, 99) < 100)
    report = {"hard": hard, "all_hard_pass": all(hard.values()), "descriptive": desc}
    store.write_json(INTEGRITY_REL, report)
    return report


def _finite(x: float) -> bool:
    return math.isfinite(x)
