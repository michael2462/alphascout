"""Research gate CLI (M4). Every paid command needs --budget-usd and a budget --scope.

python -m app.research.run verify --budget-usd 2           # news, EDGAR, one Opus call
python -m app.research.run pilot  --budget-usd 40 --n 200  # fold-1 training window only
python -m app.research.run report --scope m4-pilot
python -m app.research.run shadow --session 2026-10-19 --budget-usd 15   # prospective
python -m app.research.run evaluate --budget-usd N --sample 4000 [--batch] [--portfolio]
                                   [--offline]   # Strategy A vs B on run 9's signals
"""

import argparse
import json
import random
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from app.config.settings import Settings, get_settings
from app.core.calendar import MarketCalendar
from app.core.clock import SystemClock
from app.core.joblock import hold_heavy_job
from app.db.models import BacktestRun
from app.db.session import make_engine, make_session_factory
from app.domain.market import Feed
from app.experiments.holdout import HOLDOUT_END
from app.experiments.walkforward import make_folds
from app.market_data.alpaca import AlpacaMarketData
from app.market_data.backfill import BackfillRequest, run_backfill
from app.market_data.parquet_store import ParquetBarStore
from app.obs.logging import configure_logging
from app.research.bundle import cutoff_for
from app.research.client import Budget
from app.research.config import ResearchConfig
from app.research.factory import make_service, universe_info
from app.research.filings import SecClient, parse_acceptance
from app.research.report import projection, scope_report
from app.research.service import spent

PILOT_FIRST = date(2024, 11, 15)  # 21+ sessions after the first stored session (context)


def pilot_keys(
    settings: Settings, sessions: Any, reference_run: int, n: int, seed: int
) -> list[tuple[str, date]]:
    """Seeded sample of A-ledger symbol-days from fold 1's training window only."""
    fold1 = make_folds()[0]
    with sessions() as s:
        run = s.get(BacktestRun, reference_run)
        assert run is not None and run.status == "succeeded" and run.kind == "dev"
        path = Path(settings.data_dir) / run.artifacts["ledger_trades_baseline"]["path"]
    t = pq.read_table(path, columns=["symbol", "session"]).to_pylist()
    keys = sorted(
        {
            (r["symbol"], r["session"])
            for r in t
            if max(PILOT_FIRST, fold1.train_start) <= r["session"] <= fold1.train_end
        }
    )
    return sorted(random.Random(seed).sample(keys, min(n, len(keys))))  # noqa: S311 - sampling


def _budget(sessions: Any, scope: str, limit: float) -> Budget:
    return Budget(scope, Decimal(str(limit)), spent(sessions, scope))


