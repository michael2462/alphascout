"""Point-in-time research bundles (spec `orb-gate-bundle-v1`).

For symbol S and session D the cutoff is D 08:00 ET. Items, in this order:
  P1 subject profile (buckets), D1 prior-session metrics, X1 market context, E1 filing calendar,
  N1..Nk news (newest first), F1..Fk filings (newest first).
Every value is computed by code from data available before the cutoff; Claude only cites ids.
`research_items` counts symbol-specific news and filings: with none, the gate is
insufficient_data without calling Claude.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from app.core.calendar import ET, MarketCalendar
from app.db.repositories import canonical_hash
from app.experiments.holdout import HOLDOUT_END, assert_after_holdout, assert_development
from app.research.anonymize import SUBJECT, Mask
from app.research.config import BUNDLE_SPEC, ResearchConfig
from app.research.context import DailyPanel, market_context, profile, symbol_metrics
from app.research.filings import Filing, FilingStore
from app.research.news import News, NewsStore

Mode = Literal["historical", "prospective"]
RESULTS_ITEM = "2.02"  # 8-K item: results of operations and financial condition
PERIODIC = ("10-Q", "10-K", "10-Q/A", "10-K/A", "20-F", "40-F", "6-K")
# Material filings shown as F items and counted as qualifying evidence. Routine ownership
# filings (Forms 3/4/5, 144, 13F) would make almost every bundle look "researched".
MATERIAL_FORMS = (
    "8-K",
    "8-K/A",
    *PERIODIC,
    "S-1",
    "S-1/A",
    "S-3",
    "S-3/A",
    "F-1",
    "F-3",
    "424B1",
    "424B2",
    "424B3",
    "424B4",
    "424B5",
    "SC 13D",
    "SC 13D/A",
    "SC TO-T",
    "SC TO-I",
    "SC 14D9",
    "DEFM14A",
    "PREM14A",
    "425",
)


@dataclass
class Bundle:
    symbol: str
    session: date
    mode: Mode
    cutoff_at: datetime
    payload: dict[str, Any]
    sources: dict[str, Any]
    mask_hash: str
    research_items: int

    @property
    def bundle_hash(self) -> str:
        return canonical_hash(self.payload)


def cutoff_for(session: date, cfg: ResearchConfig) -> datetime:
    return datetime.combine(session, cfg.cutoff_et, tzinfo=ET)


def assert_mode(mode: Mode, session: date) -> None:
    if mode == "historical":
        assert_development(session, "research bundle")
    else:
        assert_after_holdout(session, "research bundle")


def _hours(cutoff: datetime, at: datetime) -> float:
    return round((cutoff - at).total_seconds() / 3600.0, 1)


@dataclass
class BundleBuilder:
    calendar: MarketCalendar
    cfg: ResearchConfig
    panel: DailyPanel
    news: NewsStore
    filings: FilingStore | None
    members: Sequence[str]
    exchanges: dict[str, str]
    masks: dict[str, Mask]
    mode: Mode
    _ctx: dict[date, dict[str, Any]] = field(default_factory=dict)

    def earliest(self, cutoff: datetime, lookback: timedelta) -> datetime:
        start = cutoff - lookback
        if self.mode == "prospective":  # never reach back into the holdout window
            floor = datetime.combine(HOLDOUT_END + timedelta(days=1), datetime.min.time(), ET)
            start = max(start, floor)
        return start

    def build(self, symbol: str, session: date) -> Bundle:
        assert_mode(self.mode, session)
        cfg = self.cfg
        cutoff = cutoff_for(session, cfg)
        mask = self.masks[symbol]
        latest = cutoff - timedelta(seconds=cfg.availability_buffer_s)
        w = self.panel.window(symbol, session, cfg.context_sessions + 1)

        items: list[dict[str, Any]] = [
            {
                "id": "P1",
                "kind": "subject_profile",
                "fields": profile(self.exchanges.get(symbol, "unknown"), w),
            },
            {"id": "D1", "kind": "prior_sessions", "fields": symbol_metrics(w)},
            {"id": "X1", "kind": "market_context", "fields": self._context(session)},
        ]

        news_start = self.earliest(cutoff, timedelta(hours=cfg.news_lookback_h))
        news, edited_after = self.news.visible(
            symbol, news_start, cutoff, cutoff, cfg.availability_buffer_s
        )
        news = news[: cfg.news_max_items]

        filings: list[Filing] = []
        calendar_fields: dict[str, Any] = {
            "filings_source": "unavailable" if self.filings is None else "sec_edgar",
            "days_since_results_8k": None,
            "days_since_periodic_report": None,
        }
        cik = None
        if self.filings is not None:
            cik = self.filings.cik(symbol)
            if cik is not None:
                cal_start = self.earliest(cutoff, timedelta(days=120))
                self.filings.ensure(
                    cik,
                    cal_start.astimezone(ET).date(),
                    fresh_after=cutoff if self.mode == "prospective" else None,
                )
                visible = self.filings.visible(cik, cal_start, latest)
                res = [f for f in visible if f.form.startswith("8-K") and RESULTS_ITEM in f.items]
                per = [f for f in visible if f.form in PERIODIC]
                if res:
                    calendar_fields["days_since_results_8k"] = round(
                        _hours(cutoff, res[0].acceptance_at) / 24.0, 1
                    )
                if per:
                    calendar_fields["days_since_periodic_report"] = round(
                        _hours(cutoff, per[0].acceptance_at) / 24.0, 1
                    )
                recent_start = self.earliest(cutoff, timedelta(days=cfg.filings_lookback_days))
                filings = [
                    f
                    for f in visible
                    if f.acceptance_at >= recent_start and f.form in MATERIAL_FORMS
                ]
                filings = filings[: cfg.filings_max_items]
        items.append({"id": "E1", "kind": "filing_calendar", "fields": calendar_fields})

        for i, n in enumerate(news, start=1):
            items.append(
                {"id": f"N{i}", "kind": "news", "fields": self._news_fields(n, mask, cutoff)}
            )
        for i, f in enumerate(filings, start=1):
            items.append(
                {
                    "id": f"F{i}",
                    "kind": "filing",
                    "fields": {
                        "form": f.form,
                        "items_8k": f.items or None,
                        "hours_before_cutoff": _hours(cutoff, f.acceptance_at),
                    },
                }
            )

        payload = {
            "spec": BUNDLE_SPEC,
            "subject": SUBJECT,
            "cutoff": "D0 08:00 ET",
            "notes": [
                "Only information available before the cutoff is included.",
                "null means missing, never zero.",
            ],
            "items": items,
        }
        sources = {
            "news_ids": [n.id for n in news],
            "news_edited_after_cutoff": edited_after,
            "cik": cik,
            "filing_accessions": [f.accession for f in filings],
            "ticker_map_sha256": self.filings.map_sha256 if self.filings else None,
        }
        return Bundle(
            symbol,
            session,
            self.mode,
            cutoff,
            payload,
            sources,
            mask.mask_hash,
            # Qualifying evidence: symbol-specific (non-roundup) news and material filings.
            sum(len(n.symbols) < cfg.roundup_min_tickers for n in news) + len(filings),
        )

    def _news_fields(self, n: News, mask: Mask, cutoff: datetime) -> dict[str, Any]:
        cfg = self.cfg
        others = [s for s in n.symbols if s != mask.symbol]
        return {
            "hours_before_cutoff": _hours(cutoff, n.created_at),
            "source": n.source or "unknown",
            "headline": mask.apply(n.headline)[: cfg.news_headline_chars],
            "summary": mask.apply(n.summary)[: cfg.news_summary_chars] or None,
            "tickers_tagged": len(n.symbols),
            "roundup": len(n.symbols) >= cfg.roundup_min_tickers,
            "mentions_other_tickers": bool(others),
        }

    def _context(self, session: date) -> dict[str, Any]:
        if session not in self._ctx:
            self._ctx[session] = market_context(
                self.panel,
                self.members,
                self.cfg.context_symbols,
                session,
                self.cfg.context_sessions,
            )
        return self._ctx[session]
