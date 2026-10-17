"""Backtest runs: provenance, orchestration, artifacts and persistence.

Every run row records the universe content hash, the integrity-boundary registry hash, the
config hash (also stored in `config_snapshots`), the git SHA with a dirty flag, and a hash of
the backend source actually executed. Detailed results (signals, trades, equity) are Parquet
artifacts under data/backtests/run_<id>/ whose sha256 is stored in the row; `results_hash`
covers the metrics and every result row. Finished rows are immutable (database trigger).
"""

import fnmatch
import hashlib
import re
import subprocess
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.analytics.metrics import equity_metrics, trade_metrics
from app.backtest.config import BASELINE, BacktestConfig
from app.backtest.data_access import ResearchDataAccess
from app.backtest.engine import (
    PortfolioResult,
    SignalRecord,
    TradeRecord,
    collect_days,
    run_ledger,
    run_portfolio,
    superset_config,
)
from app.backtest.quotes import QuoteCache
from app.config.settings import get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import Clock, SystemClock
from app.db.models import BacktestRun, BarIngestion, Severity
from app.db.repositories import ConfigSnapshotRepository, canonical_hash
from app.experiments.holdout import DEV_END, DEV_START, HOLDOUT_END, HOLDOUT_START
from app.experiments.walkforward import Fold, SelectionRule, make_folds, select_config
from app.market_data.integrity import registry_hash
from app.obs.events import record_event
from app.obs.logging import get_logger
from app.universe.store import load as load_universe

SOURCE = "backtest"
REPO_ROOT = Path(__file__).resolve().parents[3]
log = get_logger(SOURCE)


class DirtyTreeError(RuntimeError):
    pass


class SourceStateLeakError(RuntimeError):
    pass


# The source snapshot holds only tracked modifications and genuinely untracked, non-ignored
# source files. Everything .gitignore matches is excluded, and this denylist is applied on top
# so secrets, data, caches, environments, weights and logs stay out even if .gitignore misses.
SNAPSHOT_POLICY = "gitignore+denylist-v1"
SNAPSHOT_DENY_DIRS = frozenset(
    {
        "data",
        "hf_cache",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        "htmlcov",
        "dist",
        "test-results",
        "playwright-report",
        "blob-report",
        "logs",
        "models",
        "weights",
    }
)
SNAPSHOT_DENY_FILES = (
    ".env",
    ".env.*",
    "*.log",
    "*.parquet",
    "*.safetensors",
    "*.pt",
    "*.pth",
    "*.ckpt",
    "*.bin",
    "*.onnx",
    "*.gguf",
    "*.h5",
    "*.pkl",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "*credential*",
    "*secret*",
    ".coverage",
    "*.pyc",
    "*.zip",
    "*.patch",
    "*.db",
    "*.sqlite",
)
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def snapshot_excluded(path: str) -> bool:
    parts = path.lower().split("/")
    return any(p in SNAPSHOT_DENY_DIRS for p in parts[:-1]) or any(
        fnmatch.fnmatchcase(parts[-1], g) for g in SNAPSHOT_DENY_FILES
    )


def configured_secrets() -> tuple[str, ...]:
    """Credential values from the root .env; they must never appear in a source snapshot."""
    s = get_settings()
    keys = (s.alpaca_api_key_id, s.alpaca_api_secret_key, s.anthropic_api_key)
    return tuple(k.get_secret_value() for k in keys if k is not None)


