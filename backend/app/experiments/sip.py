"""Stocks in Play study (`orb-sip-v1`): does selecting the day's most unusually active names
improve ORB trade quality, holding every other Strategy A rule fixed?

Protocol: docs/SIP_TEST_V1.md (frozen and hashed before any outcome is computed).

Two commands, both free and offline:
  build     the selection table (outcome-free): per symbol-day opening relative volume, rank,
            selected flag, liquidity (20-day dollar volume) and `max_source_ts` = 09:35 ET.
  evaluate  the frozen contrasts on the canonical walk-forward run's out-of-sample ledger
            (S1 vs A, vs a session-matched random selection, vs a liquidity-matched selection;
            gross and net R; screening folds 1-3, confirmation folds 4-6), the sensitivity
            table, and the $3,000 portfolio re-simulated with the selection as a gate.
Outputs: <data_dir>/research/sip/<config name>_run<id>/ with a manifest (code hash, source
state, reference hashes). The holdout is never read; Strategy A is never changed.
"""

import argparse
import hashlib
import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy.orm import Session, sessionmaker

from app.analytics.metrics import equity_metrics, trade_metrics
from app.backtest.data_access import ResearchDataAccess
from app.backtest.engine import collect_days, run_portfolio, superset_config
from app.backtest.quotes import QuoteCache
from app.backtest.run import DEFAULT_GRID, expand_grid
from app.backtest.service import _sessions_between, code_version
from app.config.settings import Settings, get_settings
from app.core.calendar import ET, MarketCalendar
from app.core.joblock import hold_heavy_job
from app.db.models import BacktestRun
from app.db.session import make_engine, make_session_factory
from app.experiments.holdout import assert_development
from app.market_data.alpaca import AlpacaMarketData
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore
from app.market_data.provider import MarketDataProvider
from app.obs.logging import configure_logging, get_logger
from app.strategies.research_gate import StaticGate
from app.strategies.selection import DECISION_ET, SelectionConfig, SelectionRow, rank_in_play
from app.universe.store import load as load_universe

log = get_logger("experiments.sip")
BAR = timedelta(minutes=5)
SCREEN_FOLDS = (1, 2, 3)
CONFIRM_FOLDS = (4, 5, 6)
BOOTSTRAP_DRAWS = 10_000
RANDOM_DRAWS = 5_000
SEED = 20261019
ALPHA = 0.05
LIQUIDITY_SESSIONS = 20
PRIMARY = SelectionConfig()
SENSITIVITY = (
    SelectionConfig(top_n=10),
    SelectionConfig(top_n=40),
    SelectionConfig(method="open_rvol_2bar"),
)
PROTOCOL_FILES = (
    "app/strategies/selection.py",
    "app/strategies/research_gate.py",
    "app/experiments/sip.py",
    "app/backtest/engine.py",
)
UNIVERSE = "m2-dev"


def protocol_hash(backend_root: Path) -> str:
    h = hashlib.sha256()
    for rel in PROTOCOL_FILES:
        h.update(rel.encode() + b"\0" + (backend_root / rel).read_bytes() + b"\0")
    return h.hexdigest()


# -- canonical signals ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    symbol: str
    session: date
    fold: int
    gross_r: float
    net_r: float


@dataclass(frozen=True)
class Canonical:
    run_id: int
    results_hash: str
    config_hash: str
    folds: list[dict[str, Any]]
    rows: list[Row]
    portfolio_metrics: dict[str, Any]  # out_of_sample[scenario]["portfolio"]


