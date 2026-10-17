"""Walk-forward geometry and selection, architecture rules, and metrics by hand."""

import ast
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from app.analytics.metrics import equity_metrics, trade_metrics
from app.backtest.costs import Costed
from app.backtest.engine import TradeRecord
from app.backtest.run import DEFAULT_GRID, expand_grid
from app.experiments.holdout import DEV_END, DEV_START, HOLDOUT_START, HoldoutAccessError
from app.experiments.walkforward import SelectionRule, add_months, make_folds, select_config

APP = Path(__file__).resolve().parents[2] / "app"


# -- walk-forward -------------------------------------------------------------------------------


def test_folds_roll_6_2_2_and_stop_before_the_holdout() -> None:
    folds = make_folds()
    assert len(folds) == 6
    assert (folds[0].train_start, folds[0].train_end) == (date(2024, 10, 16), date(2025, 4, 15))
    assert (folds[0].test_start, folds[0].test_end) == (date(2025, 4, 16), date(2025, 6, 15))
    assert (folds[-1].test_start, folds[-1].test_end) == (date(2026, 2, 16), DEV_END)
    for a, b in pairwise(folds):
        assert b.train_start == add_months(a.train_start, 2)
        assert b.test_start == a.test_end + timedelta(days=1)  # contiguous test windows
    for f in folds:
        assert f.train_start >= DEV_START and f.train_end < f.test_start
        assert f.test_end < HOLDOUT_START
    with pytest.raises(HoldoutAccessError):
        make_folds(end=HOLDOUT_START)


def test_selection_uses_only_given_train_metrics_and_is_deterministic() -> None:
    rule = SelectionRule(min_trades=50)
    m = {
        "c": {"trades": 80, "expectancy_r": 0.10, "total_r": 8.0},
        "a": {"trades": 80, "expectancy_r": 0.10, "total_r": 8.0},  # tie -> hash order
        "b": {"trades": 49, "expectancy_r": 0.50, "total_r": 24.5},  # too few trades
        "d": {"trades": 90, "expectancy_r": 0.05, "total_r": 4.5},
    }
    assert select_config(m, rule) == "a"
    assert select_config({"b": m["b"]}, rule) is None
    assert select_config({k: m[k] for k in ("c", "d")}, rule) == "c"


def test_predeclared_grid_has_8_distinct_configs_and_one_trigger_superset() -> None:
    import json

    from app.backtest.engine import superset_config

    grid, rule = expand_grid(json.loads(DEFAULT_GRID.read_text(encoding="utf-8")))
    assert len({c.config_hash for c in grid}) == 8 and rule.min_trades == 50
    sup = superset_config([c.orb for c in grid])
    assert (sup.breakout_buffer, sup.volume_multiplier) == (0.0005, 1.5)


# -- architecture -------------------------------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def test_experiment_code_reads_bars_only_through_eligible_reader() -> None:
    """Only the CLI wiring may construct the raw store (to wrap it in EligibleBarReader)."""
    for pkg in ("backtest", "strategies", "experiments", "risk", "analytics"):
        for f in (APP / pkg).glob("*.py"):
            imports = _imports(f)
            if f.name != "run.py" or pkg != "backtest":
                assert "app.market_data.parquet_store" not in imports, f
            text = f.read_text(encoding="utf-8")
            assert "store.read(" not in text and ".coverage(" not in text, f


def test_strategy_and_risk_are_pure() -> None:
    io_modules = {
        "sqlalchemy",
        "httpx",
        "duckdb",
        "pyarrow",
        "app.db",
        "app.market_data.alpaca",
        "app.market_data.parquet_store",
        "app.backtest",
        "subprocess",
        "time",
    }
    for pkg in ("strategies", "risk"):
        for f in (APP / pkg).glob("*.py"):
            for mod in _imports(f):
                assert not any(mod == m or mod.startswith(m + ".") for m in io_modules), (f, mod)


# -- metrics by hand ----------------------------------------------------------------------------


def trade(day: int, net: float, gross: float, risk: float = 10.0) -> TradeRecord:
    t = datetime(2025, 3, day, 15, 0, tzinfo=UTC)
    c = Costed(
        "baseline",
        10,
        50.0,
        51.0,
        50.1,
        50.9,
        0.001,
        False,
        gross,
        0.5,
        gross - net - 0.5,
        0.0,
        0.0,
        net,
        risk,
        net / risk,
    )
    return TradeRecord(
        "ledger",
        "XYZ",
        1,
        t.date(),
        t,
        t,
        t + timedelta(hours=1),
        "eod",
        12,
        1.0,
        t,
        50.0,
        50.05,
        0.001,
        None,
        49.0,
        c,
    )


def test_trade_metrics_by_hand() -> None:
    m = trade_metrics(
        [trade(3, 10.0, 11.0), trade(4, -5.0, -4.0), trade(5, -10.0, -9.0), trade(6, 20.0, 21.0)]
    )
    assert m["trades"] == 4 and m["win_rate"] == 0.5
    assert m["expectancy_r"] == pytest.approx((1.0 - 0.5 - 1.0 + 2.0) / 4)
    assert m["total_r"] == pytest.approx(1.5)
    assert m["net_pnl_usd"] == pytest.approx(15.0) and m["gross_pnl_usd"] == pytest.approx(19.0)
    assert m["profit_factor"] == pytest.approx(30.0 / 15.0)
    assert m["max_drawdown_usd"] == pytest.approx(15.0)  # +10 then -5, -10
    assert m["max_drawdown_r"] == pytest.approx(1.5)
    assert m["costs_usd"]["total"] == pytest.approx(4.0)
    assert m["avg_cost_r"] == pytest.approx(0.1)
    lo, hi = m["expectancy_r_ci95"]
    assert lo <= m["expectancy_r"] <= hi
    assert trade_metrics([])["trades"] == 0


