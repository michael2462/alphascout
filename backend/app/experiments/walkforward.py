"""Walk-forward geometry and train-only parameter selection (M3 decision 2).

Rolling 6-month train / 2-month test windows stepping 2 months over the development period.
Selection sees only training-window metrics: `select_config` receives nothing from a test
window, so test results can never influence that fold's configuration. Only the selected
configuration is ever evaluated on the test window.
"""

import calendar as _cal
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.experiments.holdout import DEV_END, DEV_START, assert_development


@dataclass(frozen=True, slots=True)
class Fold:
    index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date

    def as_dict(self) -> dict[str, Any]:
        return {
            "fold": self.index,
            "train": [self.train_start.isoformat(), self.train_end.isoformat()],
            "test": [self.test_start.isoformat(), self.test_end.isoformat()],
        }


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, _cal.monthrange(y, m)[1]))


def make_folds(
    start: date = DEV_START,
    end: date = DEV_END,
    train_months: int = 6,
    test_months: int = 2,
    step_months: int = 2,
) -> list[Fold]:
    assert_development(end, "walk-forward range")
    folds: list[Fold] = []
    k = 0
    while True:
        tr_start = add_months(start, k * step_months)
        tr_end = add_months(tr_start, train_months) - timedelta(days=1)
        te_start = tr_end + timedelta(days=1)
        te_end = add_months(te_start, test_months) - timedelta(days=1)
        if te_end > end:
            return folds
        folds.append(Fold(k + 1, tr_start, tr_end, te_start, te_end))
        k += 1


@dataclass(frozen=True, slots=True)
class SelectionRule:
    metric: str = "expectancy_r"  # ledger, baseline costs
    min_trades: int = 50

    def as_dict(self) -> dict[str, Any]:
        return {"metric": self.metric, "min_trades": self.min_trades, "scenario": "baseline"}


def select_config(
    train_metrics: Mapping[str, Mapping[str, Any]], rule: SelectionRule
) -> str | None:
    """Best config hash by the rule's metric among configs with enough training trades.

    Ties break on total R, then on the config hash, so selection is deterministic. Returns
    None when no config qualifies (the fold is then reported as unselected, not forced)."""
    ok = [
        (h, m)
        for h, m in train_metrics.items()
        if m.get("trades", 0) >= rule.min_trades and m.get(rule.metric) is not None
    ]
    if not ok:
        return None
    ok.sort(key=lambda hm: (-hm[1][rule.metric], -(hm[1].get("total_r") or 0.0), hm[0]))
    return ok[0][0]
