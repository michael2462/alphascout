"""Strategy A vs Strategy B on the same out-of-sample ORB signals (M4 steps 5/5b).

1. The canonical walk-forward run (default 9) fixes the folds and each fold's selected config.
   A's out-of-sample ledger and portfolio are recomputed from cache and must equal run 9's
   stored fold metrics exactly, which proves both strategies see the same candidate signals.
2. A seeded sample of A-ledger symbol-days, stratified by fold (or all of them), gets research
   gates (historical mode: always labelled contaminated).
3. Ledger arms on the sampled symbol-days: A, B (Claude gate), B-passthrough (no research
   evidence counts as pass), N (news/filings presence, no Claude), and Flat. B is an exact
   subset of A, so retention and the kept-vs-rejected split are exact.
4. The predeclared success gate (analytics.compare) at baseline costs.
Optionally the $3,000 portfolio is re-simulated with the gate (verdicts fetched lazily until a
fixed point is reached), since freed capacity can admit signals A skipped.
"""

import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.analytics.compare import GateInputs, success_gate
from app.analytics.metrics import equity_metrics, trade_metrics
from app.backtest.config import BASELINE, BacktestConfig
from app.backtest.engine import (
    TradeRecord,
    collect_days,
    run_ledger,
    run_portfolio,
    superset_config,
)
from app.backtest.service import (
    RunContext,
    RunResult,
    _fail,
    _finish,
    _sessions_between,
    _start,
    _symbols,
    trade_rows,
)
from app.db.models import BacktestRun
from app.db.repositories import canonical_hash
from app.experiments.walkforward import Fold, make_folds
from app.obs.logging import get_logger
from app.research.config import ResearchConfig
from app.research.gate import NO_RESEARCH_ITEMS, GateDecision
from app.strategies.research_gate import INSUFFICIENT, PASS, RecordingGate, StaticGate

log = get_logger("research.evaluate")
Key = tuple[str, date]
Fetch = Callable[[Sequence[Key]], dict[Key, GateDecision]]


class ReferenceMismatch(AssertionError):
    """Recomputed Strategy A does not equal the canonical run: signals would differ."""


@dataclass(frozen=True)
class FoldPlan:
    index: int
    test_start: date
    test_end: date
    cfg: BacktestConfig


def reference_folds(
    ctx: RunContext,
    grid: Sequence[BacktestConfig],
    run_id: int,
    folds: Sequence[Fold] | None = None,
) -> tuple[list[FoldPlan], dict[str, Any], str]:
    by_hash = {c.config_hash: c for c in grid}
    with ctx.sessions() as s:
        run = s.get(BacktestRun, run_id)
        if run is None or run.status != "succeeded" or run.kind != "walkforward":
            raise ReferenceMismatch(f"run {run_id} is not a succeeded walk-forward run")
        metrics, results_hash = run.metrics, str(run.results_hash)
    plans = []
    for f, stored in zip(folds or make_folds(), metrics["folds"], strict=True):
        if [f.test_start.isoformat(), f.test_end.isoformat()] != [str(x) for x in stored["test"]]:
            raise ReferenceMismatch(f"fold {f.index} geometry differs from run {run_id}")
        chosen = stored["selected_config"]
        if chosen not in by_hash:
            raise ReferenceMismatch(f"fold {f.index}: selected config {chosen} is not in the grid")
        plans.append(FoldPlan(f.index, f.test_start, f.test_end, by_hash[chosen]))
    return plans, metrics, results_hash


def stratified_sample(by_fold: dict[int, list[Key]], size: int | None, seed: int) -> list[Key]:
    total = sum(len(v) for v in by_fold.values())
    if size is None or size >= total:
        return sorted(k for v in by_fold.values() for k in v)
    out: list[Key] = []
    for fold, keys in sorted(by_fold.items()):
        k = round(size * len(keys) / total)
        out += random.Random(seed + fold).sample(sorted(keys), min(k, len(keys)))  # noqa: S311
    return sorted(out)


def _by_session(trades: Sequence[TradeRecord]) -> dict[date, list[float]]:
    out: dict[date, list[float]] = defaultdict(list)
    for t in trades:
        out[t.session].append(t.costed.r_multiple)
    return dict(out)


def _breakdown(
    trades: Sequence[TradeRecord], gates: dict[Key, GateDecision], field: str
) -> dict[str, Any]:
    groups: dict[str, list[TradeRecord]] = defaultdict(list)
    for t in trades:
        d = gates[(t.symbol, t.session)]
        value = d.reason if field == "reason" else d.metadata.get(field)
        groups[str(value)].append(t)
    return {
        k: {"trades": len(v), "expectancy_r": trade_metrics(v).get("expectancy_r")}
        for k, v in sorted(groups.items())
    }