@dataclass(frozen=True, slots=True)
class CodeVersion:
    git_sha: str
    git_dirty: bool
    code_hash: str  # sha256 over backend/app sources as executed (tracked + untracked)
    diff_sha256: str = ""  # sha256 of the snapshot (tracked diff + untracked)
    tracked_diff: bytes = b""  # `git diff HEAD --binary` restricted to allowed paths
    untracked: tuple[tuple[str, bytes], ...] = ()  # (path, content) of allowed untracked files
    excluded: tuple[str, ...] = ()  # changed/untracked paths left out by the denylist (names)

    def check_no_secrets(self, forbidden: Sequence[str] = ()) -> None:
        needles = [v.encode() for v in forbidden if len(v) >= 12]
        for name, blob in (("source_state.patch", self.tracked_diff), *self.untracked):
            if PRIVATE_KEY.search(blob) or any(n in blob for n in needles):
                raise SourceStateLeakError(f"{name} contains a credential; snapshot not written")

    def write_source_state(self, out_dir: Path, forbidden: Sequence[str] = ()) -> dict[str, Any]:
        """Save the uncommitted state next to the run so it can be rebuilt for review:
        `git checkout <git_sha>`, `git apply source_state.patch`, unzip untracked files.
        Refuses (writes nothing) if a forbidden credential value or private key appears."""
        self.check_no_secrets(forbidden)
        out_dir.mkdir(parents=True, exist_ok=True)
        patch = out_dir / "source_state.patch"
        patch.write_bytes(self.tracked_diff)
        archive = out_dir / "source_untracked.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for path, content in self.untracked:
                info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))  # deterministic
                z.writestr(info, content)
        return {
            "git_sha": self.git_sha,
            "git_dirty": self.git_dirty,
            "diff_sha256": self.diff_sha256,
            "patch_sha256": hashlib.sha256(patch.read_bytes()).hexdigest(),
            "untracked_files": len(self.untracked),
            "untracked_zip_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "exclusion_policy": SNAPSHOT_POLICY,
            "excluded_paths": list(self.excluded),
        }


def code_version(repo: Path = REPO_ROOT) -> CodeVersion:
    def git(*args: str, stdin: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
        # Fixed git arguments, no shell; git is resolved from PATH like any developer tool.
        r = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo,
            input=stdin,
            capture_output=True,
            check=False,
        )
        if r.returncode not in ok:
            raise subprocess.CalledProcessError(r.returncode, ["git", *args], r.stdout, r.stderr)
        return r.stdout

    def paths(out: bytes) -> list[str]:
        return sorted(p for p in out.decode().split("\0") if p)

    sha = git("rev-parse", "HEAD").decode().strip()
    dirty = bool(git("status", "--porcelain").strip())
    files = sorted(
        f for f in git("ls-files", "-co", "--exclude-standard", "backend/app").decode().split() if f
    )
    h = hashlib.sha256()
    for f in files:
        p = repo / f
        if p.is_file():
            h.update(f.encode())
            h.update(b"\0")
            h.update(p.read_bytes())
    # Snapshot candidates: tracked modifications and untracked, non-ignored files only.
    changed = paths(git("diff", "HEAD", "--name-only", "-z"))
    new = paths(git("ls-files", "-o", "--exclude-standard", "-z"))
    candidates = sorted(set(changed) | set(new))
    # Defence in depth: drop anything a .gitignore pattern matches, even if tracked.
    ignored: set[str] = set()
    if candidates:
        listing = "\0".join(candidates).encode()
        out = git("check-ignore", "--no-index", "-z", "--stdin", stdin=listing, ok=(0, 1))
        ignored = set(paths(out))
    allowed = {p for p in candidates if p not in ignored and not snapshot_excluded(p)}
    excluded = tuple(sorted(p for p in candidates if p not in ignored and p not in allowed))
    keep = [p for p in changed if p in allowed]
    tracked = git("--literal-pathspecs", "diff", "HEAD", "--binary", "--", *keep) if keep else b""
    untracked = tuple(
        (f, (repo / f).read_bytes()) for f in new if f in allowed and (repo / f).is_file()
    )
    d = hashlib.sha256(tracked)
    for path, content in untracked:
        d.update(b"\0" + path.encode() + b"\0" + content)
    return CodeVersion(sha, dirty, h.hexdigest(), d.hexdigest(), tracked, untracked, excluded)


def warning_text(universe_warning: str) -> str:
    return (
        f"{universe_warning} Backtest results on this universe are development evidence only. "
        f"The final holdout ({HOLDOUT_START}..{HOLDOUT_END}) is locked for M8 and was not read."
    )


