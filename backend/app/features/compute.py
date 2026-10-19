"""features-v1: deterministic context features for each canonical ORB signal.

Every value is computed from data available at or before the signal's decision time T (the
close of the trigger bar). Each row records `max_source_ts`, the latest timestamp of any
input it used, and `assert_point_in_time` fails if any row used data after T.

| Id | Feature                      | Inputs (all <= T)                                   |
| F1 | open_rvol                    | today's 09:30+09:35 volume / median of the same two |
|    |                              | slots over the prior 20 sessions (>= 15, one segment)|
| F2 | gap_pct, gap_atr             | today's open vs prior close; ATR14 of daily bars    |
| F3 | cost_to_risk_r (ex ante)     | spread at T, 5+5 bps slippage, sell fees / risk     |
| F4 | spy_ret, spy_vol20           | SPY close at T vs prior close; 20-d realized vol    |
| F5 | rel_strength                 | stock minus sector ETF return, open -> T            |
| F6 | news_fresh, news_count,      | symbol news since prior close (created <= T-2min,   |
|    | results_8k_24h,              | not edited after T); 8-K item 2.02 and material     |
|    | material_filing_24h          | filings accepted within 24 h                        |
| F7 | novelty_sim, novelty_new     | TF-IDF cosine of the latest fresh headline vs the   |
|    |                              | symbol's prior 30 days; new if < 0.5                |
| F8 | pm_rvol, pm_ret              | pre-market bars through 09:10 ET vs prior 20 days   |
"""

import math
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.backtest.data_access import ResearchDataAccess
from app.backtest.fees import sell_fees
from app.core.calendar import ET, MarketCalendar
from app.db.models import NewsItem, NewsWindow, SecFiling
from app.domain.market import Bar
from app.features.extended import ExtendedBarAccess, premarket_volume_and_close
from app.features.sectors import FALLBACK, SECTORS_VERSION
from app.features.signals import Signal
from app.obs.logging import get_logger
from app.research.bundle import MATERIAL_FORMS, RESULTS_ITEM

FEATURES_VERSION = "features-v1"
LOOKBACK_SESSIONS = 20
MIN_LOOKBACK = 15
ATR_SESSIONS = 14
NEWS_BUFFER_S = 120
NEWS_PRIOR_DAYS = 30
NOVELTY_NEW_BELOW = 0.5
ROUNDUP_MIN_TICKERS = 5
SLIPPAGE_BPS_ENTRY = 5
SLIPPAGE_BPS_EXIT = 5
BAR = timedelta(minutes=5)
log = get_logger("features.compute")

_TOKEN = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset(
    [
        "the", "and", "for", "with", "from", "that", "this", "are", "its", "has", "have",
        "will", "after", "into", "over", "under", "about", "stock", "stocks", "shares",
        "share", "price", "prices", "market", "markets", "today", "says", "said", "report",
        "reports", "inc", "corp", "company", "ltd", "plc",
    ]
)  # fmt: skip


class PointInTimeError(AssertionError):
    pass


@dataclass(frozen=True, slots=True)
class MiniBar:
    """A bar reduced to what features need (a pydantic Bar is ~10x larger)."""

    start: datetime
    end: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Daily:
    session: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    segment: int


@dataclass
class FeatureRow:
    symbol: str
    session: date
    fold: int
    decision_at: datetime
    minutes_since_open: int
    # F1
    open_rvol: float | None
    # F2
    gap_pct: float | None
    gap_atr: float | None
    # F3
    cost_to_risk_r: float
    spread_pct: float
    # F4
    spy_ret: float | None
    spy_vol20: float | None
    # F5
    rel_strength: float | None
    benchmark: str
    # F6
    news_fresh: bool
    news_count: int
    results_8k_24h: bool | None
    material_filing_24h: bool | None
    # F7
    novelty_sim: float | None
    novelty_new: bool | None
    # F8
    pm_rvol: float | None
    pm_ret: float | None
    # outcomes and identifiers (never used by features)
    gross_r: float
    net_r: float
    exit_reason: str
    risk_usd: float
    entry_ask: float
    stop_raw: float
    max_source_ts: datetime

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# -- helpers ------------------------------------------------------------------------------------


def _session_of(b: Bar) -> date:
    return b.start.astimezone(ET).date()