def load_canonical(sessions: sessionmaker[Session], data_dir: Path, run_id: int) -> Canonical:
    with sessions() as s:
        run = s.get(BacktestRun, run_id)
        if run is None or run.kind != "walkforward" or run.status != "succeeded":
            raise ValueError(f"run {run_id} is not a succeeded walk-forward run")
        ledger = Path(data_dir) / run.artifacts["oos_ledger_trades_baseline"]["path"]
        folds_path = Path(data_dir) / run.artifacts["folds"]["path"]
        results_hash, config_hash = str(run.results_hash), run.config_hash
        port = {sc: v["portfolio"] for sc, v in run.metrics["out_of_sample"].items()}
    folds = pq.read_table(folds_path).to_pylist()

    def fold_of(day: date) -> int:
        for f in folds:
            if f["test_start"] <= day <= f["test_end"]:
                return int(f["fold"])
        raise ValueError(f"session {day} outside every test window")

    rows = []
    for r in pq.read_table(ledger).to_pylist():
        assert_development(r["session"], "sip study")
        rows.append(
            Row(
                r["symbol"],
                r["session"],
                fold_of(r["session"]),
                float(r["gross_pnl"]) / float(r["risk_usd"]),
                float(r["r_multiple"]),
            )
        )
    rows.sort(key=lambda x: (x.session, x.symbol))
    return Canonical(run_id, results_hash, config_hash, folds, rows, port)


# -- selection table (outcome-free) ---------------------------------------------------------------


@dataclass
class _Vol:
    open1: float | None  # 09:30 bar volume
    open2: float | None  # 09:30 + 09:35 bar volume
    dollar: float  # session dollar volume (sum close x volume)
    segment: int


def build_volumes(
    access: ResearchDataAccess,
    calendar: MarketCalendar,
    symbols: Sequence[str],
    first_day: date,
    last_day: date,
    lookback: int,
) -> dict[str, dict[date, _Vol]]:
    """Per symbol-session volumes needed by every variant; one symbol in memory at a time."""
    warm = calendar.sessions_ending(
        calendar.previous_session(first_day), max(lookback, LIQUIDITY_SESSIONS) + 1
    )[0]
    out: dict[str, dict[date, _Vol]] = {}
    for n, sym in enumerate(symbols, start=1):
        per_day: dict[date, _Vol] = {}
        for seg_no, seg in enumerate(access.read_segments(sym, warm, last_day)):
            by_day: dict[date, list[Any]] = defaultdict(list)
            for b in seg:
                by_day[b.start.astimezone(ET).date()].append(b)
            for d, bars in by_day.items():
                s = calendar.session(d)
                assert s is not None
                v = {b.start: float(b.volume) for b in bars}
                o1 = v.get(s.open_utc)
                o2 = (
                    (o1 + v[s.open_utc + BAR])
                    if o1 is not None and (s.open_utc + BAR) in v
                    else None
                )
                per_day[d] = _Vol(o1, o2, float(sum(b.close * b.volume for b in bars)), seg_no)
        out[sym] = per_day
        if n % 50 == 0:
            log.info("sip_volumes_progress", symbols=n, of=len(symbols))
    return out


def selection_table(
    volumes: dict[str, dict[date, _Vol]],
    calendar: MarketCalendar,
    sessions_in_range: Sequence[date],
    cfg: SelectionConfig,
) -> list[SelectionRow]:
    rows: list[SelectionRow] = []
    for day in sessions_in_range:
        s = calendar.session(day)
        assert s is not None
        decision = datetime.combine(day, DECISION_ET, tzinfo=ET).astimezone(UTC)
        assert decision == s.open_utc + BAR, "09:35 ET must be the end of the 09:30 bar"
        prior = calendar.sessions_ending(calendar.previous_session(day), cfg.lookback_sessions)
        prior_liq = calendar.sessions_ending(calendar.previous_session(day), LIQUIDITY_SESSIONS)
        per_symbol: dict[str, tuple[float | None, float | None, float | None, float | None]] = {}
        for sym, days in volumes.items():
            today = days.get(day)
            if today is None:
                per_symbol[sym] = (None, None, None, None)
                continue
            seg = today.segment
            hist = [
                h
                for d in prior
                if d in days and days[d].segment == seg
                for h in [days[d].open1 if cfg.method == "open_rvol_1bar" else days[d].open2]
                if h is not None
            ]
            today_v = today.open1 if cfg.method == "open_rvol_1bar" else today.open2
            mean = statistics.fmean(hist) if len(hist) >= cfg.min_present else None
            rvol = today_v / mean if today_v is not None and mean is not None and mean > 0 else None
            liq = [days[d].dollar for d in prior_liq if d in days and days[d].segment == seg]
            per_symbol[sym] = (
                today_v,
                mean,
                rvol,
                statistics.fmean(liq) if len(liq) >= 15 else None,
            )
        ranks = rank_in_play({sym: v[2] for sym, v in per_symbol.items()}, cfg)
        for sym, (today_v, mean, rvol, liq_mean) in per_symbol.items():
            rank = ranks[sym]
            rows.append(
                SelectionRow(
                    sym,
                    day,
                    today_v,
                    mean,
                    rvol,
                    liq_mean,
                    rank,
                    rank is not None and rank <= cfg.top_n,
                    decision,
                )
            )
    return rows


