"""M4 on real Postgres: point-in-time news and filings, bundles, the gate service (cache order,
fail-closed paths, budget), insert-only tables and the holdout guard in both modes."""

import json
import random
import string
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.calendar import ET
from app.db.models import ResearchCall, ResearchGate
from app.experiments.holdout import HoldoutAccessError
from app.market_data.integrity import EligibleBarReader
from app.research.anonymize import SUBJECT, build_mask
from app.research.bundle import BundleBuilder, cutoff_for
from app.research.client import Budget, BudgetExhausted, ClaudeResearchClient
from app.research.config import ResearchConfig
from app.research.context import DailyPanel, ProspectiveDataAccess
from app.research.filings import FilingStore, parse_acceptance
from app.research.news import NewsCacheMiss, NewsStore
from app.research.service import GateCacheMiss, GateService
from app.strategies.research_gate import INSUFFICIENT, PASS
from tests.m3_fixtures import CAL, access_for, sessions, synth_market, write_store
from tests.research_fixtures import FakeAnthropic, answer, message, replying

pytestmark = pytest.mark.integration
CFG = ResearchConfig()


def sym() -> str:
    return "Z" + "".join(random.choices(string.ascii_uppercase, k=4))  # noqa: S311


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


class FakeNews:
    """Serves raw items per symbol, honouring the requested window like the real API."""

    def __init__(self, items: dict[str, list[dict[str, Any]]]) -> None:
        self.items, self.calls = items, 0

    def fetch(self, symbol: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        self.calls += 1
        out = []
        for r in self.items.get(symbol, []):
            created = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            if start <= created < end:
                out.append(r)
        return out


def news(
    i: int,
    symbol: str,
    created: datetime,
    updated: datetime | None = None,
    headline: str = "",
    symbols: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": i,
        "created_at": iso(created),
        "updated_at": iso(updated or created + timedelta(seconds=1)),
        "headline": headline or f"{symbol} Corp &amp; partners sign contract",
        "summary": f"Shares of {symbol} Corp. rose on October 3, 2025.",
        "author": "a",
        "source": "benzinga",
        "symbols": symbols or [symbol],
        "url": f"https://www.benzinga.com/{i}",
    }


class FakeSec:
    def __init__(self, ticker: str, cik: int, filings: list[tuple[str, str, datetime]]) -> None:
        self.ticker, self.cik, self.filings, self.calls = ticker, cik, filings, 0

    def get_json(self, url: str) -> Any:
        self.calls += 1
        if url.endswith("company_tickers.json"):
            return {"0": {"cik_str": self.cik, "ticker": self.ticker, "title": "x"}}
        rows = self.filings
        return {
            "filings": {
                "recent": {
                    "accessionNumber": [f"0000-{i}" for i in range(len(rows))],
                    "form": [f for f, _, _ in rows],
                    "items": [it for _, it, _ in rows],
                    "filingDate": [t.astimezone(ET).date().isoformat() for _, _, t in rows],
                    # EDGAR's JSON shifts the true UTC instant once more by the Eastern offset.
                    "acceptanceDateTime": [
                        (t.astimezone(UTC) - t.astimezone(ET).utcoffset()).strftime(  # type: ignore[operator]
                            "%Y-%m-%dT%H:%M:%S.000Z"
                        )
                        for _, _, t in rows
                    ],
                },
                "files": [],
            }
        }


def builder(
    sf: sessionmaker[Session],
    tmp: Path,
    symbols: list[str],
    news_items: dict,
    sec: FakeSec | None,
    mode: str = "historical",
    days: list[date] | None = None,
    offline: bool = False,
) -> BundleBuilder:
    days = days or sessions(date(2025, 1, 2), date(2025, 3, 31))
    market = synth_market([*symbols, "SPY", "QQQ"], days)
    store = write_store(tmp / "bars", market)
    panel = DailyPanel(CAL)
    access = (
        access_for(store)
        if mode == "historical"
        else ProspectiveDataAccess(EligibleBarReader(store), CAL)
    )
    panel.load(access, [*symbols, "SPY", "QQQ"], days[0], days[-1])
    return BundleBuilder(
        calendar=CAL,
        cfg=CFG,
        panel=panel,
        news=NewsStore(sf, None if offline else FakeNews(news_items)),
        filings=FilingStore(sf, sec),
        members=symbols,
        exchanges={s: "NASDAQ" for s in symbols},
        masks={s: build_mask(s, f"{s} Corp. Common Stock") for s in symbols},
        mode=mode,  # type: ignore[arg-type]
    )


SESSION = date(2025, 3, 3)
CUT = cutoff_for(SESSION, CFG)


def scenario(sf: sessionmaker[Session], tmp: Path) -> tuple[BundleBuilder, str, str, FakeSec]:
    s1, s2 = sym(), sym()  # s1 has news and filings, s2 has none
    n0 = random.randint(10**9, 10**12)  # noqa: S311 - provider ids are unique per item
    items = {
        s1: [
            news(n0 + 1, s1, CUT - timedelta(hours=3)),
            news(n0 + 2, s1, CUT - timedelta(minutes=1)),  # inside the availability buffer
            news(n0 + 3, s1, CUT - timedelta(hours=5), CUT + timedelta(hours=1)),  # edited later
            news(n0 + 4, s1, CUT - timedelta(hours=6), symbols=[s1, "A", "B", "C", "D"]),
            news(n0 + 5, s1, CUT + timedelta(hours=2)),  # after the cutoff
        ]
    }
    sec = FakeSec(
        s1,
        99,
        [
            ("8-K", "2.02,9.01", CUT - timedelta(days=2)),
            ("10-Q", "", CUT - timedelta(days=40)),
            ("8-K", "8.01", CUT - timedelta(minutes=1)),  # inside the buffer
            ("S-3", "", CUT + timedelta(hours=1)),  # after the cutoff
            ("4", "", CUT - timedelta(days=1)),  # routine insider filing: not material
        ],
    )
    return builder(sf, tmp, [s1, s2], items, sec), s1, s2, sec


def test_bundle_is_point_in_time_masked_and_deterministic(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, s2, _ = scenario(session_factory, tmp_path)
    one = b.build(s1, SESSION)
    again = b.build(s1, SESSION)
    assert one.bundle_hash == again.bundle_hash and one.payload == again.payload
    ids = [it["id"] for it in one.payload["items"]]
    assert ids == ["P1", "D1", "X1", "E1", "N1", "N2", "F1"]
    n1, n2 = one.payload["items"][4]["fields"], one.payload["items"][5]["fields"]
    n0 = one.sources["news_ids"][0] - 1
    assert one.sources["news_ids"] == [n0 + 1, n0 + 4]
    assert one.sources["news_edited_after_cutoff"] == 1
    assert n1["hours_before_cutoff"] == 3.0 and n2["roundup"] is True
    blob = json.dumps(one.payload)
    assert s1 not in blob and SUBJECT in blob and "http" not in blob
    assert "2025" not in blob and "October 3" not in blob and "&amp;" not in blob
    e1 = one.payload["items"][3]["fields"]
    assert e1["days_since_results_8k"] == 2.0 and e1["days_since_periodic_report"] == 40.0
    f1 = one.payload["items"][6]["fields"]
    assert f1 == {"form": "8-K", "items_8k": "2.02,9.01", "hours_before_cutoff": 48.0}
    assert one.research_items == 2  # N1 and F1; the roundup (N2) and Form 4 do not qualify
    d1 = one.payload["items"][1]["fields"]
    assert d1["sessions_available"] == 21 and d1["ret_d1_pct"] is not None
    x1 = one.payload["items"][2]["fields"]
    assert x1["universe_members_with_d1"] == 2 and x1["spy_ret_d1_pct"] is not None
    none = b.build(s2, SESSION)
    assert none.research_items == 0 and none.sources["cik"] is None


def test_news_and_filing_caches_are_insert_only_and_offline_safe(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, _, sec = scenario(session_factory, tmp_path)
    b.build(s1, SESSION)
    fetches, sec_calls = b.news.fetcher.calls, sec.calls  # type: ignore[union-attr]
    b.build(s1, SESSION)
    assert b.news.fetcher.calls == fetches and sec.calls == sec_calls  # type: ignore[union-attr]
    offline = NewsStore(session_factory, None)
    start = CUT - timedelta(hours=72)
    assert offline.visible(s1, start, CUT, CUT, 120)[0]  # served from the cache
    with pytest.raises(NewsCacheMiss):
        offline.visible(s1, start - timedelta(days=1), CUT, CUT, 120)
    with session_factory() as s, pytest.raises(DBAPIError, match="insert-only"):
        s.execute(text("UPDATE news_items SET headline = 'x'"))
        s.commit()
    with session_factory() as s, pytest.raises(DBAPIError, match="insert-only"):
        s.execute(text("DELETE FROM sec_filings"))
        s.commit()


def test_edgar_acceptance_matches_the_filing_index_header() -> None:
    # Real pairs (2026-10-18): submissions JSON value -> index header ACCEPTANCE-DATETIME (ET).
    pairs = [
        ("2026-07-31T00:30:28.000Z", datetime(2026, 7, 30, 16, 30, 28, tzinfo=ET)),  # AAPL 8-K
        ("2026-01-30T02:30:33.000Z", datetime(2026, 1, 29, 16, 30, 33, tzinfo=ET)),  # AAPL 8-K
        ("2026-07-30T00:04:53.000Z", datetime(2026, 7, 29, 16, 4, 53, tzinfo=ET)),  # MSFT 8-K
        ("2026-10-16T02:30:17.000Z", datetime(2026, 10, 15, 18, 30, 17, tzinfo=ET)),  # Form 4
        ("2026-01-29T02:04:38.000Z", datetime(2026, 1, 28, 16, 4, 38, tzinfo=ET)),  # MSFT 8-K
    ]
    for raw, header in pairs:
        assert parse_acceptance(raw) == header, raw


def test_holdout_is_refused_in_both_modes(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, _, _ = scenario(session_factory, tmp_path)
    with pytest.raises(HoldoutAccessError):
        b.build(s1, date(2026, 4, 16))
    days = sessions(date(2026, 10, 16), date(2026, 11, 20))
    p = builder(session_factory, tmp_path / "p", [s1], {}, None, "prospective", days)
    with pytest.raises(HoldoutAccessError):
        p.build(s1, date(2026, 10, 15))
    with pytest.raises(HoldoutAccessError):
        ProspectiveDataAccess(
            EligibleBarReader(write_store(tmp_path / "x", {})), CAL
        ).read_segments(s1, date(2026, 9, 1), date(2026, 10, 20))
    bundle = p.build(s1, date(2026, 10, 20))  # only post-holdout sessions are read
    d1 = bundle.payload["items"][1]["fields"]
    assert d1["sessions_available"] == 2 and d1["ret_20d_pct"] is None


# -- gate service ---------------------------------------------------------------------------------


def svc(sf: sessionmaker[Session], b: BundleBuilder, fake: FakeAnthropic | None) -> GateService:
    client = ClaudeResearchClient("k", client=fake) if fake else None
    return GateService(sf, b, CFG, client)


def test_gate_service_caches_short_circuits_and_replays_offline(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, s2, _ = scenario(session_factory, tmp_path)
    fake = replying(answer(catalyst={"type": "product_or_contract", "evidence_ids": ["N1"]}))
    service = svc(session_factory, b, fake)
    budget = Budget(f"test-{s1}", Decimal("2"), Decimal(0))
    got = service.gates([(s1, SESSION), (s2, SESSION)], budget, concurrency=2)
    assert got[(s1, SESSION)].gate == PASS
    assert (
        got[(s2, SESSION)].gate == INSUFFICIENT and got[(s2, SESSION)].reason == "no_research_items"
    )
    assert len(fake.requests) == 1  # no call without research items
    sent = fake.requests[0]
    assert "tools" not in sent and s1 not in json.dumps(sent["messages"])

    again = svc(session_factory, b, None).gates([(s1, SESSION), (s2, SESSION)], None)
    assert {k: d.gate for k, d in again.items()} == {k: d.gate for k, d in got.items()}
    with session_factory() as s:
        rows = s.scalars(select(ResearchGate).where(ResearchGate.symbol.in_([s1, s2]))).all()
        assert {r.contaminated for r in rows} == {True} and {r.mode for r in rows} == {"historical"}
        call = s.scalars(
            select(ResearchCall).where(ResearchCall.budget_scope == budget.scope)
        ).one()
        assert call.model_served == "claude-opus-5-5" and call.cost_usd > 0
        assert call.request["no_tools"] is True and call.latency_ms is not None
        with pytest.raises(DBAPIError, match="insert-only"):
            s.execute(text("UPDATE research_gates SET gate = 'pass'"))
            s.commit()
    with pytest.raises(GateCacheMiss):
        svc(session_factory, b, None).gates([(s1, date(2025, 3, 4))], None)


def test_failures_fail_closed_and_errors_abort(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, _, _ = scenario(session_factory, tmp_path)
    bad = svc(session_factory, b, replying(answer(summary="Up 12% (see example.com)")))
    d = bad.gates([(s1, SESSION)], Budget(f"bad-{s1}", Decimal(2), Decimal(0)))[(s1, SESSION)]
    assert d.gate == INSUFFICIENT and d.reason == "validation:unsupported_number"

    b2, t1, _, _ = scenario(session_factory, tmp_path / "2")
    poor = Budget(f"poor-{t1}", Decimal("0.05"), Decimal(0))
    fake = replying(answer())
    with pytest.raises(BudgetExhausted):
        svc(session_factory, b2, fake).gates([(t1, SESSION)], poor)
    assert fake.requests == []

    import anthropic
    import httpx

    err = FakeAnthropic(
        lambda _p: anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    )
    with pytest.raises(RuntimeError, match="research call failed"):
        svc(session_factory, b2, err).gates(
            [(t1, SESSION)], Budget(f"err-{t1}", Decimal(2), Decimal(0))
        )
    with session_factory() as s:
        row = s.scalars(select(ResearchCall).where(ResearchCall.budget_scope == f"err-{t1}")).one()
        assert row.status == "error" and row.cost_usd == 0
        assert s.get(ResearchGate, (t1, SESSION, CFG.config_hash)) is None  # no verdict invented


def test_prospective_gates_are_never_labelled_contaminated(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as s, pytest.raises(IntegrityError):
        s.add(
            ResearchGate(
                symbol=sym(),
                session=date(2026, 10, 20),
                config_hash="c" * 64,
                mode="prospective",
                contaminated=True,
                gate="pass",
                reason="x",
                bundle_hash="b" * 64,
                call_id=None,
                metadata_={},
            )
        )
        s.commit()


def test_truncated_answer_is_recorded_and_fails_closed(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    b, s1, _, _ = scenario(session_factory, tmp_path)
    fake = FakeAnthropic(lambda _p: message(json.dumps(answer()), stop="max_tokens"))
    d = svc(session_factory, b, fake).gates(
        [(s1, SESSION)], Budget(f"tr-{s1}", Decimal(2), Decimal(0))
    )
    assert d[(s1, SESSION)].reason == "validation:refused_or_truncated"


def test_research_api_shows_bundle_answer_and_call(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    from fastapi.testclient import TestClient

    from app.api.main import create_app
    from app.config.settings import Settings
    from app.core.clock import FixedClock
    from app.market_data.parquet_store import ParquetBarStore

    b, s1, _, _ = scenario(session_factory, tmp_path)
    budget = Budget(f"api-{s1}", Decimal(2), Decimal(0))
    svc(session_factory, b, replying(answer())).gates([(s1, SESSION)], budget)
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
    st = c.get("/api/research/status").json()
    assert st["model"] == "claude-opus-5-5" and st["effort"] == "medium"
    assert st["config_hash"] == CFG.config_hash and st["prices"][0]["output"] == "20"
    assert st["spend_by_scope"][budget.scope] != "0"
    rows = c.get(f"/api/research/gates?mode=historical&session={SESSION}").json()
    mine = [r for r in rows if r["symbol"] == s1]
    assert mine and mine[0]["contaminated"] is True and mine[0]["gate"] == "pass"
    d = c.get(f"/api/research/gates/{s1}/{SESSION}").json()
    assert d["bundle"]["items"][0]["id"] == "P1" and d["answer"]["verdict"] == "pass"
    assert d["call"]["model_served"] == "claude-opus-5-5" and d["call"]["output_tokens"] == 900
    assert c.get(f"/api/research/gates/{s1}/2025-01-01").status_code == 404
    assert c.get("/api/research/gates?mode=live").status_code == 422