def run_gated_evaluation(
    ctx: RunContext,
    grid: Sequence[BacktestConfig],
    research: ResearchConfig,
    fetch: Fetch,
    *,
    reference_run: int = 9,
    sample_size: int | None = 4000,
    seed: int = 20261017,
    portfolio: bool = False,
    name: str = "orb_v1_gated_sample",
    folds: Sequence[Fold] | None = None,
) -> RunResult:
    folds = list(folds or make_folds())
    plans, ref_metrics, ref_hash = reference_folds(ctx, grid, reference_run, folds)
    payload = {
        "kind": "gated",
        "reference_run": reference_run,
        "reference_results_hash": ref_hash,
        "research_config": research.snapshot(),
        "sample_size": sample_size,
        "seed": seed,
        "portfolio": portfolio,
        "grid": [c.snapshot() for c in grid],
    }
    config_hash = canonical_hash(payload)
    run_id, _ = _start(
        ctx, "gated", name, config_hash, payload, folds[0].train_start, folds[-1].test_end
    )
    try:
        with ctx.sessions() as s:
            row = s.get(BacktestRun, run_id)
            assert row is not None
            row.contaminated = True
            row.research_config_hash = research.config_hash
            row.reference_run_id = reference_run
            row.warning = (
                row.warning + " Historical Claude results are contaminated (model knowledge "
                "may cover this period): development evidence only."
            )
            s.commit()
        days = collect_days(
            _symbols(ctx),
            ctx.access,
            superset_config([c.orb for c in grid]),
            ctx.calendar,
            folds[0].train_start,
            folds[-1].test_end,
        )
        scenarios = [sc.name for sc in grid[0].cost_scenarios]
        # 1) Strategy A recomputed and checked against the canonical run, fold by fold.
        a_full: dict[int, Any] = {}
        by_fold: dict[int, list[Key]] = {}
        for plan, stored in zip(plans, ref_metrics["folds"], strict=True):
            test = set(_sessions_between(ctx.calendar, plan.test_start, plan.test_end))
            led = run_ledger(days, plan.cfg, ctx.quotes, test)
            for sc in scenarios:
                if canonical_hash(trade_metrics(led.trades[sc])) != canonical_hash(
                    stored["test_results"][sc]["ledger"]
                ):
                    raise ReferenceMismatch(
                        f"fold {plan.index} {sc}: A differs from run {reference_run}"
                    )
            a_full[plan.index] = led
            by_fold[plan.index] = [(t.symbol, t.session) for t in led.trades[BASELINE]]
        sample = stratified_sample(by_fold, sample_size, seed)
        sample_set = set(sample)
        log.info("gated_sample", symbol_days=len(sample), of=sum(len(v) for v in by_fold.values()))

        # 2) Research gates for the sample (cached first; new calls only within the budget).
        gates = fetch(sample)
        decisions = {k: d.gate for k, d in gates.items()}
        passthrough = {
            k: (PASS if d.reason == NO_RESEARCH_ITEMS else d.gate) for k, d in gates.items()
        }
        presence = {
            k: (INSUFFICIENT if d.reason == NO_RESEARCH_ITEMS else PASS) for k, d in gates.items()
        }

        # 3) Ledger arms on the sampled symbol-days.
        arms: dict[str, dict[str, list[TradeRecord]]] = {
            a: {sc: [] for sc in scenarios} for a in ("A", "B", "B_passthrough", "N")
        }
        for plan in plans:
            test = set(_sessions_between(ctx.calendar, plan.test_start, plan.test_end))
            sub = [d for d in days if (d.symbol, d.session) in sample_set and d.session in test]
            runs = {
                "A": run_ledger(sub, plan.cfg, ctx.quotes, test),
                "B": run_ledger(sub, plan.cfg, ctx.quotes, test, gate=StaticGate(decisions)),
                "B_passthrough": run_ledger(
                    sub, plan.cfg, ctx.quotes, test, gate=StaticGate(passthrough)
                ),
                "N": run_ledger(sub, plan.cfg, ctx.quotes, test, gate=StaticGate(presence)),
            }
            full_keys = {(t.symbol, t.session) for t in a_full[plan.index].trades[BASELINE]}
            if {
                (t.symbol, t.session) for t in runs["A"].trades[BASELINE]
            } != full_keys & sample_set:
                raise ReferenceMismatch(
                    f"fold {plan.index}: sampled A is not A restricted to the sample"
                )
            for arm, led in runs.items():
                for sc in scenarios:
                    arms[arm][sc] += led.trades[sc]

        n_a = len(arms["A"][BASELINE])
        metrics: dict[str, Any] = {
            "contaminated": True,
            "reference_run": reference_run,
            "reference_results_hash": ref_hash,
            "research_config_hash": research.config_hash,
            "sample": {
                "symbol_days": len(sample),
                "of_a_symbol_days": sum(len(v) for v in by_fold.values()),
                "by_fold": {str(f): len(sample_set & set(v)) for f, v in by_fold.items()},
                "seed": seed,
            },
            "gates": {
                "gate": _count(d.gate for d in gates.values()),
                "reason": _count(d.reason for d in gates.values()),
                "called": sum(bool(d.metadata.get("called")) for d in gates.values()),
                "recognized_subject": sum(
                    bool(d.metadata.get("recognized_subject")) for d in gates.values()
                ),
            },
            "ledger": {
                sc: {
                    arm: {
                        **trade_metrics(arms[arm][sc]),
                        "retention": round(len(arms[arm][sc]) / n_a, 6) if n_a else None,
                    }
                    for arm in arms
                }
                | {"Flat": {"trades": 0, "expectancy_r": 0.0, "net_pnl_usd": 0.0}}
                for sc in scenarios
            },
            "success_gate": success_gate(
                GateInputs(
                    _by_session(arms["A"][BASELINE]),
                    _by_session(arms["B"][BASELINE]),
                    _by_session(arms["N"][BASELINE]),
                )
            ),
            "breakdown": {
                field: {
                    "all_a_trades": _breakdown(arms["A"][BASELINE], gates, field),
                }
                for field in ("reason", "catalyst", "confidence", "recognized_subject")
            },
            "by_fold": {
                str(plan.index): {
                    arm: trade_metrics(
                        [
                            t
                            for t in arms[arm][BASELINE]
                            if plan.test_start <= t.session <= plan.test_end
                        ]
                    ).get("expectancy_r")
                    for arm in ("A", "B", "N")
                }
                for plan in plans
            },
        }
        tables: dict[str, list[dict[str, Any]]] = {
            "sample_gates": [
                {
                    "symbol": k[0],
                    "session": k[1],
                    "gate": gates[k].gate,
                    "reason": gates[k].reason,
                    "catalyst": gates[k].metadata.get("catalyst"),
                    "recognized_subject": gates[k].metadata.get("recognized_subject"),
                }
                for k in sample
            ],
        }
        for arm in ("A", "B"):
            for sc in scenarios:
                tables[f"ledger_{arm}_{sc}"] = trade_rows(arms[arm][sc])

        if portfolio:
            metrics["portfolio"] = _gated_portfolio(
                ctx, plans, days, scenarios, fetch, tables, ref_metrics
            )
        results_hash = _finish(ctx, run_id, metrics, tables)
    except Exception as exc:
        _fail(ctx, run_id, exc)
        raise
    return RunResult(run_id, results_hash, metrics)


