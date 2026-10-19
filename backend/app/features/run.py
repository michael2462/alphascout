"""Feature study CLI (steps 1-2 of the Analyst Framework). Everything is free and offline
except `latency --drift`, which reads historical quotes from Alpaca.

python -m app.features.run features --run 9          # features-v1 table + manifest
python -m app.features.run screen   --run 9          # frozen features-test-v1 protocol
python -m app.features.run latency  --run 9 [--drift 400]
python -m app.features.run power    --run 9
Outputs: <data_dir>/research/features/
"""

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from app.backtest.data_access import ResearchDataAccess
from app.backtest.run import DEFAULT_GRID, expand_grid
from app.backtest.service import code_version
from app.config.settings import Settings, get_settings
from app.core.calendar import ET, MarketCalendar
from app.core.joblock import hold_heavy_job
from app.db.models import BacktestRun
from app.db.session import make_engine, make_session_factory
from app.features.compute import FEATURES_VERSION, FeatureEngine, write_features
from app.features.extended import ExtendedBarAccess, ext_root
from app.features.latency import delayed_entry, quote_drift
from app.features.power import power_report
from app.features.screen import PROTOCOL_VERSION, code_hash, pooled_summary, run_protocol, summarize
from app.features.sectors import load_sector_map
from app.features.signals import load_signals
from app.market_data.alpaca import AlpacaMarketData
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore
from app.obs.logging import configure_logging
from app.research.factory import universe_info

PACKAGE = Path(__file__).parent


def out_dir(settings: Settings) -> Path:
    d = Path(settings.data_dir) / "research" / "features"
    d.mkdir(parents=True, exist_ok=True)
    return d


def features_path(settings: Settings, run_id: int) -> Path:
    return out_dir(settings) / f"{FEATURES_VERSION}_run{run_id}.parquet"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")


def _provenance() -> dict[str, Any]:
    v = code_version()
    return {
        "git_sha": v.git_sha,
        "git_dirty": v.git_dirty,
        "diff_sha256": v.diff_sha256,
        "features_code_sha256": code_hash(PACKAGE),
        "at": datetime.now(UTC).isoformat(),
    }


