"""kronos-test-v1 CLI (write-once, resumable, under the heavy-job lock):

python -m app.kronos.run bars        # daily bars for the 200 members (2024-07-01..2026-04-15)
python -m app.kronos.run rv          # realised variance from 5-minute bars (eligible path)
python -m app.kronos.run jobs        # session calendar, forecast jobs, integrity report
python -m app.kronos.run freeze      # protocol, code, runner, weight hashes; refuses after outputs
python -m app.kronos.run amend --reason ...  # record a code fix after the freeze, before outcomes
python -m app.kronos.run register    # record the runner's forecast files in the manifest
python -m app.kronos.run outcomes    # baselines, metrics, verdict (needs the freeze)
python -m app.kronos.run verify      # re-hash every stored file

The GPU step itself is `tools/kronos/run_forecasts.py` in its own environment.
"""

import argparse
import json
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx

from app.backtest.data_access import ResearchDataAccess
from app.config.settings import Settings, get_settings
from app.core.calendar import MarketCalendar
from app.core.joblock import hold_heavy_job
from app.kronos import data
from app.kronos import protocol as P
from app.kronos.store import KronosStore
from app.market_data.alpaca import DATA_BASE_URL, _AlpacaHttp
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore
from app.market_data.provider import MarketDataError
from app.shock.bars import Pager

DOC = Path(__file__).resolve().parents[3] / "docs" / "KRONOS_TEST_V1.md"


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _pager(settings: Settings) -> Pager:
    assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
    http = _AlpacaHttp(
        httpx.Client(base_url=DATA_BASE_URL, timeout=60.0),
        settings.alpaca_api_key_id.get_secret_value(),
        settings.alpaca_api_secret_key.get_secret_value(),
        6,
        time.sleep,
    )

    def pager(path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        return http.paginate(path, params)

    return pager


def cmd_bars(store: KronosStore, settings: Settings) -> None:
    syms = data.members(Path(settings.data_dir))
    _log(f"{len(syms)} members verified against the m2-dev symbols hash")
    data.pull_daily(store, _pager(settings), syms, log=_log)
    _log("daily bars stored")


def cmd_rv(store: KronosStore, settings: Settings) -> None:
    syms = data.members(Path(settings.data_dir))
    access = ResearchDataAccess(
        EligibleBarReader(ParquetBarStore(Path(settings.data_dir))), MarketCalendar()
    )
    data.build_rv(store, access, syms, log=_log)
    _log(f"rv stored; {len(access.reads)} symbol ranges read, all inside the development window")


def cmd_jobs(store: KronosStore, settings: Settings) -> None:
    syms = data.members(Path(settings.data_dir))
    _log(f"jobs: {data.build_jobs(store)}")
    rep = data.integrity(store, syms)
    _log(f"integrity: all hard checks pass = {rep['all_hard_pass']}")
    print(json.dumps(rep, indent=1, default=str))


def cmd_freeze(store: KronosStore, settings: Settings) -> None:
    from app.kronos import outcomes

    payload = outcomes.freeze(store, DOC if DOC.exists() else None)
    _log(
        f"frozen: protocol {payload['protocol_sha256'][:16]} code {payload['code_sha256'][:16]} "
        f"runner {payload['runner_sha256'][:16]} mismatches {payload['store_mismatches']}"
    )


def cmd_amend(store: KronosStore, reason: str) -> None:
    from app.kronos import outcomes

    rec = outcomes.amend(store, reason)
    _log(
        f"amendment {rec['n']}: code {rec['code_sha256_before'][:16]} -> "
        f"{rec['code_sha256_after'][:16]} ({rec['forecast_files_present']} forecast files present)"
    )


def cmd_register(store: KronosStore, settings: Settings) -> None:
    from app.kronos import outcomes

    n = outcomes.register_forecasts(store)
    _log(f"registered {n} forecast files")


def cmd_outcomes(store: KronosStore, settings: Settings) -> None:
    from app.kronos import outcomes

    res = outcomes.analyse(store)
    n = 1
    while store.exists(f"outcomes/results_{n}.json"):
        n += 1
    store.write_json(f"outcomes/results_{n}.json", res)
    store.write_text(f"outcomes/RESULTS_{n}.md", outcomes.render(res))
    _log(f"results {n} written; verdict {res['verdict']['verdict']}")


def cmd_verify(store: KronosStore, settings: Settings) -> None:
    bad = store.verify()
    print(json.dumps({"files": len(store.manifest()["files"]), "mismatches": bad}))
    if bad:
        sys.exit(1)


STEPS = {
    "bars": cmd_bars,
    "rv": cmd_rv,
    "jobs": cmd_jobs,
    "freeze": cmd_freeze,
    "register": cmd_register,
    "outcomes": cmd_outcomes,
    "verify": cmd_verify,
}


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="kronos-test-v1")
    p.add_argument("step", choices=[*STEPS, "amend"])
    p.add_argument("--data-dir", type=Path, default=None)
    p.add_argument("--reason", default="", help="amend: why the code changed after the freeze")
    args = p.parse_args(argv)
    settings = get_settings()
    data_dir = args.data_dir or Path(settings.data_dir)
    store = KronosStore(data_dir)
    store.set_meta("protocol", P.protocol())
    hold_heavy_job(f"kronos:{args.step}", data_dir)
    _log(f"== {args.step} ==")
    try:
        if args.step == "amend":
            cmd_amend(store, args.reason)
        else:
            STEPS[args.step](store, settings)
    except MarketDataError as exc:
        _log(f"{args.step} failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
