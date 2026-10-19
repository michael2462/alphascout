"""CIK coverage report after the fails-to-deliver remedy (phase 1b, step 5).

Counts only: mapping methods before and after, member-session and shock coverage by year and
half, the verification log, unresolved symbols, and the three-way class shares. No forward
return exists when this runs.
"""

from typing import Any

import duckdb

from app.shock.store import ShockStore


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def report(store: ShockStore) -> dict[str, Any]:
    con = store.connect()
    p = {
        k: store.path(v).as_posix()
        for k, v in {
            "cand": "symbols/candidates.parquet",
            "uni": "universe/daily_universe.parquet",
            "m1": "filings/cik_map.parquet",
            "m2": "filings/cik_map_2.parquet",
            "log": "filings/cik_remap_log.parquet",
            "cls1": "events/shocks_classified.parquet",
            "cls2": "events/shocks_classified_2.parquet",
            "ev": "events/news_evidence.parquet",
        }.items()
    }
    out: dict[str, Any] = {}
    out["methods_before"] = _rows(
        con,
        f"""SELECT m.method, count(*) AS symbols
            FROM read_parquet('{p["m1"]}') m JOIN read_parquet('{p["cand"]}') c USING (symbol)
            WHERE c.eligible GROUP BY 1 ORDER BY 2 DESC""",
    )
    out["methods_after"] = _rows(
        con,
        f"""SELECT method, count(*) AS rows, count(DISTINCT symbol) AS symbols,
                   count(*) FILTER (WHERE cik IS NOT NULL) AS mapped_rows
            FROM read_parquet('{p["m2"]}') GROUP BY 1 ORDER BY 2 DESC""",
    )
    out["member_sessions_mapped_by_year"] = _rows(
        con,
        f"""
        WITH u AS (SELECT symbol, session FROM read_parquet('{p["uni"]}')
                   WHERE in_study AND member),
        m2 AS (SELECT u.symbol, u.session, count(DISTINCT m.cik) AS n
               FROM u JOIN read_parquet('{p["m2"]}') m
                 ON m.symbol = u.symbol AND m.cik IS NOT NULL
                AND (m.valid_from IS NULL OR u.session BETWEEN m.valid_from AND m.valid_to)
               GROUP BY 1, 2)
        SELECT year(u.session) AS year, count(*) AS member_sessions,
               round(count(*) FILTER (WHERE m1.cik IS NOT NULL) * 1.0 / count(*), 4) AS before,
               round(count(*) FILTER (WHERE m2.n = 1) * 1.0 / count(*), 4) AS after,
               count(*) FILTER (WHERE m2.n > 1) AS ambiguous_sessions
        FROM u LEFT JOIN read_parquet('{p["m1"]}') m1 USING (symbol)
               LEFT JOIN m2 USING (symbol, session)
        GROUP BY 1 ORDER BY 1""",
    )
    out["positive_shocks_with_cik_by_half"] = _rows(
        con,
        f"""SELECT a.half, count(*) AS n,
                   count(*) FILTER (WHERE a.cik IS NOT NULL) AS before,
                   count(*) FILTER (WHERE b.cik_1b IS NOT NULL) AS after,
                   round(count(*) FILTER (WHERE b.cik_1b IS NOT NULL) * 1.0 / count(*), 4)
                       AS after_share
            FROM read_parquet('{p["cls1"]}') a JOIN read_parquet('{p["cls2"]}') b
              USING (symbol, session)
            WHERE a.sign = 1 GROUP BY 1 ORDER BY 1""",
    )
    out["remap_log_decisions"] = _rows(
        con,
        f"""SELECT match_kind, decision, count(*) AS n,
                   count(*) FILTER (WHERE name_ok) AS name_ok,
                   count(*) FILTER (WHERE filings_in_span > 0) AS filings_in_span,
                   count(*) FILTER (WHERE ticker_match) AS ticker_match
            FROM read_parquet('{p["log"]}') GROUP BY 1, 2 ORDER BY 1, 2""",
    )
    out["unresolved_top_by_member_sessions"] = _rows(
        con,
        f"""
        WITH u AS (SELECT symbol, count(*) AS member_sessions, min(session) AS first_s,
                          max(session) AS last_s
                   FROM read_parquet('{p["uni"]}') WHERE in_study AND member GROUP BY 1),
        r AS (SELECT symbol, string_agg(DISTINCT method, ',') AS methods,
                     string_agg(DISTINCT name_norm, ' / ') AS names
              FROM read_parquet('{p["m2"]}') WHERE method LIKE 'ftd_%' AND cik IS NULL
              GROUP BY 1)
        SELECT r.symbol, r.methods, r.names, u.member_sessions, u.first_s, u.last_s
        FROM r JOIN u USING (symbol)
        WHERE r.symbol NOT IN (SELECT symbol FROM read_parquet('{p["m2"]}') WHERE cik IS NOT NULL)
        ORDER BY u.member_sessions DESC LIMIT 40""",
    )
    out["verified_sample"] = _rows(
        con,
        f"""SELECT symbol, cik, method, name_norm, valid_from, valid_to
            FROM read_parquet('{p["m2"]}') WHERE method LIKE 'ftd_%' AND cik IS NOT NULL
            ORDER BY hash(symbol) LIMIT 25""",
    )
    out["classes_by_half_sign"] = _rows(
        con,
        f"""SELECT half, sign, info_class, count(*) AS n,
                   round(count(*) * 1.0 / sum(count(*)) OVER (PARTITION BY half, sign), 4)
                       AS share,
                   count(*) FILTER (WHERE info_8k_1b) AS by_8k,
                   count(*) FILTER (WHERE info_news_novel) AS by_novel_news,
                   count(*) FILTER (WHERE earnings_info) AS earnings
            FROM read_parquet('{p["cls2"]}') GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""",
    )
    out["unknown_reasons_positive"] = _rows(
        con,
        f"""SELECT half,
                   count(*) FILTER (WHERE cik_1b IS NULL) AS no_cik,
                   count(*) FILTER (WHERE NOT news_covered) AS no_news_coverage,
                   count(*) FILTER (WHERE n_specific_unverifiable > 0) AS unverifiable_news,
                   count(*) FILTER (WHERE non_common_ftd) AS non_common_ftd,
                   count(*) AS unknown
            FROM read_parquet('{p["cls2"]}')
            WHERE sign = 1 AND info_class = 'UNKNOWN' GROUP BY 1 ORDER BY 1""",
    )
    out["novelty_positive"] = _rows(
        con,
        f"""SELECT half,
                   count(*) FILTER (WHERE n_specific > 0) AS with_specific_news,
                   count(*) FILTER (WHERE n_novel > 0) AS novel_at_0_5,
                   count(*) FILTER (WHERE n_novel_low > 0) AS novel_at_0_3,
                   count(*) FILTER (WHERE n_novel_high > 0) AS novel_at_0_7,
                   round(avg(min_novelty_sim), 4) AS mean_min_sim,
                   round(avg(n_prior_headlines), 2) AS mean_prior_headlines
            FROM read_parquet('{p["cls2"]}') WHERE sign = 1 GROUP BY 1 ORDER BY 1""",
    )
    con.close()
    return out


def _table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_none_\n"
    cols = list(rows[0])
    s = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    s += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    return "\n".join(s) + "\n"


def render(rep: dict[str, Any]) -> str:
    s = ["# shock-test-v1: CIK coverage after the fails-to-deliver remedy\n"]
    for key, rows in rep.items():
        s.append(f"\n## {key}\n\n" + _table(rows))
    return "\n".join(s)