def cmd_features(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    cal = MarketCalendar()
    sig = load_signals(sessions, Path(settings.data_dir), args.run)
    access = ResearchDataAccess(EligibleBarReader(ParquetBarStore(settings.data_dir)), cal)
    ext = (
        None
        if args.no_ext
        else ExtendedBarAccess(EligibleBarReader(ParquetBarStore(ext_root(settings.data_dir))), cal)
    )
    sector_map = load_sector_map(Path(settings.data_dir))
    sic_path = Path(settings.data_dir) / "research" / "sic_codes.json"
    cik_map = (
        {
            s: int(v["cik"])
            for s, v in json.loads(sic_path.read_text(encoding="utf-8"))["symbols"].items()
        }
        if sic_path.exists()
        else {}
    )
    engine = FeatureEngine(cal, access, ext, sessions, sector_map, cik_map)
    engine.prepare(sig.signals)
    rows = engine.compute_all(sig.signals)
    path = features_path(settings, args.run)
    manifest = write_features(rows, path)
    manifest.update(
        {
            "run_id": sig.run_id,
            "run_results_hash": sig.results_hash,
            "run_config_hash": sig.config_hash,
            "universe_hash": universe_info(sessions).content_hash,
            "provenance": _provenance(),
            "descriptives": pooled_summary([r.as_dict() for r in rows]),
        }
    )
    _write_json(path.with_suffix(".manifest.json"), manifest)
    print(
        json.dumps(
            {k: v for k, v in manifest.items() if k != "descriptives"}, indent=1, default=str
        )
    )
    print(json.dumps(manifest["descriptives"], indent=1, default=str))
    return 0


def cmd_screen(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    path = features_path(settings, args.run)
    rows = pq.read_table(path).to_pylist()
    manifest = json.loads(path.with_suffix(".manifest.json").read_text(encoding="utf-8"))
    report = run_protocol(rows, PACKAGE)
    report["inputs"] = {
        "features_file": path.name,
        "features_sha256": manifest["sha256"],
        "run_id": manifest["run_id"],
        "run_results_hash": manifest["run_results_hash"],
    }
    report["provenance"] = _provenance()
    out = out_dir(settings) / f"{PROTOCOL_VERSION}_run{args.run}.json"
    _write_json(out, report)
    print("\n".join(summarize(report)))
    print("report", out, "code_sha256", report["code_sha256"])
    return 0


def cmd_latency(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    cal = MarketCalendar()
    sig = load_signals(sessions, Path(settings.data_dir), args.run)
    access = ResearchDataAccess(EligibleBarReader(ParquetBarStore(settings.data_dir)), cal)
    grid, _ = expand_grid(json.loads(DEFAULT_GRID.read_text(encoding="utf-8")))
    fold_cfg = {int(f["fold"]): str(f["selected_config"]) for f in sig.folds}
    uni = universe_info(sessions)
    results, summary = delayed_entry(sig.signals, access, cal, grid, fold_cfg, uni.symbols)
    pq.write_table(
        pa.Table.from_pylist([asdict(r) for r in results]),
        out_dir(settings) / f"latency_delayed_run{args.run}.parquet",
    )
    report: dict[str, Any] = {"delayed_entry": summary, "provenance": _provenance()}
    if args.drift:
        assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
        provider = AlpacaMarketData(
            settings.alpaca_api_key_id.get_secret_value(),
            settings.alpaca_api_secret_key.get_secret_value(),
            settings.alpaca_data_plan,
        )
        # Model entry price (raw): the open of the bar starting at T, read from the eligible store.
        opens: dict[Any, float] = {}
        for s in sig.signals:
            segs = access.read_segments(s.symbol, s.session, s.session)
            for b in (b for seg in segs for b in seg):
                if b.start == s.decision_at:
                    opens[(s.symbol, s.session)] = b.open / s.factor
        drift, dsum = quote_drift(sig.signals, provider, opens, args.drift, seed=args.seed)
        pq.write_table(
            pa.Table.from_pylist(
                [
                    {
                        **asdict(r),
                        "ask_move_r": json.dumps(r.ask_move_r),
                        "marketable": json.dumps(r.marketable),
                    }
                    for r in drift
                ]
            ),
            out_dir(settings) / f"latency_drift_run{args.run}.parquet",
        )
        report["quote_drift"] = dsum
    _write_json(out_dir(settings) / f"latency_run{args.run}.json", report)
    print(json.dumps(report, indent=1, default=str))
    return 0


def cmd_power(args: argparse.Namespace, settings: Settings, sessions: Any) -> int:
    sig = load_signals(sessions, Path(settings.data_dir), args.run)
    with sessions() as s:
        run = s.get(BacktestRun, args.run)
        assert run is not None
        port_sd = float(run.metrics["out_of_sample"]["baseline"]["portfolio"]["std_r"])
    report = power_report([x.net_r for x in sig.signals], [x.session for x in sig.signals], port_sd)
    report["provenance"] = _provenance()
    _write_json(out_dir(settings) / f"power_run{args.run}.json", report)
    print(json.dumps(report, indent=1, default=str))
    return 0


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="ORB context features: build, screen, latency, power")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("features", "screen", "latency", "power"):
        sp = sub.add_parser(name)
        sp.add_argument("--run", type=int, default=9, help="canonical walk-forward run id")
    sub.choices["features"].add_argument(
        "--no-ext", action="store_true", help="skip pre-market features"
    )
    sub.choices["latency"].add_argument(
        "--drift", type=int, default=0, help="quote-drift sample size (Alpaca reads)"
    )
    sub.choices["latency"].add_argument("--seed", type=int, default=20261018)
    args = p.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    hold_heavy_job("features", Path(settings.data_dir))
    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    handler = {
        "features": cmd_features,
        "screen": cmd_screen,
        "latency": cmd_latency,
        "power": cmd_power,
    }
    return handler[args.cmd](args, settings, sessions)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["ET", "hashlib", "main", "sys"]