def _daily(session: date, bars: Sequence[MiniBar], segment: int) -> Daily:
    return Daily(
        session,
        bars[0].open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        bars[-1].close,
        float(sum(b.volume for b in bars)),
        segment,
    )


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def cosine_tfidf(query: str, corpus: Sequence[str]) -> float:
    """Max TF-IDF cosine similarity between `query` and any document in `corpus` (0 if empty)."""
    if not corpus:
        return 0.0
    docs = [tokens(d) for d in corpus]
    q = tokens(query)
    if not q:
        return 0.0
    n = len(docs) + 1
    df: dict[str, int] = defaultdict(int)
    for d in [*docs, q]:
        for t in set(d):
            df[t] += 1

    def vec(d: list[str]) -> dict[str, float]:
        tf: dict[str, float] = defaultdict(float)
        for t in d:
            tf[t] += 1.0
        return {t: (c / len(d)) * (math.log((1 + n) / (1 + df[t])) + 1.0) for t, c in tf.items()}

    def cos(a: dict[str, float], b: dict[str, float]) -> float:
        num = sum(v * b.get(k, 0.0) for k, v in a.items())
        den = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
        return num / den if den else 0.0

    qv = vec(q)
    return max((cos(qv, vec(d)) for d in docs if d), default=0.0)


# -- engine -------------------------------------------------------------------------------------


@dataclass
class _News:
    id: int
    created_at: datetime
    updated_at: datetime
    headline: str
    symbols: tuple[str, ...]


@dataclass
class _Filing:
    form: str
    items: str
    acceptance_at: datetime


