"""Quote cache, persisted backtest runs and walk-forward selection on real Postgres."""

import hashlib
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.backtest.config import BacktestConfig
from app.backtest.quotes import QuoteCache, QuoteCacheMiss
from app.backtest.service import CodeVersion, DirtyTreeError, RunContext, run_dev, run_walkforward
from app.db.models import BacktestRun, ConfigSnapshot
from app.domain.market import Bar
from app.experiments.holdout import HOLDOUT_START, HoldoutAccessError
from app.experiments.walkforward import SelectionRule, make_folds
from app.market_data.integrity import registry_hash
from app.strategies.config import OrbConfig
from app.universe.store import persist
from tests.integration.test_universe_freshness import make_build
from tests.m3_fixtures import (
    CAL,
    FakeQuoteProvider,
    MarketQuoteProvider,
    access_for,
    sessions,
    synth_market,
    write_store,
)

pytestmark = pytest.mark.integration
CLEAN = CodeVersion("a" * 40, False, "c" * 64)


# -- quote cache --------------------------------------------------------------------------------


def test_quote_cache_batches_widens_caches_and_never_looks_ahead(
    session_factory: sessionmaker[Session],
) -> None:
    t = datetime(2025, 2, 3, 15, 0, tzinfo=UTC)
    prov = FakeQuoteProvider(silent_last_s={"WIDE": 3.0, "NONE": 20.0})
    cache = QuoteCache(session_factory, prov)  # type: ignore[arg-type]
    keys = [("AAA", t, 15), ("BBB", t, 15), ("WIDE", t, 15), ("NONE", t, 15)]
    got = cache.get_many(keys)
    # One batched request over [T-1s, T], one widened request for the two unresolved symbols.
    assert len(prov.requests) == 2
    assert prov.requests[0][0] == ("AAA", "BBB", "NONE", "WIDE")
    assert prov.requests[1][0] == ("NONE", "WIDE")
    assert prov.requests[1][1] == t - timedelta(seconds=15)
    for s in ("AAA", "BBB"):
        q = got[(s, t, 15)]
        assert q is not None and t - timedelta(seconds=1) <= q.ts <= t and q.ask - q.bid < 0.05
    wide = got[("WIDE", t, 15)]
    assert wide is not None and wide.ts <= t - timedelta(seconds=3)
    assert got[("NONE", t, 15)] is None  # nothing within 15 s: an explicit negative
    assert (cache.requests, cache.fetched, cache.fetched_none, cache.hits) == (2, 4, 1, 0)
    assert cache.fetch_seconds >= 0

    rerun = FakeQuoteProvider()
    again = QuoteCache(session_factory, rerun).get_many(keys)  # type: ignore[arg-type]
    assert again == got and rerun.requests == []  # served from the snapshot cache
    assert QuoteCache(session_factory, None).get_many(keys) == got  # offline works
    # Equal instants are not enough: artifacts must not depend on fetched vs cached.
    assert {q.ts.tzinfo for q in [*got.values(), *again.values()] if q} == {UTC}
    with pytest.raises(QuoteCacheMiss):
        QuoteCache(session_factory, None).get_many([("AAA", t + timedelta(minutes=5), 15)])

    with session_factory() as s, pytest.raises(DBAPIError, match="insert-only"):
        s.execute(text("UPDATE quote_snapshots SET bid = 0"))
        s.commit()


def test_quote_cache_refuses_the_holdout(session_factory: sessionmaker[Session]) -> None:
    prov = FakeQuoteProvider()
    at = datetime.combine(HOLDOUT_START, datetime.min.time(), tzinfo=UTC) + timedelta(hours=15)
    with pytest.raises(HoldoutAccessError):
        QuoteCache(session_factory, prov).get_many([("AAA", at, 15)])  # type: ignore[arg-type]
    assert prov.requests == []


# -- persisted runs -----------------------------------------------------------------------------