# -- statistics -----------------------------------------------------------------------------------


def _by_session(rows: Sequence[Row]) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[date]]:
    days = sorted({r.session for r in rows})
    idx = {d: i for i, d in enumerate(days)}
    return (
        np.array([r.net_r for r in rows]),
        np.array([r.gross_r for r in rows]),
        np.array([idx[r.session] for r in rows]),
        days,
    )


def _block_diff(
    r: np.ndarray, sess: np.ndarray, a: np.ndarray, b: np.ndarray, rng: np.random.Generator
) -> dict[str, Any]:
    """mean(r[a]) - mean(r[b]) with a session-block bootstrap on sufficient statistics."""
    n_s = int(sess.max()) + 1
    sa, na = (
        np.bincount(sess, weights=r * a, minlength=n_s),
        np.bincount(sess, weights=a.astype(float), minlength=n_s),
    )
    sb, nb = (
        np.bincount(sess, weights=r * b, minlength=n_s),
        np.bincount(sess, weights=b.astype(float), minlength=n_s),
    )
    point = sa.sum() / max(na.sum(), 1) - sb.sum() / max(nb.sum(), 1)
    w = rng.multinomial(n_s, np.full(n_s, 1 / n_s), size=BOOTSTRAP_DRAWS).astype(float)
    d = (w @ sa) / np.maximum(w @ na, 1e-9) - (w @ sb) / np.maximum(w @ nb, 1e-9)
    lo, hi = np.percentile(d, [2.5, 97.5])
    return {
        "n_a": int(na.sum()),
        "n_b": int(nb.sum()),
        "mean_a": round(float(sa.sum() / max(na.sum(), 1)), 5),
        "mean_b": round(float(sb.sum() / max(nb.sum(), 1)), 5),
        "diff": round(float(point), 5),
        "ci95": [round(float(lo), 5), round(float(hi), 5)],
        "p_one_sided": round(float(np.mean(d <= 0.0)), 5),
        "draws": BOOTSTRAP_DRAWS,
    }


def _paired_sessions(
    per_session_diff: np.ndarray, n_total: int, rng: np.random.Generator
) -> dict[str, Any]:
    """Per-available-signal difference between two arms, bootstrapping sessions."""
    n_s = len(per_session_diff)
    w = rng.multinomial(n_s, np.full(n_s, 1 / n_s), size=BOOTSTRAP_DRAWS).astype(float)
    d = (w @ per_session_diff) / n_total
    lo, hi = np.percentile(d, [2.5, 97.5])
    return {
        "diff_per_available_signal": round(float(per_session_diff.sum() / n_total), 5),
        "ci95": [round(float(lo), 5), round(float(hi), 5)],
        "p_one_sided": round(float(np.mean(d <= 0.0)), 5),
    }


