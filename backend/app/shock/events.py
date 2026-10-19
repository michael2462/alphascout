"""The shock table and its information classification (phase 1a, steps 4 and 6).

A shock is a member session whose split-adjusted close-to-close return is at least
`SHOCK_ATR_MULTIPLE` times the trailing 14-session ATR (in return units), positive or negative.
Every column is known by that session's close. There is deliberately no column that looks at a
later session: `FORBIDDEN_COLUMNS` is asserted on the written table, and phase 1b will add
forward returns in a separate, separately approved step.

Classification: INFO if, in (previous session 16:00 ET, session 16:00 ET], the mapped CIK
accepted an 8-K with one of the predeclared items, or a Benzinga item tagging at most three
symbols including this one was created and not edited after the cutoff.
"""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

import pyarrow as pa

from app.core.calendar import ET
from app.shock import config as C
from app.shock.store import ShockStore

FORBIDDEN_COLUMNS: Final = ("fwd", "next", "exit", "pnl", "outcome", "ret_h", "return_1", "r_1")


def assert_no_forward_columns(columns: Sequence[str]) -> None:
    bad = [c for c in columns if any(f in c.lower() for f in FORBIDDEN_COLUMNS)]
    if bad:
        raise AssertionError(f"forward-looking columns in the event table: {bad}")


