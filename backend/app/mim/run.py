"""mim-test-v1 CLI (write-once, resumable, under the heavy-job lock):

python -m app.mim.run bars       # SIP minute and daily bars for SPY and QQQ (raw input)
python -m app.mim.run freeze     # record protocol + code (+ doc) hashes; refuses after outputs
python -m app.mim.run outcomes   # session table, trades, statistics (needs the freeze)
python -m app.mim.run verify     # re-hash every stored file
"""

import argparse
import json
import sys
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx

from app.config.settings import Settings, get_settings
from app.core.joblock import hold_heavy_job
from app.market_data.alpaca import DATA_BASE_URL, _AlpacaHttp
from app.market_data.provider import MarketDataError
from app.mim import data, outcomes
from app.mim import protocol as P
from app.shock.store import ShockStore

DOC = Path(__file__).resolve().parents[3] / "docs" / "MIM_TEST_V1.md"


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _pager(settings: Settings) -> data.Pager:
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


def cmd_bars(store: ShockStore, settings: Settings) -> None:
    pager = _pager(settings)
    data.pull_daily(store, pager, P.INSTRUMENTS, P.START, P.END)
    data.pull_minutes(store, pager, P.INSTRUMENTS, P.START, P.END, _log)
    _log("bars stored")


def cmd_freeze(store: ShockStore, settings: Settings) -> None:
    payload = outcomes.freeze(store, DOC if DOC.exists() else None)
    _log(
        f"frozen: protocol {payload['protocol_sha256'][:16]} code {payload['code_sha256'][:16]} "
        f"mismatches {payload['store_mismatches']}"
    )


def cmd_outcomes(store: ShockStore, settings: Settings) -> None:
    outcomes.build_trades(store)
    res = outcomes.analyse(store)
    n = 1
    while store.exists(f"outcomes/results_{n}.json"):
        n += 1
    store.write_json(f"outcomes/results_{n}.json", res)
    store.write_text(f"outcomes/RESULTS_{n}.md", outcomes.render(res))
    _log(f"results {n} written; verdict {res['verdict']['verdict']}")


def cmd_verify(store: ShockStore, settings: Settings) -> None:
    bad = store.verify()
    print(json.dumps({"files": len(store.manifest()["files"]), "mismatches": bad}))
    if bad:
        sys.exit(1)


STEPS = {"bars": cmd_bars, "freeze": cmd_freeze, "outcomes": cmd_outcomes, "verify": cmd_verify}


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - thin CLI wrapper
    p = argparse.ArgumentParser(description="mim-test-v1")
    p.add_argument("step", choices=list(STEPS))
    p.add_argument("--data-dir", type=Path, default=None)
    args = p.parse_args(argv)
    settings = get_settings()
    data_dir = args.data_dir or Path(settings.data_dir)
    store = ShockStore(data_dir, "mim")
    store.set_meta("protocol", P.protocol())
    hold_heavy_job(f"mim:{args.step}", data_dir)
    _log(f"== {args.step} ==")
    try:
        STEPS[args.step](store, settings)
    except MarketDataError as exc:
        _log(f"{args.step} failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
