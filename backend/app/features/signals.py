"""The canonical ORB signals a feature study runs on: one walk-forward run's out-of-sample
ledger entries (baseline costs), with their fold and outcomes. Read-only."""

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import BacktestRun
from app.experiments.holdout import assert_development

SCREEN_FOLDS = (1, 2, 3)
CONFIRM_FOLDS = (4, 5, 6)


@dataclass(frozen=True, slots=True)
class Signal:
    symbol: str
    session: date
    fold: int
    decision_at: datetime  # bar close = earliest moment the signal is known = model entry time
    entry_quote_ts: datetime | None
    entry_bid: float
    entry_ask: float
    stop_raw: float
    factor: float
    shares: int
    exit_reason: str
    held_bars: int
    risk_usd: float
    gross_r: float
    net_r: float  # baseline costs

    @property
    def key(self) -> tuple[str, date]:
        return self.symbol, self.session


@dataclass(frozen=True)
class SignalSet:
    run_id: int
    results_hash: str
    config_hash: str
    folds: list[dict[str, Any]]
    signals: list[Signal]

    def by_fold(self, folds: tuple[int, ...]) -> list[Signal]:
        return [s for s in self.signals if s.fold in folds]


def load_signals(sessions: sessionmaker[Session], data_dir: Path, run_id: int) -> SignalSet:
    with sessions() as s:
        run = s.get(BacktestRun, run_id)
        if run is None or run.kind != "walkforward" or run.status != "succeeded":
            raise ValueError(f"run {run_id} is not a succeeded walk-forward run")
        ledger_meta = run.artifacts["oos_ledger_trades_baseline"]
        folds_meta = run.artifacts["folds"]
        results_hash, config_hash = str(run.results_hash), run.config_hash
    folds = pq.read_table(Path(data_dir) / folds_meta["path"]).to_pylist()
    rows = pq.read_table(Path(data_dir) / ledger_meta["path"]).to_pylist()

    def fold_of(day: date) -> int:
        for f in folds:
            if f["test_start"] <= day <= f["test_end"]:
                return int(f["fold"])
        raise ValueError(f"session {day} is outside every test window")

    out = []
    for r in rows:
        assert_development(r["session"], "feature study")
        out.append(
            Signal(
                symbol=r["symbol"],
                session=r["session"],
                fold=fold_of(r["session"]),
                decision_at=r["decision_at"],
                entry_quote_ts=r["entry_quote_ts"],
                entry_bid=float(r["entry_bid"]),
                entry_ask=float(r["entry_ask"]),
                stop_raw=float(r["stop_initial_raw"]),
                factor=float(r["factor"]),
                shares=int(r["shares"]),
                exit_reason=r["exit_reason"],
                held_bars=int(r["held_bars"]),
                risk_usd=float(r["risk_usd"]),
                gross_r=float(r["gross_pnl"]) / float(r["risk_usd"]),
                net_r=float(r["r_multiple"]),
            )
        )
    out.sort(key=lambda x: (x.decision_at, x.symbol))
    return SignalSet(run_id, results_hash, config_hash, folds, out)