def build_shocks(store: ShockStore, rel: str = "events/shocks.parquet") -> None:
    if store.exists(rel):
        return
    con = store.connect()
    daily = store.path("bars/daily.parquet").as_posix()
    uni = store.path("universe/daily_universe.parquet").as_posix()
    out = store.path(rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    k, n_atr = C.SHOCK_ATR_MULTIPLE, C.ATR_SESSIONS
    con.execute(
        f"""
        COPY (
        WITH j AS (
            SELECT u.symbol, u.session, u.segment, u.in_study, u.member, u.prev_close_raw,
                   u.adv20, u.liquidity_tier, b.open, b.high, b.low, b.close, b.volume
            FROM read_parquet('{uni}') u
            JOIN read_parquet('{daily}') b USING (symbol, session)
            WHERE b.adj = 'split'
        ),
        x AS (
            SELECT *, lag(close) OVER w AS pclose FROM j
            WINDOW w AS (PARTITION BY symbol, segment ORDER BY session)
        ),
        tr AS (
            SELECT *,
                greatest(high - low, abs(high - pclose), abs(low - pclose)) / pclose AS tr_pct,
                close / pclose - 1 AS ret_cc,
                open / pclose - 1 AS gap_open,
                close / open - 1 AS intraday
            FROM x WHERE pclose IS NOT NULL AND pclose > 0 AND open > 0
        ),
        atr AS (
            SELECT *,
                avg(tr_pct) OVER (w ROWS BETWEEN {n_atr} PRECEDING AND 1 PRECEDING) AS atr{n_atr},
                count(tr_pct) OVER (w ROWS BETWEEN {n_atr} PRECEDING AND 1 PRECEDING) AS atr_n
            FROM tr WINDOW w AS (PARTITION BY symbol, segment ORDER BY session)
        )
        SELECT symbol, session, segment, year(session) AS year,
            CASE WHEN session <= DATE '{C.SCREENING_END}' THEN 'screening'
                 ELSE 'confirmation' END AS half,
            CASE WHEN ret_cc > 0 THEN 1 ELSE -1 END AS sign,
            ret_cc, gap_open, intraday, atr{n_atr} AS atr_pct, ret_cc / atr{n_atr} AS ret_atr,
            close * volume / adv20 AS dollar_volume_ratio,
            prev_close_raw, adv20, liquidity_tier
        FROM atr
        WHERE in_study AND member AND atr_n = {n_atr} AND atr{n_atr} > 0
          AND abs(ret_cc) >= {k} * atr{n_atr}
        ORDER BY session, symbol
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    cols = [
        d[0]
        for d in con.execute(f"SELECT * FROM read_parquet('{tmp.as_posix()}') LIMIT 0").description
    ]
    assert_no_forward_columns(cols)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"columns": cols})


def windows(sessions: Sequence[date]) -> pa.Table:
    """Per session: (previous session 16:00 ET, session 16:00 ET] as UTC instants."""
    rows = []
    for prev, cur in zip([None, *sessions[:-1]], sessions, strict=True):
        end = datetime.combine(cur, C.CUTOFF_ET, tzinfo=ET)
        start = datetime.combine(prev, C.CUTOFF_ET, tzinfo=ET) if prev else None
        rows.append({"session": cur, "win_start": start, "win_end": end})
    return pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [
                ("session", pa.date32()),
                ("win_start", pa.timestamp("us", tz="UTC")),
                ("win_end", pa.timestamp("us", tz="UTC")),
            ]
        ),
    )


def classify(
    store: ShockStore, sessions: Sequence[date], rel: str = "events/shocks_classified.parquet"
) -> None:
    if store.exists(rel):
        return
    con = store.connect()
    con.register("win", windows(sessions))
    shocks = store.path("events/shocks.parquet").as_posix()
    cikmap = store.path("filings/cik_map.parquet").as_posix()
    index = store.path("filings/index.parquet").as_posix()
    news = (store.root / "news" / "*.parquet").as_posix()
    out = store.path(rel)
    tmp = out.with_suffix(".parquet.tmp")
    items_re = "|".join(i.replace(".", r"\.") for i in C.INFO_8K_ITEMS)
    con.execute(
        f"""
        COPY (
        WITH s AS (
            SELECT sh.*, w.win_start, w.win_end, m.cik, m.method AS cik_method
            FROM read_parquet('{shocks}') sh
            JOIN win w USING (session)
            LEFT JOIN read_parquet('{cikmap}') m USING (symbol)
        ),
        f AS (
            SELECT s.symbol, s.session,
                count(*) AS n_8k,
                count(*) FILTER (
                    WHERE regexp_matches(i.items, '(^|,)({items_re})(,|$)')) AS n_8k_info,
                bool_or(regexp_matches(i.items, '(^|,)2\\.02(,|$)')) AS earnings_8k,
                string_agg(DISTINCT i.items, ';') AS items_8k
            FROM s JOIN read_parquet('{index}') i ON i.cik = s.cik
            WHERE i.form IN ('8-K', '8-K/A')
              AND i.acceptance_at > s.win_start AND i.acceptance_at <= s.win_end
            GROUP BY 1, 2
        ),
        nn AS (
            SELECT s.symbol, s.session,
                count(*) AS n_news,
                count(*) FILTER (WHERE n.n_symbols <= {C.INFO_NEWS_MAX_SYMBOLS}) AS n_news_specific,
                count(*) FILTER (WHERE n.updated_at > s.win_end) AS n_news_edited_after_cutoff,
                count(*) FILTER (WHERE n.n_symbols <= {C.INFO_NEWS_MAX_SYMBOLS}
                                   AND n.updated_at <= s.win_end) AS n_news_info
            FROM s JOIN (SELECT id, created_at, updated_at, n_symbols, unnest(symbols) AS symbol
                         FROM read_parquet('{news}')) n
              ON n.symbol = s.symbol AND n.created_at > s.win_start AND n.created_at <= s.win_end
            GROUP BY 1, 2
        )
        SELECT s.* EXCLUDE (win_start, win_end),
            coalesce(f.n_8k, 0) AS n_8k, coalesce(f.n_8k_info, 0) AS n_8k_info,
            coalesce(f.earnings_8k, false) AS earnings_8k, f.items_8k,
            coalesce(nn.n_news, 0) AS n_news, coalesce(nn.n_news_specific, 0) AS n_news_specific,
            coalesce(nn.n_news_edited_after_cutoff, 0) AS n_news_edited_after_cutoff,
            coalesce(nn.n_news_info, 0) AS n_news_info,
            coalesce(f.n_8k_info, 0) > 0 AS info_8k,
            coalesce(nn.n_news_info, 0) > 0 AS info_news,
            (coalesce(f.n_8k_info, 0) > 0 OR coalesce(nn.n_news_info, 0) > 0) AS info
        FROM s LEFT JOIN f USING (symbol, session) LEFT JOIN nn USING (symbol, session)
        ORDER BY session, symbol
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    cols = [
        d[0]
        for d in con.execute(f"SELECT * FROM read_parquet('{tmp.as_posix()}') LIMIT 0").description
    ]
    assert_no_forward_columns(cols)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"columns": cols})
