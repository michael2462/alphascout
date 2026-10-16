"""Build and freeze a development universe.

CLI:
    python -m app.universe.build                       # m2-dev, as of the latest completed session
    python -m app.universe.build --as-of 2026-10-15 --dry-run
"""

import argparse
import sys
from collections.abc import Sequence
from datetime import date

from app.config.settings import get_settings
from app.core.calendar import MarketCalendar
from app.db.models import Severity
from app.db.session import make_engine, make_session_factory
from app.market_data.alpaca import AlpacaAssets, AlpacaMarketData
from app.obs.events import record_event
from app.obs.logging import configure_logging
from app.universe.builder import DEFAULT_LABEL, DEFAULT_NAME, UniverseBuild, discover
from app.universe.listings import fetch_directory
from app.universe.rules import UniverseRules
from app.universe.store import persist

SOURCE = "universe.build"


def summarize(build: UniverseBuild) -> str:
    sel = build.selection
    lines = [
        f"{build.label} [{build.kind.upper()}] name={build.name} as_of={build.as_of}",
        f"  selected {len(sel.members)} symbols; content_hash={build.content_hash}",
        f"  symbols_hash={build.symbols_hash}",
        "  funnel: " + ", ".join(f"{k}={v}" for k, v in sel.funnel.items()),
        "  excluded: " + ", ".join(f"{k}={len(v)}" for k, v in sel.excluded.items()),
        f"  WARNING: {build.warning}",
    ]
    if sel.members:
        top = ", ".join(m.symbol for m in sel.members[:10])
        last = sel.members[-1]
        lines.append(f"  top 10: {top}")
        lines.append(f"  rank {last.rank}: {last.symbol} ADV ${last.adv_dollars:,.0f}/day")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="Build and freeze a development universe")
    p.add_argument("--name", default=DEFAULT_NAME)
    p.add_argument("--label", default=DEFAULT_LABEL)
    p.add_argument("--as-of", type=date.fromisoformat, default=None)
    p.add_argument("--dry-run", action="store_true", help="build and print, do not persist")
    args = p.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    if not settings.market_data_configured:
        print("Alpaca credentials are not set in the root .env.", file=sys.stderr)
        return 2
    assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
    key = settings.alpaca_api_key_id.get_secret_value()
    secret = settings.alpaca_api_secret_key.get_secret_value()

    build = discover(
        AlpacaAssets(key, secret, settings.alpaca_base_url),
        fetch_directory(),
        AlpacaMarketData(key, secret, settings.alpaca_data_plan),
        MarketCalendar(),
        UniverseRules(),
        name=args.name,
        label=args.label,
        as_of=args.as_of,
    )
    print(summarize(build))
    if args.dry_run:
        print("dry run: not persisted")
        return 0

    sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()))
    with sessions() as s:
        row = persist(s, build)
        record_event(
            s,
            "universe_frozen",
            Severity.INFO,
            SOURCE,
            message=f"{build.label} frozen with {row.symbol_count} symbols",
            payload={
                "name": build.name,
                "kind": build.kind,
                "as_of": build.as_of.isoformat(),
                "content_hash": build.content_hash,
                "symbols_hash": build.symbols_hash,
                "symbol_count": row.symbol_count,
            },
        )
        s.commit()
    print(f"frozen as universe id {row.id}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