def contrasts(
    rows: Sequence[Row], keep: np.ndarray, liquidity: np.ndarray, outcome: str, seed: int
) -> dict[str, Any]:
    net, gross, sess, days = _by_session(rows)
    r = net if outcome == "net_r" else gross
    rng = np.random.default_rng(seed)
    n = len(r)
    n_s = len(days)
    by_s = [np.flatnonzero(sess == s) for s in range(n_s)]
    kept_s = np.array([int(keep[ix].sum()) for ix in by_s])
    s1_sum_s = np.array([float(r[ix][keep[ix]].sum()) for ix in by_s])
    out: dict[str, Any] = {
        "signals": n,
        "sessions": n_s,
        "retention": round(float(keep.mean()), 5),
        "kept": int(keep.sum()),
        "kept_per_session": {
            "mean": round(float(kept_s.mean()), 3),
            "p10": float(np.percentile(kept_s, 10)),
            "p50": float(np.percentile(kept_s, 50)),
            "p90": float(np.percentile(kept_s, 90)),
            "sessions_below_2": int((kept_s < 2).sum()),
        },
        "mean_all": round(float(r.mean()), 5),
        "mean_kept": round(float(r[keep].mean()), 5) if keep.any() else None,
        "r_per_available_signal": round(float(r[keep].sum() / n), 5),
        "uniform_drop_r_per_available": round(float(r.mean() * keep.mean()), 5),
    }
    # C1: kept vs vetoed.
    out["C1_kept_vs_vetoed"] = _block_diff(r, sess, keep, ~keep, rng)
    # C2: session-matched random selection (same number of symbols kept per session).
    sims = np.empty(RANDOM_DRAWS)
    for i in range(RANDOM_DRAWS):
        total = 0.0
        for ix, k in zip(by_s, kept_s, strict=True):
            if k:
                total += r[rng.permutation(ix)[:k]].sum()
        sims[i] = total / n
    s1_avail = float(s1_sum_s.sum() / n)
    out["C2_vs_random_matched"] = {
        "s1_r_per_available": round(s1_avail, 5),
        "random_mean": round(float(sims.mean()), 5),
        "random_sd": round(float(sims.std(ddof=1)), 5),
        "excess_per_available_signal": round(s1_avail - float(sims.mean()), 5),
        "p_one_sided": round(float((1 + np.sum(sims >= s1_avail)) / (1 + RANDOM_DRAWS)), 5),
        "draws": RANDOM_DRAWS,
    }
    # C3: liquidity-matched selection (same count per session, most liquid first).
    liq_sum_s = np.empty(n_s)
    for s, (ix, k) in enumerate(zip(by_s, kept_s, strict=True)):
        if k == 0:
            liq_sum_s[s] = 0.0
            continue
        order = ix[np.argsort(-np.nan_to_num(liquidity[ix], nan=-1.0), kind="stable")]
        liq_sum_s[s] = float(r[order[:k]].sum())
    out["C3_vs_liquidity_matched"] = {
        "liquidity_r_per_available": round(float(liq_sum_s.sum() / n), 5),
        **_paired_sessions(s1_sum_s - liq_sum_s, n, rng),
    }
    return out


def holm(p: dict[str, float]) -> dict[str, float]:
    items = sorted(p.items(), key=lambda kv: kv[1])
    out: dict[str, float] = {}
    running = 0.0
    for i, (k, v) in enumerate(items):
        running = max(running, min(1.0, (len(items) - i) * v))
        out[k] = round(running, 5)
    return out