def cmd_verify(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    cfg = ResearchConfig()
    keys = pilot_keys(settings, sessions, args.reference_run, 400, args.seed)
    svc = make_service(settings, sessions, cfg, "historical", [k[1] for k in keys], offline=False)
    # 1) EDGAR: acceptance time zone against the filing index header (ET by definition).
    if settings.sec_user_agent:
        sec = SecClient(settings.sec_user_agent.get_secret_value())
        body = sec.get_json("https://data.sec.gov/submissions/CIK0000320193.json")
        recent = body["filings"]["recent"]
        acc, raw = recent["accessionNumber"][0], recent["acceptanceDateTime"][0]
        idx = sec.get_json(
            f"https://www.sec.gov/Archives/edgar/data/320193/{acc.replace('-', '')}/index.json"
        )
        print("edgar: latest AAPL accession", acc, "acceptanceDateTime", raw)
        print("edgar: index.json keys", sorted((idx or {}).get("directory", {}).keys())[:8])
        print("edgar: acceptance instant", parse_acceptance(raw).isoformat())
    # 2) Bundles: first key with research items, then one real Opus call.
    budget = _budget(sessions, args.scope, args.budget_usd)
    for key in keys:
        b = svc.bundle(*key)
        if b.research_items:
            print(
                "bundle",
                key,
                "hash",
                b.bundle_hash[:16],
                "items",
                len(b.payload["items"]),
                "research_items",
                b.research_items,
            )
            d = svc.gates([key], budget, concurrency=1)[key]
            print("gate", d.gate, d.reason, json.dumps(d.metadata)[:400])
            break
    print(json.dumps(scope_report(sessions, args.scope, cfg.config_hash), indent=1, default=str))
    return 0


def cmd_pilot(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    cfg = ResearchConfig()
    keys = pilot_keys(settings, sessions, args.reference_run, args.n, args.seed)
    svc = make_service(settings, sessions, cfg, "historical", [k[1] for k in keys], offline=False)
    budget = _budget(sessions, args.scope, args.budget_usd)
    print(f"pilot: {len(keys)} symbol-days, config {cfg.config_hash[:16]}, spent {budget.spent}")
    decisions = svc.gates(keys, budget, concurrency=args.concurrency)
    called = [k for k in keys if decisions[k].metadata.get("called")]
    rng = random.Random(args.seed + 1)  # noqa: S311 - seeded sampling, not crypto
    probes = svc.probe(rng.sample(called, min(args.probe, len(called))), budget, args.concurrency)
    reask = svc.reask(
        rng.sample(called, min(args.stability, len(called))), 2, budget, args.concurrency
    )
    rep = scope_report(sessions, args.scope, cfg.config_hash, keys)
    rep["probe_results"] = {
        "n": len(probes),
        "valid": sum(p["valid"] for p in probes),
        "ticker_hits": sum(p.get("ticker_hit", False) for p in probes),
        "date_hits_within_3d": sum(p.get("date_hit", False) for p in probes),
    }
    agree = [
        sum(
            g == decisions[(r["symbol"], date.fromisoformat(r["session"]))].gate for g in r["gates"]
        )
        for r in reask
    ]
    rep["stability_results"] = {
        "bundles": len(reask),
        "reasks": 2 * len(reask),
        "agreeing_reasks": sum(agree),
    }
    rep["service"] = svc.stats
    rep["projection_4000"] = projection(rep, 4000)
    out = Path(args.out) if args.out else None
    text = json.dumps(rep, indent=1, default=str)
    if out:
        out.write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_report(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    print(
        json.dumps(
            scope_report(sessions, args.scope, ResearchConfig().config_hash), indent=1, default=str
        )
    )
    return 0


def cmd_shadow(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    """Prospective shadow gate for one session with the frozen configuration."""
    cfg = ResearchConfig()
    cal = MarketCalendar()
    session = args.session
    if not cal.is_trading_day(session) or session <= HOLDOUT_END:
        print(f"{session} is not a trading session after the holdout", file=sys.stderr)
        return 2
    cutoff = cutoff_for(session, cfg) + timedelta(seconds=cfg.availability_buffer_s)
    if SystemClock().now() < cutoff:
        print(
            f"too early: the {session} bundle can be built after {cutoff.isoformat()}",
            file=sys.stderr,
        )
        return 2
    uni = universe_info(sessions)
    prev = cal.previous_session(session)
    first = cal.next_session(HOLDOUT_END)
    if prev >= first:  # D-1 bars for members and context symbols (SIP history is complete by 08:00)
        assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
        provider = AlpacaMarketData(
            settings.alpaca_api_key_id.get_secret_value(),
            settings.alpaca_api_secret_key.get_secret_value(),
            settings.alpaca_data_plan,
        )
        run_backfill(
            BackfillRequest(
                symbols=(*uni.symbols, *cfg.context_symbols),
                start_day=max(first, cal.sessions_ending(prev, 25)[0]),
                end_day=prev,
                timeframe_minutes=5,
                feed=Feed.SIP,
            ),
            provider,
            ParquetBarStore(settings.data_dir),
            cal,
            sessions,
        )
    svc = make_service(settings, sessions, cfg, "prospective", [session], offline=False)
    budget = _budget(sessions, f"shadow-{session.isoformat()}", args.budget_usd)
    keys = [(s, session) for s in uni.symbols]
    decisions = svc.gates(keys, budget, concurrency=args.concurrency)
    rep = scope_report(sessions, budget.scope, cfg.config_hash, keys)
    rep["service"] = svc.stats
    print(json.dumps(rep, indent=1, default=str))
    passed = sorted(k[0] for k, d in decisions.items() if d.gate == "pass")
    print(f"shadow {session}: {len(passed)} pass of {len(keys)}: {', '.join(passed)}")
    return 0


def cmd_evaluate(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    """Strategy B on the canonical walk-forward's out-of-sample signals (contaminated)."""
    from app.backtest.data_access import ResearchDataAccess
    from app.backtest.quotes import QuoteCache
    from app.backtest.run import DEFAULT_GRID, expand_grid
    from app.backtest.service import RunContext
    from app.market_data.integrity import EligibleBarReader
    from app.research.evaluate import run_gated_evaluation

    cfg = ResearchConfig()
    cal = MarketCalendar()
    folds = make_folds()
    oos = [folds[0].test_start, folds[-1].test_end]
    svc = make_service(settings, sessions, cfg, "historical", oos, offline=args.offline)
    budget = None if args.offline else _budget(sessions, args.scope, args.budget_usd)

    def fetch(keys: Any) -> Any:
        if budget is None:
            return svc.gates(keys, None)
        if args.batch:
            return svc.gates_batch(keys, budget)
        return svc.gates(keys, budget, concurrency=args.concurrency)

    provider = None
    if not args.offline:
        assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
        provider = AlpacaMarketData(
            settings.alpaca_api_key_id.get_secret_value(),
            settings.alpaca_api_secret_key.get_secret_value(),
            settings.alpaca_data_plan,
        )
    ctx = RunContext(
        sessions=sessions,
        access=ResearchDataAccess(EligibleBarReader(ParquetBarStore(settings.data_dir)), cal),
        quotes=QuoteCache(sessions, provider),
        calendar=cal,
        artifacts_root=Path(settings.data_dir) / "backtests",
        allow_dirty=args.allow_dirty,
    )
    grid, _ = expand_grid(json.loads(DEFAULT_GRID.read_text(encoding="utf-8")))
    res = run_gated_evaluation(
        ctx,
        grid,
        cfg,
        fetch,
        reference_run=args.reference_run,
        sample_size=None if args.sample == 0 else args.sample,
        seed=args.seed,
        portfolio=args.portfolio,
    )
    print(f"gated run {res.run_id} succeeded; results_hash {res.results_hash}")
    print(json.dumps(res.metrics["success_gate"], indent=1, default=str))
    print("service", svc.stats, "spent", budget.spent if budget else 0)
    return 0


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="Claude research gate (M4)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("verify", "pilot", "shadow"):
        sp = sub.add_parser(name)
        sp.add_argument("--budget-usd", type=float, required=True)
        sp.add_argument("--concurrency", type=int, default=4)
        sp.add_argument("--seed", type=int, default=17)
        sp.add_argument("--reference-run", type=int, default=8)
    sub.choices["verify"].add_argument("--scope", default="m4-pilot")
    sub.choices["pilot"].add_argument("--scope", default="m4-pilot")
    sub.choices["pilot"].add_argument("--n", type=int, default=200)
    sub.choices["pilot"].add_argument("--probe", type=int, default=40)
    sub.choices["pilot"].add_argument("--stability", type=int, default=20)
    sub.choices["pilot"].add_argument("--out", default=None)
    sub.choices["shadow"].add_argument("--session", type=date.fromisoformat, required=True)
    ev = sub.add_parser("evaluate")
    ev.add_argument("--budget-usd", type=float, default=0.0)
    ev.add_argument("--scope", default="m4-sample")
    ev.add_argument("--sample", type=int, default=4000, help="0 = every A symbol-day")
    ev.add_argument("--seed", type=int, default=20261017)
    ev.add_argument("--reference-run", type=int, default=9)
    ev.add_argument("--concurrency", type=int, default=4)
    ev.add_argument("--batch", action="store_true", help="Message Batches (50%% price)")
    ev.add_argument("--portfolio", action="store_true")
    ev.add_argument("--offline", action="store_true", help="cached verdicts only")
    ev.add_argument("--allow-dirty", action="store_true")
    rp = sub.add_parser("report")
    rp.add_argument("--scope", required=True)
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    hold_heavy_job("research", Path(settings.data_dir))
    offline = getattr(args, "offline", False)
    if args.cmd != "report" and not offline and not settings.research_configured:
        print("ANTHROPIC_API_KEY is not set in the root .env", file=sys.stderr)
        return 2
    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    handler = {
        "verify": cmd_verify,
        "pilot": cmd_pilot,
        "report": cmd_report,
        "shadow": cmd_shadow,
        "evaluate": cmd_evaluate,
    }
    return handler[args.cmd](args, settings, sessions)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
