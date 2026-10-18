"""Backtest CLI (development period only; the holdout is locked for M8).

python -m app.backtest.run dev                  # ORB v1 defaults, full development period
python -m app.backtest.run walkforward          # predeclared grid, rolling 6m/2m folds
options: --grid PATH  --name NAME  --allow-dirty  --offline (cached quotes only)
"""

import argparse
import itertools
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.backtest.config import BacktestConfig
from app.backtest.data_access import ResearchDataAccess
from app.backtest.quotes import QuoteCache
from app.backtest.service import RunContext, run_dev, run_walkforward
from app.config.settings import get_settings
from app.core.calendar import MarketCalendar
from app.core.joblock import hold_heavy_job
from app.db.session import make_engine, make_session_factory
from app.experiments.walkforward import SelectionRule
from app.market_data.alpaca import AlpacaMarketData
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore
from app.obs.logging import configure_logging

DEFAULT_GRID = Path(__file__).parent / "grids" / "orb_v1.json"


def expand_grid(spec: dict[str, Any]) -> tuple[list[BacktestConfig], SelectionRule]:
    """Cartesian product of `vary` over `base`, in a fixed order."""
    keys = sorted(spec["vary"])
    configs = []
    for values in itertools.product(*(spec["vary"][k] for k in keys)):
        data: dict[str, Any] = json.loads(json.dumps(spec.get("base", {})))
        for dotted, v in zip(keys, values, strict=True):
            section, field = dotted.split(".")
            data.setdefault(section, {})[field] = v
        configs.append(BacktestConfig.model_validate(data))
    return configs, SelectionRule(**spec.get("selection", {}))


def research_access(data_dir: Path, calendar: MarketCalendar) -> ResearchDataAccess:
    """The only sanctioned construction of the raw store: wrapped in `EligibleBarReader` and the
    holdout-guarded `ResearchDataAccess`. Experiments import this instead of the store."""
    return ResearchDataAccess(EligibleBarReader(ParquetBarStore(data_dir)), calendar)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="ORB backtests on the frozen m2-dev universe")
    p.add_argument("mode", choices=["dev", "walkforward"])
    p.add_argument("--grid", type=Path, default=DEFAULT_GRID)
    p.add_argument("--name", default=None)
    p.add_argument("--allow-dirty", action="store_true")
    p.add_argument("--offline", action="store_true", help="use cached quotes only")
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    hold_heavy_job("backtest", Path(settings.data_dir))
    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    provider = None
    if not args.offline:
        if not settings.market_data_configured:
            print("Alpaca credentials not set; use --offline for cached quotes.", file=sys.stderr)
            return 2
        assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
        provider = AlpacaMarketData(
            settings.alpaca_api_key_id.get_secret_value(),
            settings.alpaca_api_secret_key.get_secret_value(),
            settings.alpaca_data_plan,
        )
    cal = MarketCalendar()
    ctx = RunContext(
        sessions=sessions,
        access=research_access(Path(settings.data_dir), cal),
        quotes=QuoteCache(sessions, provider),
        calendar=cal,
        artifacts_root=Path(settings.data_dir) / "backtests",
        allow_dirty=args.allow_dirty,
    )
    if args.mode == "dev":
        res = run_dev(ctx, BacktestConfig(), name=args.name or "orb_v1_dev")
    else:
        grid, rule = expand_grid(json.loads(args.grid.read_text(encoding="utf-8")))
        res = run_walkforward(ctx, grid, rule, name=args.name or "orb_v1_walkforward")
    print(f"run {res.run_id} succeeded; results_hash {res.results_hash}")
    print(f"quote requests {ctx.quotes.requests}, cache hits {ctx.quotes.hits}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