def verdict(
    screen: dict[str, Any],
    confirm: dict[str, Any],
    screen_gross: dict[str, Any],
    confirm_gross: dict[str, Any],
) -> dict[str, Any]:
    p_screen = {
        "C1": screen["C1_kept_vs_vetoed"]["p_one_sided"],
        "C2": screen["C2_vs_random_matched"]["p_one_sided"],
        "C3": screen["C3_vs_liquidity_matched"]["p_one_sided"],
    }
    adj = holm(p_screen)
    p_confirm = {
        "C1": confirm["C1_kept_vs_vetoed"]["p_one_sided"],
        "C2": confirm["C2_vs_random_matched"]["p_one_sided"],
        "C3": confirm["C3_vs_liquidity_matched"]["p_one_sided"],
    }
    screen_ok = all(v < ALPHA for v in adj.values())
    confirm_ok = all(v < ALPHA for v in p_confirm.values())
    gross_ok = (
        screen_gross["C1_kept_vs_vetoed"]["diff"] >= 0
        and confirm_gross["C1_kept_vs_vetoed"]["diff"] >= 0
    )
    return {
        "holm_adjusted_screening_p": adj,
        "confirmation_p": p_confirm,
        "gross_r_kept_vs_vetoed_non_negative_both_halves": gross_ok,
        "verdict": "supported"
        if screen_ok and confirm_ok and gross_ok
        else "screen_only"
        if screen_ok
        else "confirm_only"
        if confirm_ok
        else "not_supported",
    }


# -- portfolio ------------------------------------------------------------------------------------


def portfolio_arms(
    sessions: sessionmaker[Session],
    access: ResearchDataAccess,
    calendar: MarketCalendar,
    symbols: Sequence[str],
    canon: Canonical,
    selected: set[tuple[str, date]],
    provider: MarketDataProvider | None = None,
) -> dict[str, Any]:
    """S1 frees capacity, so its portfolio reaches signals A never quoted; `provider` (free
    Alpaca reads) fills those few quote snapshots into the insert-only cache. Offline otherwise."""
    grid, _ = expand_grid(json.loads(DEFAULT_GRID.read_text(encoding="utf-8")))
    by_hash = {c.config_hash: c for c in grid}
    plans = [(f, by_hash[str(f["selected_config"])]) for f in canon.folds]
    first, last = plans[0][0]["test_start"], plans[-1][0]["test_end"]
    days = collect_days(
        symbols, access, superset_config([c.orb for c in grid]), calendar, first, last
    )
    quotes = QuoteCache(sessions, provider)
    decisions = {
        (d.symbol, d.session): ("pass" if (d.symbol, d.session) in selected else "reject")
        for d in days
    }
    out: dict[str, Any] = {}
    for sc_name in [sc.name for sc in grid[0].cost_scenarios]:
        res: dict[str, Any] = {}
        for arm, gate in (("A", None), ("S1", StaticGate(decisions))):
            equity = float(grid[0].risk.initial_capital)
            trades: list[Any] = []
            curve: list[tuple[date, float]] = []
            for f, cfg in plans:
                test = _sessions_between(calendar, f["test_start"], f["test_end"])
                port = run_portfolio(
                    days, cfg, quotes, cfg.scenario(sc_name), test, equity, gate=gate
                )
                equity = port.equity[-1][1] if port.equity else equity
                trades += port.trades
                curve += port.equity
            res[arm] = {
                **trade_metrics(trades),
                "equity": equity_metrics(curve, float(grid[0].risk.initial_capital)),
            }
        a_keys = (
            "trades",
            "expectancy_r",
            "net_pnl_usd",
            "win_rate",
            "profit_factor",
            "max_drawdown_usd",
        )
        stored = canon.portfolio_metrics[sc_name]
        if any(abs(float(res["A"][k] or 0) - float(stored[k] or 0)) > 1e-6 for k in a_keys):
            raise AssertionError(
                f"recomputed A portfolio differs from run {canon.run_id} ({sc_name})"
            )
        res["A_matches_canonical"] = True
        out[sc_name] = res
    out["quotes"] = {"requests": quotes.requests, "cache_hits": quotes.hits}
    return out


# -- orchestration --------------------------------------------------------------------------------