def test_equity_metrics_by_hand() -> None:
    m = equity_metrics(
        [(date(2025, 3, 3), 3100.0), (date(2025, 3, 4), 2945.0), (date(2025, 3, 5), 3010.0)], 3000.0
    )
    assert m["net_return_pct"] == pytest.approx(10 / 3000, abs=1e-6)  # stored at 6 dp
    assert m["max_drawdown_usd"] == pytest.approx(155.0)
    assert m["max_drawdown_pct"] == pytest.approx(155 / 3100, abs=1e-6)


def test_source_state_snapshot_is_deterministic_and_complete(tmp_path: Path) -> None:
    import hashlib
    import zipfile

    from app.backtest.service import CodeVersion

    v = CodeVersion(
        "a" * 40,
        True,
        "c" * 64,
        "d" * 64,
        b"diff --git a/x b/x\n",
        (("docs/new.md", b"hello"), ("backend/app/new.py", b"x = 1\n")),
    )
    first = v.write_source_state(tmp_path / "1")
    second = v.write_source_state(tmp_path / "2")
    assert first == second  # byte-identical archives: same hashes
    assert first["untracked_files"] == 2 and first["diff_sha256"] == "d" * 64
    assert (tmp_path / "1" / "source_state.patch").read_bytes() == b"diff --git a/x b/x\n"
    assert first["patch_sha256"] == hashlib.sha256(b"diff --git a/x b/x\n").hexdigest()
    with zipfile.ZipFile(tmp_path / "1" / "source_untracked.zip") as z:
        assert sorted(z.namelist()) == ["backend/app/new.py", "docs/new.md"]
        assert z.read("docs/new.md") == b"hello"


FAKE_SECRET = "FAKE-SECRET-do-not-leak-7f3a9c"


def _git(repo: Path, *args: str) -> None:
    import subprocess

    subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(__import__("shutil").which("git") is None, reason="git not installed")
def test_source_state_never_contains_ignored_or_denylisted_files(tmp_path: Path) -> None:
    import zipfile

    from app.backtest.service import SourceStateLeakError, code_version

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text(".env\n.env.*\n!.env.example\ndata/\n.venv/\n*.secret\n")
    (repo / "app.py").write_text("x = 1\n")
    (repo / ".env.example").write_text("ALPACA_API_KEY_ID=\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    def put(rel: str, text: str) -> None:
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    # Ignored by .gitignore: never even listed.
    put(".env", f"ALPACA_API_SECRET_KEY={FAKE_SECRET}\n")
    put(".env.local", FAKE_SECRET)
    put("data/bars/x.csv", FAKE_SECRET)
    put(".venv/lib/site.py", FAKE_SECRET)
    put("keys/prod.secret", FAKE_SECRET)
    # Not ignored by this repo's .gitignore, but denylisted.
    put("node_modules/pkg/index.js", FAKE_SECRET)
    put("run.log", FAKE_SECRET)
    put("weights/model.safetensors", FAKE_SECRET)
    put("aws_credentials.txt", FAKE_SECRET)
    put("backend/__pycache__/m.py", FAKE_SECRET)
    put(".env.example", f"ALPACA_API_KEY_ID={FAKE_SECRET}\n")  # tracked but denylisted
    # Genuine source changes: kept.
    put("app.py", "x = 2\n")
    put("src/new.py", "y = 1\n")

    v = code_version(repo)
    state = v.write_source_state(tmp_path / "out")
    patch = (tmp_path / "out" / "source_state.patch").read_bytes()
    with zipfile.ZipFile(tmp_path / "out" / "source_untracked.zip") as z:
        names = sorted(z.namelist())
        members = b"".join(z.read(n) for n in names)
    secret = FAKE_SECRET.encode()
    assert secret not in patch and secret not in members
    assert names == ["src/new.py"]
    assert b"app.py" in patch and b".env" not in patch
    assert state["excluded_paths"] == [
        ".env.example",
        "aws_credentials.txt",
        "backend/__pycache__/m.py",
        "node_modules/pkg/index.js",
        "run.log",
        "weights/model.safetensors",
    ]  # ignored files are not even named
    assert state["exclusion_policy"] == "gitignore+denylist-v1"

    # A configured credential that leaks into a genuine source file blocks the snapshot.
    put("src/new.py", f"KEY = '{FAKE_SECRET}'\n")
    leaky = code_version(repo)
    with pytest.raises(SourceStateLeakError):
        leaky.write_source_state(tmp_path / "leak", forbidden=[FAKE_SECRET])
    assert not (tmp_path / "leak").exists()
    put("src/new.py", "-----BEGIN " + "RSA PRIVATE KEY-----\n")
    with pytest.raises(SourceStateLeakError):
        code_version(repo).write_source_state(tmp_path / "leak2")