def _gated_portfolio(
    ctx: RunContext,
    plans: Sequence[FoldPlan],
    days: Any,
    scenarios: Sequence[str],
    fetch: Fetch,
    tables: dict[str, list[dict[str, Any]]],
    ref_metrics: dict[str, Any],
) -> dict[str, Any]:
    """$3,000 portfolio with the gate: simulate, fetch verdicts the path needed, repeat until no
    verdict is missing (deterministic fixed point). A is re-simulated first and must equal the
    canonical run's out-of-sample portfolio."""
    known: dict[Key, str] = {}
    out: dict[str, Any] = {}

    def simulate(sc_name: str, gate: Any) -> tuple[list[TradeRecord], list[Any], float]:
        start_eq = float(plans[0].cfg.risk.initial_capital)
        equity, trades, curve = start_eq, [], []
        for plan in plans:
            test = _sessions_between(ctx.calendar, plan.test_start, plan.test_end)
            sc = plan.cfg.scenario(sc_name)
            port = run_portfolio(days, plan.cfg, ctx.quotes, sc, test, equity, gate=gate)
            equity = port.equity[-1][1] if port.equity else equity
            trades += port.trades
            curve += port.equity
        return trades, curve, start_eq

    for sc_name in scenarios:
        a_trades, _, _ = simulate(sc_name, None)
        stored = {
            k: v
            for k, v in ref_metrics["out_of_sample"][sc_name]["portfolio"].items()
            if k != "equity"
        }
        if canonical_hash(trade_metrics(a_trades)) != canonical_hash(stored):
            raise ReferenceMismatch(f"portfolio {sc_name}: A differs from the canonical run")
        for _round in range(50):
            gate = RecordingGate(known)
            trades, curve, start_eq = simulate(sc_name, gate)
            if not gate.missing:
                break
            known.update({k: d.gate for k, d in fetch(sorted(gate.missing)).items()})
        else:
            raise RuntimeError("gated portfolio did not reach a fixed point")
        out[sc_name] = {
            "A": ref_metrics["out_of_sample"][sc_name]["portfolio"],
            "B": {**trade_metrics(trades), "equity": equity_metrics(curve, start_eq)},
            "retention": round(len(trades) / len(a_trades), 6) if a_trades else None,
        }
        tables[f"portfolio_B_{sc_name}"] = trade_rows(trades)
    out["verdicts_used"] = len(known)
    return out


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for v in values:
        out[str(v)] += 1
    return dict(sorted(out.items()))