def ctx_for(
    sf: sessionmaker[Session],
    tmp: Path,
    market: dict[str, list[Bar]],
    universe: str,
    version: CodeVersion = CLEAN,
    allow_dirty: bool = False,
) -> RunContext:
    return RunContext(
        sessions=sf,
        access=access_for(write_store(tmp / "bars", market)),
        quotes=QuoteCache(sf, MarketQuoteProvider(market)),  # type: ignore[arg-type]
        calendar=CAL,
        artifacts_root=tmp / "backtests",
        universe_name=universe,
        allow_dirty=allow_dirty,
        version=version,
    )


def universe(sf: sessionmaker[Session], symbols: list[str]) -> str:
    name = f"bt-{uuid.uuid4().hex[:8]}"
    with sf() as s:
        persist(s, make_build(name, symbols))
        s.commit()
    return name


def test_dev_run_is_persisted_with_provenance_and_is_reproducible(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    days = sessions(date(2025, 1, 2), date(2025, 3, 31))
    market = synth_market(["AAA", "BBB"], days)
    name = universe(session_factory, ["AAA", "BBB"])
    first, last = days[0], days[-1]

    r1 = run_dev(
        ctx_for(session_factory, tmp_path / "1", market, name),
        BacktestConfig(),
        first=first,
        last=last,
    )
    r2 = run_dev(
        ctx_for(session_factory, tmp_path / "2", market, name),
        BacktestConfig(),
        first=first,
        last=last,
    )
    assert r1.results_hash == r2.results_hash  # same inputs, same results

    with session_factory() as s:
        row = s.get(BacktestRun, r1.run_id)
        assert row is not None and row.status == "succeeded" and row.kind == "dev"
        assert row.universe_name == name and len(row.universe_hash) == 64
        assert row.registry_hash == registry_hash()
        assert (row.git_sha, row.git_dirty, row.code_hash) == (
            CLEAN.git_sha,
            False,
            CLEAN.code_hash,
        )
        assert s.get(ConfigSnapshot, row.config_hash) is not None
        src = row.data_provenance["source_state"]
        assert (src["git_sha"], src["git_dirty"]) == (CLEAN.git_sha, False)
        assert (tmp_path / "1" / "backtests" / f"run_{row.id}" / "source_state.patch").exists()
        assert "development evidence only" in row.warning and "locked for M8" in row.warning
        assert row.data_provenance["last_session_read"] <= last.isoformat()
        assert set(row.metrics["scenarios"]) == {"optimistic", "baseline", "conservative"}
        base = row.metrics["scenarios"]["baseline"]
        assert base["ledger"]["trades"] > 0 and "net_pnl_usd" in base["portfolio"]
        assert "expectancy_r" in base["ledger"] and "max_drawdown_usd" in base["ledger"]
        stages = row.metrics["funnel"]["ledger"]["stages"]
        assert stages[0]["stage"] == "orb_triggers"
        assert stages[-1]["count"] == base["ledger"]["trades"]
        q = row.metrics["quotes"]
        assert row.data_provenance["quote_requests"] > 0
        assert "quote_fetch_seconds" in row.data_provenance
        assert set(q["exits_using_fallback_spread"]) == {"optimistic", "baseline", "conservative"}
        for meta in row.artifacts.values():
            p = tmp_path / "1" / meta["path"]
            assert hashlib.sha256(p.read_bytes()).hexdigest() == meta["sha256"]

    with session_factory() as s, pytest.raises(DBAPIError, match="immutable"):
        s.execute(text("UPDATE backtest_runs SET name = 'x' WHERE id = :i"), {"i": r1.run_id})
        s.commit()
    with session_factory() as s, pytest.raises(DBAPIError, match="cannot be deleted"):
        s.execute(text("DELETE FROM backtest_runs WHERE id = :i"), {"i": r1.run_id})
        s.commit()


def test_dirty_tree_is_refused_unless_explicitly_allowed(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    days = sessions(date(2025, 1, 2), date(2025, 2, 28))
    market = synth_market(["AAA"], days)
    name = universe(session_factory, ["AAA"])
    dirty = CodeVersion("b" * 40, True, "d" * 64)
    with pytest.raises(DirtyTreeError):
        run_dev(
            ctx_for(session_factory, tmp_path, market, name, dirty),
            BacktestConfig(),
            first=days[0],
            last=days[-1],
        )
    res = run_dev(
        ctx_for(session_factory, tmp_path, market, name, dirty, allow_dirty=True),
        BacktestConfig(),
        first=days[0],
        last=days[-1],
    )
    with session_factory() as s:
        row = s.get(BacktestRun, res.run_id)
        assert row is not None and row.git_dirty is True
        n = s.scalar(select(BacktestRun.id).where(BacktestRun.git_sha == "b" * 40).limit(5))
        assert n == res.run_id  # the refused attempt left no row


def test_test_window_data_cannot_change_the_selected_config(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    fold = make_folds()[0]  # train 2024-10-16..2025-04-15, test 2025-04-16..2025-06-15
    days = sessions(fold.train_start, fold.test_end)
    market = synth_market(["AAA", "BBB"], days)
    test_open = datetime.combine(fold.test_start, datetime.min.time(), tzinfo=UTC)
    # Remove every test-window bar of AAA: test results must change, selection must not.
    poisoned = {
        s: [b for b in bars if s != "AAA" or b.start < test_open] for s, bars in market.items()
    }
    name = universe(session_factory, ["AAA", "BBB"])
    grid = [BacktestConfig(orb=OrbConfig(volume_multiplier=m)) for m in (1.5, 3.0)]
    rule = SelectionRule(min_trades=1)
    a = run_walkforward(ctx_for(session_factory, tmp_path / "a", market, name), grid, rule, [fold])
    b = run_walkforward(
        ctx_for(session_factory, tmp_path / "b", poisoned, name), grid, rule, [fold]
    )
    fa, fb = a.metrics["folds"][0], b.metrics["folds"][0]
    assert fa["selected_config"] is not None
    assert fa["test"] == [fold.test_start.isoformat(), fold.test_end.isoformat()]
    assert fa["selected_config"] == fb["selected_config"]
    assert fa["train_selected"] == fb["train_selected"]
    assert (
        fa["test_results"] != fb["test_results"]
    )  # the poisoned test window did change test results


def test_backtest_api(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    from app.config.settings import Settings
    from app.core.clock import FixedClock
    from app.market_data.parquet_store import ParquetBarStore

    days = sessions(date(2025, 1, 2), date(2025, 2, 28))
    market = synth_market(["AAA"], days)
    name = universe(session_factory, ["AAA"])
    res = run_dev(
        ctx_for(session_factory, tmp_path, market, name),
        BacktestConfig(),
        first=days[0],
        last=days[-1],
    )
    settings = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]
    c = TestClient(
        create_app(
            settings,
            session_factory,
            FixedClock(datetime.now(UTC)),
            CAL,
            ParquetBarStore(tmp_path / "bars"),
        )
    )
    listed = {r["id"]: r for r in c.get("/api/backtests").json()}
    row = listed[res.run_id]
    assert row["headline"]["scenario"] == "baseline" and not row["headline"]["out_of_sample"]
    assert row["registry_hash"] == registry_hash() and len(row["config_hash"]) == 64
    detail = c.get(f"/api/backtests/{res.run_id}").json()
    assert detail["results_hash"] == res.results_hash
    assert set(detail["metrics"]["scenarios"]) == {"optimistic", "baseline", "conservative"}
    stages = detail["portfolio_funnel"]["baseline"]  # derived for display, never stored
    assert stages[0]["stage"] == "orb_triggers" and stages[-1]["stage"] == "executed"
    assert stages[-1]["count"] == detail["metrics"]["funnel"]["portfolio"]["baseline"]["executed"]
    eq = c.get(f"/api/backtests/{res.run_id}/equity?scenario=conservative").json()
    assert len(eq) == len(days) and eq[0]["session"] == days[0].isoformat()
    assert c.get("/api/backtests/999999").status_code == 404
    hold = c.get("/api/backtests/holdout").json()
    assert hold["start"] == "2026-04-16" and "not evaluated" in hold["status"]
