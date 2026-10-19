"""Wiring for research runs: universe masks, the daily panel, news and filings stores, client."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session, sessionmaker

from app.backtest.data_access import ResearchDataAccess
from app.config.settings import Settings
from app.core.calendar import MarketCalendar
from app.experiments.holdout import HOLDOUT_END
from app.market_data.integrity import EligibleBarReader
from app.market_data.parquet_store import ParquetBarStore
from app.research.anonymize import build_mask
from app.research.bundle import BundleBuilder, Mode
from app.research.client import ClaudeResearchClient
from app.research.config import ResearchConfig
from app.research.context import BarAccess, DailyPanel, ProspectiveDataAccess
from app.research.filings import FilingStore, FilingsUnavailable, SecClient
from app.research.news import AlpacaNews, NewsStore
from app.research.service import GateService
from app.universe.store import load as load_universe

UNIVERSE = "m2-dev"


@dataclass(frozen=True)
class UniverseInfo:
    symbols: tuple[str, ...]
    names: dict[str, str]
    exchanges: dict[str, str]
    content_hash: str


def universe_info(sessions: sessionmaker[Session], name: str = UNIVERSE) -> UniverseInfo:
    with sessions() as s:
        u = load_universe(s, name)
        members = u.members["members"]
        return UniverseInfo(
            tuple(str(m["symbol"]) for m in members),
            {str(m["symbol"]): str(m.get("name") or "") for m in members},
            {str(m["symbol"]): str(m.get("exchange") or "unknown") for m in members},
            u.content_hash,
        )


def bar_access(settings: Settings, calendar: MarketCalendar, mode: Mode) -> BarAccess:
    reader = EligibleBarReader(ParquetBarStore(settings.data_dir))
    if mode == "historical":
        return ResearchDataAccess(reader, calendar)
    return ProspectiveDataAccess(reader, calendar)


def make_service(
    settings: Settings,
    sessions: sessionmaker[Session],
    cfg: ResearchConfig,
    mode: Mode,
    bundle_sessions: Sequence[date],
    *,
    offline: bool,
    require_filings: bool = True,
) -> GateService:
    cal = MarketCalendar()
    uni = universe_info(sessions)
    # Daily panel: enough history before the earliest bundle session, never into the holdout
    # for prospective runs.
    first = cal.sessions_ending(
        cal.previous_session(min(bundle_sessions)), cfg.context_sessions + 2
    )[0]
    last = cal.previous_session(max(bundle_sessions))
    if mode == "prospective":
        first = max(first, cal.next_session(HOLDOUT_END))
    panel = DailyPanel(cal)
    if first <= last:
        panel.load(
            bar_access(settings, cal, mode), [*uni.symbols, *cfg.context_symbols], first, last
        )

    news_fetcher = None
    if not offline:
        assert settings.alpaca_api_key_id and settings.alpaca_api_secret_key
        news_fetcher = AlpacaNews(
            settings.alpaca_api_key_id.get_secret_value(),
            settings.alpaca_api_secret_key.get_secret_value(),
        )
    news = NewsStore(sessions, news_fetcher)

    filings: FilingStore | None = None
    if settings.filings_configured and not offline:
        assert settings.sec_user_agent
        filings = FilingStore(sessions, SecClient(settings.sec_user_agent.get_secret_value()))
    elif offline:
        filings = FilingStore(sessions, None)
    if filings is None and require_filings:
        raise FilingsUnavailable(
            "SEC_USER_AGENT is not set in the root .env; bundles need EDGAR filing metadata"
        )

    builder = BundleBuilder(
        calendar=cal,
        cfg=cfg,
        panel=panel,
        news=news,
        filings=filings,
        members=uni.symbols,
        exchanges=uni.exchanges,
        masks={s: build_mask(s, uni.names.get(s, "")) for s in uni.symbols},
        mode=mode,
    )
    client = None
    if not offline and settings.research_configured:
        assert settings.anthropic_api_key
        client = ClaudeResearchClient(settings.anthropic_api_key.get_secret_value())
    return GateService(sessions, builder, cfg, client)
