"""Three-way classification of the shock table under the frozen 1b rule (phase 1b, step 4).

Joins the phase-1a classified table with the 1b CIK map (validity ranges honoured), the union
of the two filing indexes, and the news evidence table. Produces `info_class` in
{INFO, NO_INFO, UNKNOWN} plus the sensitivity classes. Every column is still same-session; the
forward-column assertion from phase 1a is applied to the result.
"""

from collections.abc import Sequence
from datetime import date

from app.shock import config as C
from app.shock import events
from app.shock.store import ShockStore


def _class_sql(info_expr: str) -> str:
    return f"""CASE WHEN {info_expr} THEN 'INFO'
        WHEN cik_1b IS NULL OR NOT coalesce(news_covered, false)
             OR coalesce(n_specific_unverifiable, 0) > 0 THEN 'UNKNOWN'
        ELSE 'NO_INFO' END"""


def build(
    store: ShockStore, sessions: Sequence[date], rel: str = "events/shocks_classified_2.parquet"
) -> None:
    if store.exists(rel):
        return
    con = store.connect()
    con.register("win", events.windows(sessions))
    cls1 = store.path("events/shocks_classified.parquet").as_posix()
    cikmap = store.path("filings/cik_map_2.parquet").as_posix()
    index = store.path("filings/index.parquet").as_posix()
    index2 = store.path("filings/index_2.parquet").as_posix()
    evidence = store.path("events/news_evidence.parquet").as_posix()
    out = store.path(rel)
    tmp = out.with_suffix(".parquet.tmp")
    items_re = "|".join(i.replace(".", r"\.") for i in C.INFO_8K_ITEMS)
    con.execute(
        f"""
        COPY (
        WITH s AS (
            SELECT sh.*, w.win_start, w.win_end
            FROM read_parquet('{cls1}') sh JOIN win w USING (session)
        ),
        m AS (
            SELECT s.symbol, s.session,
                CASE WHEN count(DISTINCT m.cik) = 1 THEN max(m.cik) END AS cik_1b,
                CASE WHEN count(DISTINCT m.cik) = 1 THEN max(m.method) END AS cik_method_1b,
                count(DISTINCT m.cik) AS n_mappings
            FROM s JOIN read_parquet('{cikmap}') m
              ON m.symbol = s.symbol AND m.cik IS NOT NULL
             AND (m.valid_from IS NULL OR s.session BETWEEN m.valid_from AND m.valid_to)
            GROUP BY 1, 2
        ),
        nc AS (
            SELECT s.symbol, s.session, true AS non_common_ftd
            FROM s JOIN read_parquet('{cikmap}') m
              ON m.symbol = s.symbol AND m.method = 'ftd_non_common'
             AND (m.valid_from IS NULL OR s.session BETWEEN m.valid_from AND m.valid_to)
            GROUP BY 1, 2
        ),
        idx AS (
            SELECT cik, accession, form, items, acceptance_at FROM read_parquet('{index}')
            UNION
            SELECT cik, accession, form, items, acceptance_at FROM read_parquet('{index2}')
        ),
        f AS (
            SELECT s.symbol, s.session,
                count(*) AS n_8k_1b,
                count(*) FILTER (
                    WHERE regexp_matches(i.items, '(^|,)({items_re})(,|$)')) AS n_8k_info_1b,
                bool_or(regexp_matches(i.items, '(^|,)2\\.02(,|$)')) AS earnings_8k_1b,
                string_agg(DISTINCT i.items, ';') AS items_8k_1b
            FROM s JOIN m USING (symbol, session) JOIN idx i ON i.cik = m.cik_1b
            WHERE i.form IN ('8-K', '8-K/A')
              AND i.acceptance_at > s.win_start AND i.acceptance_at <= s.win_end
            GROUP BY 1, 2
        ),
        j AS (
            SELECT s.* EXCLUDE (win_start, win_end),
                m.cik_1b, m.cik_method_1b, coalesce(m.n_mappings, 0) AS n_mappings,
                coalesce(f.n_8k_1b, 0) AS n_8k_1b,
                coalesce(f.n_8k_info_1b, 0) AS n_8k_info_1b,
                coalesce(f.earnings_8k_1b, false) AS earnings_8k_1b,
                f.items_8k_1b,
                coalesce(e.n_specific, 0) AS n_specific,
                coalesce(e.n_specific_unverifiable, 0) AS n_specific_unverifiable,
                coalesce(e.n_prior_headlines, 0) AS n_prior_headlines,
                e.min_novelty_sim,
                coalesce(e.n_novel, 0) AS n_novel,
                coalesce(e.n_novel_low, 0) AS n_novel_low,
                coalesce(e.n_novel_high, 0) AS n_novel_high,
                coalesce(e.news_covered, false) AS news_covered,
                e.first_specific_at,
                coalesce(nc.non_common_ftd, false) AS non_common_ftd,
                coalesce(f.n_8k_info_1b, 0) > 0 AS info_8k_1b,
                coalesce(e.n_novel, 0) > 0 AS info_news_novel
            FROM s LEFT JOIN m USING (symbol, session)
                   LEFT JOIN f USING (symbol, session)
                   LEFT JOIN nc USING (symbol, session)
                   LEFT JOIN read_parquet('{evidence}') e USING (symbol, session)
        )
        SELECT j.*,
            {_class_sql("info_8k_1b OR info_news_novel")} AS info_class,
            {_class_sql("info_8k_1b OR n_novel_low > 0")} AS info_class_low,
            {_class_sql("info_8k_1b OR n_novel_high > 0")} AS info_class_high,
            CASE WHEN info_8k_1b OR n_specific > 0 THEN 'INFO' ELSE 'NO_INFO' END AS info_class_1a,
            (info_8k_1b OR info_news_novel) AND earnings_8k_1b AS earnings_info
        FROM j
        ORDER BY session, symbol
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    cols = [
        d[0]
        for d in con.execute(f"SELECT * FROM read_parquet('{tmp.as_posix()}') LIMIT 0").description
    ]
    events.assert_no_forward_columns(cols)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"columns": cols, "rule": "protocol1b"})