@dataclass
class RunContext:
    sessions: sessionmaker[Session]
    access: ResearchDataAccess
    quotes: QuoteCache
    calendar: MarketCalendar
    artifacts_root: Path
    universe_name: str = "m2-dev"
    allow_dirty: bool = False
    clock: Clock | None = None
    version: CodeVersion | None = None  # injectable for tests


# -- serialisation ------------------------------------------------------------------------------


def _round(v: Any) -> Any:
    return round(v, 6) if isinstance(v, float) else v


def trade_rows(trades: Sequence[TradeRecord]) -> list[dict[str, Any]]:
    return [{k: _round(v) for k, v in t.flat().items()} for t in trades]


def signal_rows(signals: Sequence[SignalRecord]) -> list[dict[str, Any]]:
    return [{k: _round(v) for k, v in asdict(s).items()} for s in signals]


def equity_rows(p: PortfolioResult) -> list[dict[str, Any]]:
    return [{"session": d, "equity": e} for d, e in p.equity]


def write_artifacts(
    root: Path, run_id: int, tables: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    out_dir = root / f"run_{run_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, Any] = {}
    for name, rows in sorted(tables.items()):
        path = out_dir / f"{name}.parquet"
        table = pa.Table.from_pylist(rows) if rows else pa.table({})
        pq.write_table(table, path, compression="zstd")
        meta[name] = {
            "path": path.relative_to(root.parent).as_posix(),
            "rows": len(rows),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    return meta


# -- funnel and quote usage --------------------------------------------------------------------

QUOTE_REJECTIONS = ("no_entry_quote", "stale_entry_quote", "no_two_sided_quote")
STOP_REJECTIONS = ("adjustment_mismatch", "invalid_stop", "stop_too_tight", "stop_too_wide")
FILL_REJECTIONS = ("next_bar_missing", "limit_not_filled")
RISK_CASH = ("already_entered_today", "capacity", "daily_loss_limit", "insufficient_settled_cash")


def ledger_funnel(triggers_total: int, signals: Sequence[SignalRecord]) -> dict[str, Any]:
    """ORB triggers -> valid entry quote -> spread -> stop/split checks -> fill -> sizing ->
    ledger entries. Triggers after a same-day entry are never evaluated (one entry per day)."""
    c = Counter(s.outcome for s in signals)
    stages: list[tuple[str, int]] = [("orb_triggers", triggers_total)]
    n = len(signals)
    stages.append(("evaluated_not_after_same_day_entry", n))
    n -= sum(c[r] for r in QUOTE_REJECTIONS)
    stages.append(("valid_entry_quote", n))
    n -= c["spread_too_wide"]
    stages.append(("spread_pass", n))
    n -= sum(c[r] for r in STOP_REJECTIONS)
    stages.append(("stop_and_split_checks_pass", n))
    n -= sum(c[r] for r in FILL_REJECTIONS)
    stages.append(("entry_filled_at_next_open", n))
    n -= c["size_below_one_share"]
    stages.append(("sizing_pass", n))
    if n != c["entered"]:
        raise AssertionError(f"ledger funnel does not reconcile: {n} != {c['entered']}")
    return {
        "stages": [{"stage": k, "count": v} for k, v in stages],
        "outcomes": dict(sorted(c.items())),
    }


def portfolio_funnel(port: PortfolioResult) -> dict[str, Any]:
    """Every candidate trigger ends in exactly one bucket: an entry-check rejection, a
    risk/cash rejection, or an executed trade.

    Stored as is (it is covered by `results_hash`). `passed_entry_checks` is only
    candidates minus entry-check rejections, NOT a stage count: the portfolio applies the
    daily loss limit, the one-entry-per-symbol rule and capacity *before* any entry check, so
    most of those candidates were never checked. Report with `portfolio_funnel_stages`."""
    sk = dict(port.skipped)
    risk_cash = {k: sk.get(k, 0) for k in RISK_CASH}
    checks = {k: v for k, v in sorted(sk.items()) if k not in RISK_CASH}
    executed = len(port.trades)
    if port.candidates != sum(sk.values()) + executed:
        raise AssertionError("portfolio funnel does not reconcile")
    return {
        "candidates": port.candidates,
        "rejected_by_entry_checks": checks,
        "passed_entry_checks": port.candidates - sum(checks.values()),
        "rejected_by_risk_or_cash": risk_cash,
        "executed": executed,
    }


def portfolio_funnel_stages(f: dict[str, Any]) -> list[dict[str, Any]]:
    """The stored portfolio funnel in the order the simulation evaluates it (reporting only:
    derived from the stored counts, never stored, so results hashes are unaffected)."""
    risk, checks = f["rejected_by_risk_or_cash"], f["rejected_by_entry_checks"]
    n = f["candidates"]
    stages: list[tuple[str, int]] = [("orb_triggers", n)]
    for removed, stage in (
        (risk.get("daily_loss_limit", 0), "within_daily_loss_limit"),
        (risk.get("already_entered_today", 0), "symbol_not_entered_today"),
        (risk.get("capacity", 0), "entry_checks_evaluated"),  # capacity free: checks run
        (sum(checks.get(r, 0) for r in QUOTE_REJECTIONS), "valid_entry_quote"),
        (checks.get("spread_too_wide", 0), "spread_pass"),
        (sum(checks.get(r, 0) for r in STOP_REJECTIONS), "stop_and_split_checks_pass"),
        (sum(checks.get(r, 0) for r in FILL_REJECTIONS), "entry_filled_at_next_open"),
        (checks.get("size_below_one_share", 0), "sizing_pass"),
        (risk.get("insufficient_settled_cash", 0), "settled_cash_pass"),
    ):
        n -= removed
        stages.append((stage, n))
    known = {*QUOTE_REJECTIONS, "spread_too_wide", *STOP_REJECTIONS, *FILL_REJECTIONS}
    if set(checks) - known - {"size_below_one_share"} or n != f["executed"]:
        raise AssertionError("portfolio funnel stages do not reconcile")
    stages.append(("executed", n))
    return [{"stage": k, "count": v} for k, v in stages]


def add_funnels(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Element-wise sum of two portfolio funnels (walk-forward folds)."""
    out: dict[str, Any] = {}
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) or isinstance(vb, dict):
            out[k] = add_funnels(va or {}, vb or {})
        else:
            out[k] = (va or 0) + (vb or 0)
    return out


def quote_effects(
    signals: Sequence[SignalRecord], fallback: dict[str, dict[str, int]]
) -> dict[str, Any]:
    """Deterministic effects of quote availability on results (part of results_hash). The
    operational counters (requests, cache hits, fetch time) are in data_provenance instead,
    because a cached rerun legitimately differs there."""
    c = Counter(s.outcome for s in signals)
    return {
        "entry_rejections_missing_or_stale_quote": {r: c[r] for r in QUOTE_REJECTIONS},
        "exits_using_fallback_spread": fallback,
    }


def _fallbacks(trades: Sequence[TradeRecord]) -> int:
    return sum(t.costed.cost_fallback for t in trades)


# -- persistence --------------------------------------------------------------------------------


def _start(
    ctx: RunContext,
    kind: str,
    name: str,
    config_hash: str,
    config_payload: dict[str, Any],
    first: date,
    last: date,
) -> tuple[int, CodeVersion]:
    version = ctx.version or code_version()
    if version.git_dirty and not ctx.allow_dirty:
        raise DirtyTreeError("working tree is dirty; commit first or pass --allow-dirty")
    with ctx.sessions() as s:
        u = load_universe(s, ctx.universe_name)
        stored = ConfigSnapshotRepository(s).put(
            f"backtest_{kind}", config_payload, version.git_sha
        )
        assert stored == config_hash
        ingestion = s.scalar(
            select(BarIngestion.id)
            .where(BarIngestion.universe_hash == u.content_hash, BarIngestion.status == "succeeded")
            .order_by(BarIngestion.id.desc())
        )
        row = BacktestRun(
            status="running",
            kind=kind,
            name=name,
            universe_name=u.name,
            universe_hash=u.content_hash,
            registry_hash=registry_hash(),
            config_hash=config_hash,
            git_sha=version.git_sha,
            git_dirty=version.git_dirty,
            code_hash=version.code_hash,
            range_start=first,
            range_end=last,
            data_provenance={"bar_ingestion_id": ingestion, "feed": "sip", "timeframe": 5},
            warning=warning_text(u.warning),
        )
        s.add(row)
        s.flush()
        row.data_provenance = {
            **row.data_provenance,
            "source_state": version.write_source_state(
                ctx.artifacts_root / f"run_{row.id}", configured_secrets()
            ),
        }
        record_event(
            s,
            "backtest_started",
            Severity.INFO,
            SOURCE,
            payload={
                "run_id": row.id,
                "kind": kind,
                "config_hash": config_hash,
                "git_sha": version.git_sha,
                "git_dirty": version.git_dirty,
                "diff_sha256": version.diff_sha256,
            },
        )
        s.commit()
        return row.id, version


def _finish(
    ctx: RunContext, run_id: int, metrics: dict[str, Any], tables: dict[str, list[dict[str, Any]]]
) -> str:
    artifacts = write_artifacts(ctx.artifacts_root, run_id, tables)
    results_hash = canonical_hash({"metrics": metrics, "tables": tables})
    clock = ctx.clock or SystemClock()
    with ctx.sessions() as s:
        row = s.get(BacktestRun, run_id)
        assert row is not None
        row.status = "succeeded"
        row.completed_at = clock.now()
        row.metrics = metrics
        row.artifacts = artifacts
        row.results_hash = results_hash
        row.data_provenance = {
            **row.data_provenance,
            "quote_requests": ctx.quotes.requests,
            "quote_cache_hits": ctx.quotes.hits,
            "quote_fetch_seconds": round(ctx.quotes.fetch_seconds, 1),
            "quote_snapshots_fetched": ctx.quotes.fetched,
            "quote_snapshots_fetched_without_valid_quote": ctx.quotes.fetched_none,
            "bar_reads": len(ctx.access.reads),
            "last_session_read": (
                max(r[2] for r in ctx.access.reads).isoformat() if ctx.access.reads else None
            ),
        }
        record_event(
            s,
            "backtest_succeeded",
            Severity.INFO,
            SOURCE,
            payload={"run_id": run_id, "results_hash": results_hash},
        )
        s.commit()
    return results_hash


def _fail(ctx: RunContext, run_id: int, exc: Exception) -> None:
    clock = ctx.clock or SystemClock()
    with ctx.sessions() as s:
        row = s.get(BacktestRun, run_id)
        assert row is not None
        row.status = "failed"
        row.completed_at = clock.now()
        row.error = f"{type(exc).__name__}: {exc}"[:2000]
        record_event(
            s,
            "backtest_failed",
            Severity.ERROR,
            SOURCE,
            message=row.error,
            payload={"run_id": run_id},
        )
        s.commit()


def _sessions_between(cal: MarketCalendar, first: date, last: date) -> list[date]:
    out, d = [], first
    while d <= last:
        if cal.is_trading_day(d):
            out.append(d)
        d = cal.next_session(d)
    return out


def _symbols(ctx: RunContext) -> list[str]:
    with ctx.sessions() as s:
        return load_universe(s, ctx.universe_name).symbols


# -- development run ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: int
    results_hash: str
    metrics: dict[str, Any]


def run_dev(
    ctx: RunContext,
    cfg: BacktestConfig,
    name: str = "orb_v1_dev",
    first: date = DEV_START,
    last: date = DEV_END,
) -> RunResult:
    payload = {"kind": "dev", **cfg.snapshot(), "range": [first.isoformat(), last.isoformat()]}
    config_hash = canonical_hash(payload)
    run_id, _ = _start(ctx, "dev", name, config_hash, payload, first, last)
    try:
        days = collect_days(_symbols(ctx), ctx.access, cfg.orb, ctx.calendar, first, last)
        ledger = run_ledger(days, cfg, ctx.quotes)
        sessions = _sessions_between(ctx.calendar, first, last)
        start_eq = float(cfg.risk.initial_capital)
        tables: dict[str, list[dict[str, Any]]] = {"signals": signal_rows(ledger.signals)}
        metrics: dict[str, Any] = {"strategy_config_hash": cfg.config_hash, "scenarios": {}}
        ports: dict[str, PortfolioResult] = {}
        for sc in cfg.cost_scenarios:
            port = run_portfolio(days, cfg, ctx.quotes, sc, sessions, start_eq)
            ports[sc.name] = port
            tables[f"ledger_trades_{sc.name}"] = trade_rows(ledger.trades[sc.name])
            tables[f"portfolio_trades_{sc.name}"] = trade_rows(port.trades)
            tables[f"equity_{sc.name}"] = equity_rows(port)
            metrics["scenarios"][sc.name] = {
                "ledger": trade_metrics(ledger.trades[sc.name]),
                "portfolio": {
                    **trade_metrics(port.trades),
                    "equity": equity_metrics(port.equity, start_eq),
                    "skipped": port.skipped,
                },
            }
        metrics["signals"] = _signal_summary(ledger.signals)
        metrics["funnel"] = {
            "ledger": ledger_funnel(ledger.triggers_total, ledger.signals),
            "portfolio": {n: portfolio_funnel(p) for n, p in ports.items()},
        }
        metrics["quotes"] = quote_effects(
            ledger.signals,
            {
                n: {"ledger": _fallbacks(ledger.trades[n]), "portfolio": _fallbacks(p.trades)}
                for n, p in ports.items()
            },
        )
        results_hash = _finish(ctx, run_id, metrics, tables)
    except Exception as exc:
        _fail(ctx, run_id, exc)
        raise
    return RunResult(run_id, results_hash, metrics)


def _signal_summary(signals: Sequence[SignalRecord]) -> dict[str, Any]:
    out: dict[str, int] = {}
    for s in signals:
        out[s.outcome] = out.get(s.outcome, 0) + 1
    return {"evaluated": len(signals), "outcomes": dict(sorted(out.items()))}


# -- walk-forward -------------------------------------------------------------------------------


def run_walkforward(
    ctx: RunContext,
    grid: Sequence[BacktestConfig],
    rule: SelectionRule,
    folds: Sequence[Fold] | None = None,
    name: str = "orb_v1_walkforward",
) -> RunResult:
    folds = list(folds or make_folds())
    by_hash = {c.config_hash: c for c in grid}
    if len(by_hash) != len(grid):
        raise ValueError("grid contains duplicate configurations")
    payload = {
        "kind": "walkforward",
        "grid": [c.snapshot() for c in grid],
        "folds": [f.as_dict() for f in folds],
        "selection": rule.as_dict(),
    }
    config_hash = canonical_hash(payload)
    first, last = folds[0].train_start, folds[-1].test_end
    run_id, _ = _start(ctx, "walkforward", name, config_hash, payload, first, last)
    try:
        with ctx.sessions() as s:
            repo = ConfigSnapshotRepository(s)
            for c in grid:
                repo.put("backtest_config", c.snapshot())
            s.commit()
        days = collect_days(
            _symbols(ctx),
            ctx.access,
            superset_config([c.orb for c in grid]),
            ctx.calendar,
            first,
            last,
        )
        scenarios = [sc.name for sc in grid[0].cost_scenarios]
        oos_ledger: dict[str, list[TradeRecord]] = {n: [] for n in scenarios}
        oos_port: dict[str, list[TradeRecord]] = {n: [] for n in scenarios}
        oos_curve: dict[str, list[tuple[date, float]]] = {n: [] for n in scenarios}
        equity = {n: float(grid[0].risk.initial_capital) for n in scenarios}
        fold_rows: list[dict[str, Any]] = []
        train_rows: list[dict[str, Any]] = []
        oos_signals: list[SignalRecord] = []
        oos_triggers = 0
        oos_port_funnel: dict[str, dict[str, Any]] = {n: {} for n in scenarios}
        fold_metrics = []
        for fold in folds:
            train = set(_sessions_between(ctx.calendar, fold.train_start, fold.train_end))
            # Selection input: training-window ledger metrics only (baseline costs).
            train_metrics = {
                h: trade_metrics(run_ledger(days, c, ctx.quotes, train).trades[BASELINE])
                for h, c in sorted(by_hash.items())
            }
            for h, m in train_metrics.items():
                train_rows.append(
                    {
                        "fold": fold.index,
                        "config_hash": h,
                        **{k: m.get(k) for k in ("trades", "expectancy_r", "total_r")},
                    }
                )
            chosen = select_config(train_metrics, rule)
            entry: dict[str, Any] = {
                **fold.as_dict(),
                "selected_config": chosen,
                "train_selected": train_metrics.get(chosen) if chosen else None,
            }
            if chosen is not None:
                cfg = by_hash[chosen]
                test_sessions = _sessions_between(ctx.calendar, fold.test_start, fold.test_end)
                led = run_ledger(days, cfg, ctx.quotes, set(test_sessions))
                oos_signals += led.signals
                oos_triggers += led.triggers_total
                entry["test_results"] = {}
                for sc in cfg.cost_scenarios:
                    port = run_portfolio(days, cfg, ctx.quotes, sc, test_sessions, equity[sc.name])
                    equity[sc.name] = port.equity[-1][1] if port.equity else equity[sc.name]
                    oos_ledger[sc.name] += led.trades[sc.name]
                    oos_port[sc.name] += port.trades
                    oos_curve[sc.name] += port.equity
                    oos_port_funnel[sc.name] = add_funnels(
                        oos_port_funnel[sc.name], portfolio_funnel(port)
                    )
                    entry["test_results"][sc.name] = {
                        "ledger": trade_metrics(led.trades[sc.name]),
                        "portfolio": trade_metrics(port.trades),
                    }
            fold_metrics.append(entry)
            fold_rows.append(
                {
                    "fold": fold.index,
                    "train_start": fold.train_start,
                    "train_end": fold.train_end,
                    "test_start": fold.test_start,
                    "test_end": fold.test_end,
                    "selected_config": chosen,
                }
            )
            log.info("walkforward_fold", fold=fold.index, selected=chosen)
        start_eq = float(grid[0].risk.initial_capital)
        metrics: dict[str, Any] = {
            "configs_evaluated": len(grid),
            "selection": rule.as_dict(),
            "folds": fold_metrics,
            "out_of_sample": {
                n: {
                    "ledger": trade_metrics(oos_ledger[n]),
                    "portfolio": {
                        **trade_metrics(oos_port[n]),
                        "equity": equity_metrics(oos_curve[n], start_eq),
                    },
                }
                for n in scenarios
            },
        }
        metrics["funnel"] = {
            "ledger": ledger_funnel(oos_triggers, oos_signals),
            "portfolio": oos_port_funnel,
        }
        metrics["quotes"] = quote_effects(
            oos_signals,
            {
                n: {"ledger": _fallbacks(oos_ledger[n]), "portfolio": _fallbacks(oos_port[n])}
                for n in scenarios
            },
        )
        tables: dict[str, list[dict[str, Any]]] = {"folds": fold_rows, "train_metrics": train_rows}
        for n in scenarios:
            tables[f"oos_ledger_trades_{n}"] = trade_rows(oos_ledger[n])
            tables[f"oos_portfolio_trades_{n}"] = trade_rows(oos_port[n])
            tables[f"oos_equity_{n}"] = [{"session": d, "equity": e} for d, e in oos_curve[n]]
        results_hash = _finish(ctx, run_id, metrics, tables)
    except Exception as exc:
        _fail(ctx, run_id, exc)
        raise
    return RunResult(run_id, results_hash, metrics)
