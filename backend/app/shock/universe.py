"""Point-in-time daily universe (phase 1a, step 3).

For every eligible symbol and every session with a bar, from raw (unadjusted) prices only:
integrity segments split the series where more than `SEGMENT_GAP_DAYS` calendar days pass
between consecutive bars (ticker reuse, long halts, relistings); the previous close, the median
dollar volume of the preceding 20 sessions and the number of prior bars in the segment decide
membership before the session opens. Nothing from the session itself or later is used.
"""

from datetime import date

from app.shock import config as C
from app.shock.store import ShockStore


def build(store: ShockStore, rel: str = "universe/daily_universe.parquet") -> None:
    if store.exists(rel):
        return
    con = store.connect()
    daily = store.path("bars/daily.parquet").as_posix()
    symbols = store.path("symbols/candidates.parquet").as_posix()
    out = store.path(rel)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    tiers = " ".join(
        f"WHEN adv20 >= {floor} THEN '{name}'" for name, floor, _ in C.LIQUIDITY_TIERS if floor > 0
    )
    con.execute(
        f"""
        COPY (
        WITH raw AS (
            SELECT b.symbol, b.session, b.close, b.volume
            FROM read_parquet('{daily}') b
            JOIN read_parquet('{symbols}') s USING (symbol)
            WHERE b.adj = 'raw' AND s.eligible
        ),
        brk AS (
            SELECT *,
                CASE WHEN lag(session) OVER w IS NULL THEN 0
                     WHEN datediff('day', lag(session) OVER w, session)
                          > {C.SEGMENT_GAP_DAYS} THEN 1
                     ELSE 0 END AS new_segment
            FROM raw WINDOW w AS (PARTITION BY symbol ORDER BY session)
        ),
        seg AS (
            SELECT symbol, session, close, volume,
                sum(new_segment) OVER (PARTITION BY symbol ORDER BY session
                                       ROWS UNBOUNDED PRECEDING) AS segment
            FROM brk
        ),
        feat AS (
            SELECT symbol, session, segment,
                lag(close) OVER w AS prev_close_raw,
                row_number() OVER w - 1 AS prior_bars,
                quantile_cont(close * volume, 0.5) OVER (
                    w ROWS BETWEEN {C.ADV_SESSIONS} PRECEDING AND 1 PRECEDING) AS adv20,
                count(*) OVER (w ROWS BETWEEN {C.ADV_SESSIONS} PRECEDING AND 1 PRECEDING) AS adv_n
            FROM seg WINDOW w AS (PARTITION BY symbol, segment ORDER BY session)
        )
        SELECT symbol, session, CAST(segment AS INTEGER) AS segment, prev_close_raw, adv20,
            CAST(prior_bars AS INTEGER) AS prior_bars,
            session BETWEEN DATE '{C.STUDY_START}' AND DATE '{C.STUDY_END}' AS in_study,
            coalesce(prev_close_raw >= {C.MIN_PRIOR_CLOSE}
                     AND adv_n = {C.ADV_SESSIONS}
                     AND adv20 >= {C.MIN_ADV20_DOLLARS}
                     AND prior_bars >= {C.MIN_PRIOR_BARS}, false) AS member,
            CASE {tiers} ELSE 'small' END AS liquidity_tier
        FROM feat
        ORDER BY symbol, session
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"rule": "config.protocol()"})


def sessions(store: ShockStore) -> list[date]:
    """Trading sessions in the bar data (every session has at least one bar)."""
    con = store.connect()
    daily = store.path("bars/daily.parquet").as_posix()
    rows = con.execute(
        f"SELECT DISTINCT session FROM read_parquet('{daily}') WHERE adj='raw' ORDER BY session"
    ).fetchall()
    con.close()
    return [r[0] for r in rows]