def out_dir(settings: Settings, cfg: SelectionConfig, run_id: int) -> Path:
    # One directory per variant: the name alone is shared by the sensitivity variants.
    d = (
        Path(settings.data_dir)
        / "research"
        / "sip"
        / f"{cfg.name}_{cfg.method}_top{cfg.top_n}_{cfg.config_hash[:8]}_run{run_id}"
    )
    d.mkdir(parents=True, exist_ok=True)
    return d


def _provenance(backend_root: Path) -> dict[str, Any]:
    v = code_version()
    return {
        "git_sha": v.git_sha,
        "git_dirty": v.git_dirty,
        "diff_sha256": v.diff_sha256,
        "protocol_sha256": protocol_hash(backend_root),
        "at": datetime.now(UTC).isoformat(),
    }


def cmd_build(args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session]) -> int:
    cal = MarketCalendar()
    canon = load_canonical(sessions, Path(settings.data_dir), args.run)
    with sessions() as s:
        u = load_universe(s, UNIVERSE)
        symbols, universe_hash = list(u.symbols), u.content_hash
    first, last = canon.folds[0]["test_start"], canon.folds[-1]["test_end"]
    access = ResearchDataAccess(EligibleBarReader(ParquetBarStore(settings.data_dir)), cal)
    lookback = max(c.lookback_sessions for c in (PRIMARY, *SENSITIVITY))
    volumes = build_volumes(access, cal, symbols, first, last, lookback)
    in_range = _sessions_between(cal, first, last)
    manifest: dict[str, Any] = {"run_id": args.run, "universe_hash": universe_hash, "variants": {}}
    for cfg in (PRIMARY, *SENSITIVITY):
        rows = selection_table(volumes, cal, in_range, cfg)
        if any(r.max_source_ts > datetime.combine(r.session, DECISION_ET, tzinfo=ET) for r in rows):
            raise AssertionError("selection used data after 09:35 ET")
        d = out_dir(settings, cfg, args.run)
        path = d / "selection.parquet"
        pq.write_table(pa.Table.from_pylist([asdict(r) for r in rows]), path, compression="zstd")
        sel = [r for r in rows if r.selected]
        per_day: dict[date, int] = defaultdict(int)
        for r in sel:
            per_day[r.session] += 1
        manifest["variants"][cfg.config_hash] = {
            "config": cfg.snapshot(),
            "rows": len(rows),
            "selected_symbol_days": len(sel),
            "selected_per_session": {
                "mean": round(statistics.fmean(per_day.values()), 2),
                "min": min(per_day.values()),
                "max": max(per_day.values()),
            },
            "eligible_share": round(sum(r.rvol is not None for r in rows) / len(rows), 4),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    manifest["provenance"] = _provenance(Path(__file__).resolve().parents[2])
    (out_dir(settings, PRIMARY, args.run) / "build_manifest.json").write_text(
        json.dumps(manifest, indent=1, default=str), encoding="utf-8"
    )
    print(json.dumps(manifest, indent=1, default=str))
    return 0


def _load_selected(
    settings: Settings, cfg: SelectionConfig, run_id: int
) -> tuple[set[tuple[str, date]], dict[tuple[str, date], float | None]]:
    rows = pq.read_table(out_dir(settings, cfg, run_id) / "selection.parquet").to_pylist()
    selected = {(r["symbol"], r["session"]) for r in rows if r["selected"]}
    liquidity = {(r["symbol"], r["session"]): r["dollar_volume_20d"] for r in rows}
    return selected, liquidity


def evaluate_ledger(
    canon: Canonical,
    selected: set[tuple[str, date]],
    liquidity: dict[tuple[str, date], float | None],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    halves = {
        "screening": [r for r in canon.rows if r.fold in SCREEN_FOLDS],
        "confirmation": [r for r in canon.rows if r.fold in CONFIRM_FOLDS],
    }
    for outcome in ("net_r", "gross_r"):
        out[outcome] = {}
        for i, (half, rows) in enumerate(halves.items()):
            keep = np.array([(r.symbol, r.session) in selected for r in rows])
            liq = np.array([float(liquidity.get((r.symbol, r.session)) or np.nan) for r in rows])
            out[outcome][half] = contrasts(rows, keep, liq, outcome, SEED + i)
    out["verdict"] = verdict(
        out["net_r"]["screening"],
        out["net_r"]["confirmation"],
        out["gross_r"]["screening"],
        out["gross_r"]["confirmation"],
    )
    return out


def cmd_evaluate(
    args: argparse.Namespace, settings: Settings, sessions: sessionmaker[Session]
) -> int:
    backend_root = Path(__file__).resolve().parents[2]
    canon = load_canonical(sessions, Path(settings.data_dir), args.run)
    report: dict[str, Any] = {
        "protocol": "sip-test-v1",
        "labels": [
            "development evidence, preliminary: run 9's out-of-sample data was examined once "
            "before by features-test-v1 (a related two-bar volume feature)",
            "retrospective reconstruction: on the Alpaca Basic plan the 09:30 SIP bar is visible "
            "at 09:45, so a 09:35 decision is not executable live on that feed",
        ],
        "reference": {
            "run_id": canon.run_id,
            "results_hash": canon.results_hash,
            "config_hash": canon.config_hash,
        },
        "primary": {"config": PRIMARY.snapshot(), "config_hash": PRIMARY.config_hash},
    }
    selected, liquidity = _load_selected(settings, PRIMARY, args.run)
    report["primary"]["ledger"] = evaluate_ledger(canon, selected, liquidity)
    report["sensitivity"] = {}
    for cfg in SENSITIVITY:
        sel_s, liq_s = _load_selected(settings, cfg, args.run)
        led = evaluate_ledger(canon, sel_s, liq_s)
        report["sensitivity"][cfg.config_hash] = {
            "config": cfg.snapshot(),
            **{
                o: {
                    h: {
                        k: led[o][h][k]
                        for k in (
                            "retention",
                            "mean_kept",
                            "mean_all",
                            "C1_kept_vs_vetoed",
                            "C2_vs_random_matched",
                            "C3_vs_liquidity_matched",
                        )
                    }
                    for h in ("screening", "confirmation")
                }
                for o in ("net_r", "gross_r")
            },
            "verdict": led["verdict"],
        }
    report["provenance"] = _provenance(backend_root)
    path = out_dir(settings, PRIMARY, args.run) / "evaluation.json"
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")  # ledger first
    if args.portfolio:
        cal = MarketCalendar()
        with sessions() as s:
            symbols = list(load_universe(s, UNIVERSE).symbols)
        access = ResearchDataAccess(EligibleBarReader(ParquetBarStore(settings.data_dir)), cal)
        provider = None
        if args.online_quotes:
            assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
            provider = AlpacaMarketData(
                settings.alpaca_api_key_id.get_secret_value(),
                settings.alpaca_api_secret_key.get_secret_value(),
                settings.alpaca_data_plan,
            )
        report["portfolio"] = portfolio_arms(
            sessions, access, cal, symbols, canon, selected, provider
        )
        path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    print(
        json.dumps({k: v for k, v in report.items() if k != "sensitivity"}, indent=1, default=str)
    )
    print("report", path)
    return 0


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="Stocks in Play selection study (orb-sip-v1)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("build", "evaluate"):
        sp = sub.add_parser(name)
        sp.add_argument("--run", type=int, default=9)
    sub.choices["evaluate"].add_argument("--portfolio", action="store_true")
    sub.choices["evaluate"].add_argument(
        "--online-quotes", action="store_true", help="fetch missing entry quotes (free Alpaca)"
    )
    args = p.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    hold_heavy_job("sip", Path(settings.data_dir))
    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    return {"build": cmd_build, "evaluate": cmd_evaluate}[args.cmd](args, settings, sessions)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