class FeatureEngine:
    def __init__(
        self,
        calendar: MarketCalendar,
        access: ResearchDataAccess,
        ext_access: ExtendedBarAccess | None,
        sessions: sessionmaker[Session],
        sector_map: dict[str, tuple[str, int | None]],
        cik_map: dict[str, int],
    ) -> None:
        self.cal, self.access, self.ext, self.db = calendar, access, ext_access, sessions
        self.sector_map, self.cik_map = sector_map, cik_map
        self._bars: dict[str, dict[date, list[MiniBar]]] = {}
        self._resident: set[str] = set()  # benchmarks stay loaded; members are loaded per symbol
        self._segment: dict[str, dict[date, int]] = {}
        self._daily: dict[str, dict[date, Daily]] = {}
        self._pm: dict[tuple[str, date], tuple[float, float | None]] = {}
        self._news: dict[str, list[_News]] = {}
        self._filings: dict[str, list[_Filing]] = {}
        self.first: date | None = None  # bar warm-up start (bars only)
        self.first_signal: date | None = None  # earliest signal session (news, filings)
        self.last: date | None = None

    # -- loading -------------------------------------------------------------------------------

    def prepare(
        self,
        signals: Sequence[Signal],
        *,
        news: dict[str, list["_News"]] | None = None,
        filings: dict[str, list["_Filing"]] | None = None,
    ) -> None:
        """Load bars, news and filings for the signals' range. `news`/`filings` may be injected
        (tests); otherwise they come from the insert-only stores, with coverage checks."""
        days = sorted({s.session for s in signals})
        self.first_signal = days[0]  # text sources only need to cover the signals' range
        self.first = self.cal.sessions_ending(
            self.cal.previous_session(days[0]), LOOKBACK_SESSIONS + 2
        )[0]
        self.last = days[-1]
        syms = sorted({s.symbol for s in signals})
        benches = sorted({self.sector_map.get(s, (FALLBACK, None))[0] for s in syms} | {"SPY"})
        for sym in benches:
            self._load_bars(sym)
            self._resident.add(sym)
        if news is None:
            self._load_news(syms)
        else:
            self._news = news
        if filings is None:
            self._load_filings(syms)
        else:
            self._filings = filings
        log.info("features_prepared", symbols=len(syms), first=str(self.first), last=str(self.last))

    def _load_bars(self, sym: str) -> None:
        assert self.first is not None and self.last is not None
        by_day: dict[date, list[MiniBar]] = {}
        seg_of: dict[date, int] = {}
        for i, seg in enumerate(self.access.read_segments(sym, self.first, self.last)):
            for b in seg:
                d = _session_of(b)
                by_day.setdefault(d, []).append(
                    MiniBar(b.start, b.end, b.open, b.high, b.low, b.close, float(b.volume))
                )
                seg_of[d] = i
        for bars in by_day.values():
            bars.sort(key=lambda b: b.start)
        self._bars[sym] = by_day
        self._segment[sym] = seg_of
        self._daily[sym] = {d: _daily(d, bars, seg_of[d]) for d, bars in by_day.items()}

    def _load_news(self, syms: Sequence[str]) -> None:
        assert self.first_signal is not None and self.last is not None
        lo = datetime.combine(self.first_signal, datetime.min.time(), UTC) - timedelta(
            days=NEWS_PRIOR_DAYS
        )
        hi = datetime.combine(self.last, datetime.min.time(), UTC) + timedelta(days=2)
        wanted = set(syms)
        with self.db() as s:
            # Coverage: every symbol needs fetched windows spanning [lo, hi).
            win = defaultdict(list)
            for w in s.scalars(
                select(NewsWindow).where(NewsWindow.end_at > lo, NewsWindow.start_at < hi)
            ):
                win[w.symbol].append((w.start_at, w.end_at))
            for sym in syms:
                cur = lo
                for a, b in sorted(win.get(sym, [])):
                    if a <= cur < b:
                        cur = b
                if cur < hi:
                    raise LookupError(
                        f"news windows for {sym} do not cover {cur.date()}..{hi.date()}"
                    )
            rows = s.scalars(
                select(NewsItem).where(NewsItem.created_at >= lo, NewsItem.created_at < hi)
            ).all()
            versions: dict[int, list[NewsItem]] = defaultdict(list)
            for r in rows:
                if wanted & set(r.symbols):
                    versions[r.id].append(r)
        out: dict[str, list[_News]] = defaultdict(list)
        for vs in versions.values():
            latest = max(vs, key=lambda r: r.updated_at)
            if not (latest.headline or latest.summary):
                continue
            n = _News(
                latest.id,
                latest.created_at,
                max(v.updated_at for v in vs),
                latest.headline,
                tuple(latest.symbols),
            )
            for sym in set(latest.symbols) & wanted:
                out[sym].append(n)
        for sym in out:
            out[sym].sort(key=lambda n: n.created_at)
        self._news = dict(out)

    def _load_filings(self, syms: Sequence[str]) -> None:
        assert self.first_signal is not None and self.last is not None
        ciks = {sym: self.cik_map[sym] for sym in syms if sym in self.cik_map}
        lo = datetime.combine(self.first_signal, datetime.min.time(), UTC) - timedelta(days=2)
        hi = datetime.combine(self.last, datetime.min.time(), UTC) + timedelta(days=2)
        with self.db() as s:
            rows = s.scalars(
                select(SecFiling).where(
                    SecFiling.cik.in_(set(ciks.values())),
                    SecFiling.acceptance_at >= lo,
                    SecFiling.acceptance_at < hi,
                )
            ).all()
        by_cik: dict[int, list[_Filing]] = defaultdict(list)
        for r in rows:
            by_cik[r.cik].append(_Filing(r.form, r.items, r.acceptance_at))
        self._filings = {
            sym: sorted(by_cik.get(cik, []), key=lambda f: f.acceptance_at)
            for sym, cik in ciks.items()
        }

    # -- per-signal features -------------------------------------------------------------------

    def compute(self, sig: Signal) -> FeatureRow:
        sym, day, t = sig.symbol, sig.session, sig.decision_at
        if sym not in self._bars:
            self._load_bars(sym)
        used: list[datetime] = [t]
        bars = self._bars[sym].get(day, [])
        sess = self.cal.session(day)
        assert sess is not None
        open_utc = sess.open_utc
        today_until_t = [b for b in bars if b.end <= t]
        if not today_until_t or today_until_t[-1].end != t:
            raise PointInTimeError(f"{sym} {day}: no bar ends at the decision time {t}")
        prior_days = self.cal.sessions_ending(self.cal.previous_session(day), LOOKBACK_SESSIONS)
        seg = self._segment[sym].get(day)
        same_seg = [d for d in prior_days if self._segment[sym].get(d) == seg]

        # F1: opening relative volume (09:30 + 09:35 bars; both complete by the first signal).
        def two_slot_volume(d: date) -> float | None:
            bs = {b.start: b.volume for b in self._bars[sym].get(d, [])}
            o = self.cal.session(d)
            assert o is not None
            v0, v1 = bs.get(o.open_utc), bs.get(o.open_utc + BAR)
            return float(v0 + v1) if v0 is not None and v1 is not None else None

        today_two = two_slot_volume(day)
        hist = [v for d in same_seg if (v := two_slot_volume(d)) is not None]
        open_rvol = None
        if today_two is not None and len(hist) >= MIN_LOOKBACK and statistics.median(hist) > 0:
            open_rvol = today_two / statistics.median(hist)

        # F2: gap vs prior close, raw and in daily ATR14 units (same segment only).
        dailies = self._daily[sym]
        prev = (
            dailies.get(prior_days[-1]) if self._segment[sym].get(prior_days[-1]) == seg else None
        )
        gap_pct = gap_atr = None
        if prev is not None and prev.close > 0:
            gap_pct = bars[0].open / prev.close - 1.0
            trs = []
            seq = [d for d in same_seg if d in dailies]
            for a, b in pairwise(seq):
                pa, pb = dailies[a], dailies[b]
                trs.append(max(pb.high - pb.low, abs(pb.high - pa.close), abs(pb.low - pa.close)))
            if len(trs) >= ATR_SESSIONS:
                atr = statistics.fmean(trs[-ATR_SESSIONS:])
                gap_atr = (bars[0].open - prev.close) / atr if atr > 0 else None

        # F3: ex-ante cost-to-risk, raw prices. Spread at T, 5+5 bps slippage, sell fees.
        spread = max(sig.entry_ask - sig.entry_bid, 0.0)
        slip = sig.entry_ask * (SLIPPAGE_BPS_ENTRY + SLIPPAGE_BPS_EXIT) / 10_000
        fees = float(sell_fees(day, 1, Decimal(str(round(sig.entry_ask, 4)))).total)
        risk = max(sig.entry_ask - sig.stop_raw, 1e-9)
        cost_to_risk = (spread + slip + fees) / risk

        # F4: SPY from prior close to T, and 20-day realized volatility of daily log returns.
        spy_ret, spy_vol20 = self._bench_return_from_prior_close("SPY", day, t, used), None
        spy_daily = self._daily["SPY"]
        closes = [spy_daily[d].close for d in prior_days if d in spy_daily]
        if len(closes) >= MIN_LOOKBACK:
            lr = [math.log(b / a) for a, b in pairwise(closes) if a > 0 and b > 0]
            spy_vol20 = statistics.stdev(lr) if len(lr) >= 2 else None

        # F5: relative strength since the open vs the sector ETF (fallback SPY).
        bench = self.sector_map.get(sym, (FALLBACK, None))[0]
        if bench not in self._bars:
            bench = FALLBACK
        stock_move = today_until_t[-1].close / bars[0].open - 1.0 if bars[0].open > 0 else None
        bench_move = self._bench_return_from_open(bench, day, t, used)
        rel_strength = (
            stock_move - bench_move if stock_move is not None and bench_move is not None else None
        )

        # F6/F7: news since the prior close; filings within 24 h.
        prior_close = self.cal.session(prior_days[-1])
        assert prior_close is not None
        fresh_lo, fresh_hi = prior_close.close_utc, t - timedelta(seconds=NEWS_BUFFER_S)
        fresh, prior_heads = [], []
        for n in self._news.get(sym, []):
            if n.updated_at > t:
                continue  # edited after T: the version visible at T is unknown
            if len(n.symbols) >= ROUNDUP_MIN_TICKERS:
                continue
            if fresh_lo <= n.created_at <= fresh_hi:
                fresh.append(n)
            elif t - timedelta(days=NEWS_PRIOR_DAYS) <= n.created_at < fresh_lo:
                prior_heads.append(n.headline)
        used += [n.created_at for n in fresh] + [n.updated_at for n in fresh]
        novelty_sim = novelty_new = None
        if fresh:
            novelty_sim = cosine_tfidf(fresh[-1].headline, prior_heads)
            novelty_new = novelty_sim < NOVELTY_NEW_BELOW
        results_8k = material = None
        if sym in self._filings:
            lo24 = t - timedelta(hours=24)
            recent = [f for f in self._filings[sym] if lo24 <= f.acceptance_at <= fresh_hi]
            used += [f.acceptance_at for f in recent]
            results_8k = any(f.form.startswith("8-K") and RESULTS_ITEM in f.items for f in recent)
            material = any(f.form in MATERIAL_FORMS for f in recent)

        # F8: pre-market activity through 09:10 ET (None without the extended store).
        pm_rvol = pm_ret = None
        if self.ext is not None:
            vol_today, close_today = self._premarket(sym, day)
            hist_pm = [self._premarket(sym, d)[0] for d in same_seg]
            hist_pm = [v for v in hist_pm if v is not None]
            if len(hist_pm) >= MIN_LOOKBACK and statistics.fmean(hist_pm) > 0:
                pm_rvol = vol_today / statistics.fmean(hist_pm)
            if close_today is not None and prev is not None and prev.close > 0:
                pm_ret = close_today / prev.close - 1.0

        max_ts = max(used)
        if max_ts > t:
            raise PointInTimeError(f"{sym} {day}: used data at {max_ts} after decision {t}")
        return FeatureRow(
            symbol=sym,
            session=day,
            fold=sig.fold,
            decision_at=t,
            minutes_since_open=int((t - open_utc).total_seconds() // 60),
            open_rvol=open_rvol,
            gap_pct=gap_pct,
            gap_atr=gap_atr,
            cost_to_risk_r=cost_to_risk,
            spread_pct=spread / sig.entry_ask if sig.entry_ask > 0 else 0.0,
            spy_ret=spy_ret,
            spy_vol20=spy_vol20,
            rel_strength=rel_strength,
            benchmark=bench,
            news_fresh=bool(fresh),
            news_count=len(fresh),
            results_8k_24h=results_8k,
            material_filing_24h=material,
            novelty_sim=novelty_sim,
            novelty_new=novelty_new,
            pm_rvol=pm_rvol,
            pm_ret=pm_ret,
            gross_r=sig.gross_r,
            net_r=sig.net_r,
            exit_reason=sig.exit_reason,
            risk_usd=sig.risk_usd,
            entry_ask=sig.entry_ask,
            stop_raw=sig.stop_raw,
            max_source_ts=max_ts,
        )

    def _bars_until(self, sym: str, day: date, t: datetime) -> list[MiniBar]:
        return [b for b in self._bars.get(sym, {}).get(day, []) if b.end <= t]

    def _bench_return_from_open(
        self, sym: str, day: date, t: datetime, used: list[datetime]
    ) -> float | None:
        bs = self._bars_until(sym, day, t)
        if not bs or bs[0].open <= 0:
            return None
        used.append(bs[-1].end)
        return bs[-1].close / bs[0].open - 1.0

    def _bench_return_from_prior_close(
        self, sym: str, day: date, t: datetime, used: list[datetime]
    ) -> float | None:
        bs = self._bars_until(sym, day, t)
        prev_day = self.cal.previous_session(day)
        prev = self._daily.get(sym, {}).get(prev_day)
        if not bs or prev is None or prev.close <= 0:
            return None
        used.append(bs[-1].end)
        return bs[-1].close / prev.close - 1.0

    def _premarket(self, sym: str, day: date) -> tuple[float, float | None]:
        key = (sym, day)
        if key not in self._pm:
            assert self.ext is not None
            self._pm[key] = premarket_volume_and_close(self.ext.premarket_bars(sym, day))
        return self._pm[key]

    def compute_all(self, signals: Iterable[Signal]) -> list[FeatureRow]:
        """Symbol by symbol: load a member's bars, compute its signals, release the bars."""
        by_sym: dict[str, list[Signal]] = defaultdict(list)
        for sig in signals:
            by_sym[sig.symbol].append(sig)
        rows: list[FeatureRow] = []
        for n, (sym, sigs) in enumerate(sorted(by_sym.items()), start=1):
            self._load_bars(sym)
            rows.extend(self.compute(sig) for sig in sigs)
            if sym not in self._resident:
                self._bars.pop(sym, None)
                self._segment.pop(sym, None)
                self._daily.pop(sym, None)
            if n % 25 == 0:
                log.info("features_progress", symbols=n, of=len(by_sym), rows=len(rows))
        rows.sort(key=lambda r: (r.decision_at, r.symbol))
        return rows


def assert_point_in_time(rows: Sequence[FeatureRow]) -> None:
    bad = [r for r in rows if r.max_source_ts > r.decision_at]
    if bad:
        raise PointInTimeError(f"{len(bad)} rows used data after their decision time")


def write_features(rows: Sequence[FeatureRow], path: Path) -> dict[str, Any]:
    import hashlib

    import pyarrow as pa
    import pyarrow.parquet as pq

    assert_point_in_time(rows)
    table = pa.Table.from_pylist([r.as_dict() for r in rows])
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd")
    return {
        "rows": len(rows),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "features_version": FEATURES_VERSION,
        "sectors_version": SECTORS_VERSION,
        "coverage": {
            "open_rvol": sum(r.open_rvol is not None for r in rows),
            "gap_atr": sum(r.gap_atr is not None for r in rows),
            "spy_ret": sum(r.spy_ret is not None for r in rows),
            "rel_strength": sum(r.rel_strength is not None for r in rows),
            "filings_available": sum(r.results_8k_24h is not None for r in rows),
            "news_fresh": sum(r.news_fresh for r in rows),
            "pm_rvol": sum(r.pm_rvol is not None for r in rows),
        },
    }
