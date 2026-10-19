"""Coverage and point-in-time report for phase 1a. Counts only: no return after any event
session is computed here or anywhere in this package."""

from collections.abc import Sequence
from datetime import date
from typing import Any

import duckdb

from app.shock import config as C
from app.shock.store import ShockStore


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def _one(con: duckdb.DuckDBPyConnection, sql: str) -> dict[str, Any]:
    rows = _rows(con, sql)
    return rows[0] if rows else {}


def report(store: ShockStore, sessions: Sequence[date]) -> dict[str, Any]:
    con = store.connect()
    p = {
        k: store.path(v).as_posix()
        for k, v in {
            "cand": "symbols/candidates.parquet",
            "daily": "bars/daily.parquet",
            "uni": "universe/daily_universe.parquet",
            "shocks": "events/shocks.parquet",
            "cls": "events/shocks_classified.parquet",
            "cik": "filings/cik_map.parquet",
            "index": "filings/index.parquet",
            "fetch": "filings/fetch_log.parquet",
        }.items()
    }
    news = (store.root / "news" / "*.parquet").as_posix()
    have = {
        k: store.exists(v)
        for k, v in {
            "cls": "events/shocks_classified.parquet",
            "cik": "filings/cik_map.parquet",
            "index": "filings/index.parquet",
        }.items()
    }
    have["news"] = any(store.root.glob("news/*.parquet"))
    out: dict[str, Any] = {
        "protocol": C.protocol(),
        "protocol_sha256": C.protocol_hash(),
        "sessions": {"n": len(sessions), "first": str(sessions[0]), "last": str(sessions[-1])},
        "no_outcome_statement": "No column of any table in this store depends on a session after the row's own session.",
    }

    out["symbols"] = {
        "candidates": _one(
            con,
            f"SELECT count(*) AS n, count(*) FILTER (WHERE eligible) AS eligible FROM read_parquet('{p['cand']}')",
        ),
        "by_source_set": _rows(
            con,
            f"SELECT list_aggr(sources, 'string_agg', '+') AS sources, count(*) AS n, count(*) FILTER (WHERE eligible) AS eligible FROM read_parquet('{p['cand']}') GROUP BY 1 ORDER BY n DESC",
        ),
        "ineligible_reasons": _one(
            con,
            f"SELECT count(*) FILTER (WHERE NOT plain) AS not_plain, count(*) FILTER (WHERE listed = false) AS otc, count(*) FILTER (WHERE non_common = true) AS non_common FROM read_parquet('{p['cand']}')",
        ),
    }
    out["bars"] = {
        **_one(
            con,
            f"SELECT count(*) AS rows, count(DISTINCT symbol) AS symbols, min(session) AS first, max(session) AS last FROM read_parquet('{p['daily']}') WHERE adj='raw'",
        ),
        "eligible_symbols_with_bars_by_source_set": _rows(
            con,
            f"""
            SELECT list_aggr(c.sources, 'string_agg', '+') AS sources, count(*) AS symbols
            FROM read_parquet('{p["cand"]}') c
            WHERE c.eligible AND c.symbol IN (SELECT DISTINCT symbol FROM read_parquet('{p["daily"]}'))
            GROUP BY 1 ORDER BY symbols DESC""",
        ),
        "raw_vs_split_row_parity": _one(
            con,
            f"SELECT count(*) FILTER (WHERE adj='raw') = count(*) FILTER (WHERE adj='split') AS equal FROM read_parquet('{p['daily']}')",
        ),
    }
    # Symbols whose series ends before the study end and that are not active today: the
    # names a survivors-only universe would miss.
    con.execute(f"""
        CREATE TEMP TABLE ended AS
        SELECT u.symbol, max(u.session) AS last_session,
               max(u.session) < DATE '{C.STUDY_END}' - INTERVAL 10 DAY AND coalesce(c.status, '') <> 'active' AS ended_early,
               coalesce(c.status, '') = 'active' AS active_today
        FROM read_parquet('{p["uni"]}') u LEFT JOIN read_parquet('{p["cand"]}') c USING (symbol)
        GROUP BY u.symbol, c.status""")
    out["universe"] = {
        "by_year": _rows(
            con,
            f"""
            SELECT year(u.session) AS year, count(DISTINCT u.session) AS sessions,
                   count(*) FILTER (WHERE member) AS member_sessions,
                   round(count(*) FILTER (WHERE member) * 1.0 / count(DISTINCT u.session), 1) AS members_per_session,
                   count(DISTINCT u.symbol) FILTER (WHERE member) AS distinct_members,
                   round(count(*) FILTER (WHERE member AND NOT e.active_today) * 1.0 / nullif(count(*) FILTER (WHERE member), 0), 4) AS share_not_active_today,
                   round(count(*) FILTER (WHERE member AND e.ended_early) * 1.0 / nullif(count(*) FILTER (WHERE member), 0), 4) AS share_ended_early,
                   count(DISTINCT u.symbol) FILTER (WHERE member AND e.ended_early) AS distinct_members_ended_early
            FROM read_parquet('{p["uni"]}') u JOIN ended e USING (symbol)
            WHERE u.in_study GROUP BY 1 ORDER BY 1""",
        ),
        "members_by_tier": _rows(
            con,
            f"SELECT liquidity_tier, count(*) AS member_sessions FROM read_parquet('{p['uni']}') WHERE in_study AND member GROUP BY 1 ORDER BY 2 DESC",
        ),
        "segments": _one(
            con,
            f"SELECT count(DISTINCT symbol) AS symbols, count(DISTINCT (symbol, segment)) AS segments, count(DISTINCT symbol) FILTER (WHERE segment > 0) AS symbols_with_breaks FROM read_parquet('{p['uni']}')",
        ),
    }
    out["shocks"] = {
        "by_year_sign": _rows(
            con,
            f"SELECT year, sign, count(*) AS n, count(DISTINCT symbol) AS symbols FROM read_parquet('{p['shocks']}') GROUP BY 1,2 ORDER BY 1,2",
        ),
        "by_half_sign": _rows(
            con,
            f"SELECT half, sign, count(*) AS n FROM read_parquet('{p['shocks']}') GROUP BY 1,2 ORDER BY 1,2",
        ),
        "by_tier_sign": _rows(
            con,
            f"SELECT liquidity_tier, sign, count(*) AS n FROM read_parquet('{p['shocks']}') GROUP BY 1,2 ORDER BY 1,2",
        ),
        "share_from_ended_early_by_year": _rows(
            con,
            f"""
            SELECT s.year, round(count(*) FILTER (WHERE e.ended_early) * 1.0 / count(*), 4) AS share_ended_early,
                   round(count(*) FILTER (WHERE NOT e.active_today) * 1.0 / count(*), 4) AS share_not_active_today
            FROM read_parquet('{p["shocks"]}') s JOIN ended e USING (symbol) GROUP BY 1 ORDER BY 1""",
        ),
        "ret_atr_quantiles": _one(
            con,
            f"SELECT quantile_cont(abs(ret_atr), 0.5) AS p50, quantile_cont(abs(ret_atr), 0.9) AS p90, quantile_cont(abs(ret_cc), 0.5) AS ret_p50, quantile_cont(abs(ret_cc), 0.9) AS ret_p90 FROM read_parquet('{p['shocks']}')",
        ),
    }
    if have["news"]:
        out["news"] = {
            "by_year": _rows(
                con,
                f"""
                SELECT year(created_at) AS year, count(*) AS items,
                       count(*) FILTER (WHERE n_symbols > 0) AS with_symbols,
                       count(*) FILTER (WHERE n_symbols BETWEEN 1 AND {C.INFO_NEWS_MAX_SYMBOLS}) AS specific,
                       round(count(*) FILTER (WHERE updated_at > created_at) * 1.0 / count(*), 4) AS edited_share,
                       round(count(*) FILTER (WHERE updated_at > created_at + INTERVAL 1 DAY) * 1.0 / count(*), 4) AS edited_after_1d_share,
                       quantile_cont(epoch(updated_at - created_at), 0.5) FILTER (WHERE updated_at > created_at) AS edit_lag_p50_s,
                       quantile_cont(epoch(updated_at - created_at), 0.9) FILTER (WHERE updated_at > created_at) AS edit_lag_p90_s,
                       count(DISTINCT source) AS sources
                FROM read_parquet('{news}') GROUP BY 1 ORDER BY 1""",
            ),
            "member_coverage_by_year": _rows(
                con,
                f"""
                WITH m AS (SELECT DISTINCT year(session) AS year, symbol FROM read_parquet('{p["uni"]}') WHERE in_study AND member),
                     t AS (SELECT DISTINCT year(created_at) AS year, unnest(symbols) AS symbol FROM read_parquet('{news}') WHERE n_symbols <= {C.INFO_NEWS_MAX_SYMBOLS})
                SELECT m.year, count(*) AS members, count(t.symbol) AS members_with_specific_news,
                       round(count(t.symbol) * 1.0 / count(*), 4) AS share
                FROM m LEFT JOIN t USING (year, symbol) GROUP BY 1 ORDER BY 1""",
            ),
        }
    if have["cik"]:
        out["cik_mapping"] = {
            "eligible_by_method": _rows(
                con,
                f"SELECT m.method, count(*) AS symbols FROM read_parquet('{p['cik']}') m JOIN read_parquet('{p['cand']}') c USING (symbol) WHERE c.eligible GROUP BY 1 ORDER BY 2 DESC",
            ),
            "member_sessions_mapped_by_year": _rows(
                con,
                f"""
                SELECT year(u.session) AS year,
                       round(count(*) FILTER (WHERE m.cik IS NOT NULL) * 1.0 / count(*), 4) AS mapped_share,
                       round(count(*) FILTER (WHERE m.method = 'name_exact') * 1.0 / count(*), 4) AS by_name_share
                FROM read_parquet('{p["uni"]}') u LEFT JOIN read_parquet('{p["cik"]}') m USING (symbol)
                WHERE u.in_study AND u.member GROUP BY 1 ORDER BY 1""",
            ),
        }
    if have["index"]:
        out["filings"] = {
            "fetch": _one(
                con,
                f"SELECT count(*) AS ciks, count(*) FILTER (WHERE found) AS found, sum(filings) AS filings FROM read_parquet('{p['fetch']}')",
            ),
            "eight_k_by_year": _rows(
                con,
                f"""
                SELECT year(filing_date) AS year, count(*) AS eight_k,
                       count(*) FILTER (WHERE regexp_matches(items, '(^|,)2\\.02(,|$)')) AS with_2_02,
                       round(count(*) FILTER (WHERE (hour(acceptance_at AT TIME ZONE 'America/New_York') * 60 + minute(acceptance_at AT TIME ZONE 'America/New_York')) NOT BETWEEN 570 AND 960) * 1.0 / count(*), 4) AS accepted_outside_rth_share
                FROM read_parquet('{p["index"]}') WHERE form IN ('8-K','8-K/A') GROUP BY 1 ORDER BY 1""",
            ),
        }
    if have["cls"]:
        out["classification"] = {
            "by_half_sign": _rows(
                con,
                f"""
                SELECT half, sign, count(*) AS n,
                       count(*) FILTER (WHERE info) AS info, round(count(*) FILTER (WHERE info) * 1.0 / count(*), 4) AS info_share,
                       count(*) FILTER (WHERE info_8k) AS info_8k, count(*) FILTER (WHERE info_news) AS info_news,
                       count(*) FILTER (WHERE earnings_8k) AS earnings,
                       count(*) FILTER (WHERE cik IS NULL) AS no_cik,
                       count(*) FILTER (WHERE n_news_edited_after_cutoff > 0) AS any_news_edited_after_cutoff
                FROM read_parquet('{p["cls"]}') GROUP BY 1,2 ORDER BY 1,2""",
            ),
            "by_year_sign": _rows(
                con,
                f"SELECT year, sign, count(*) AS n, count(*) FILTER (WHERE info) AS info, count(*) FILTER (WHERE info_8k) AS info_8k, count(*) FILTER (WHERE info_news) AS info_news FROM read_parquet('{p['cls']}') GROUP BY 1,2 ORDER BY 1,2",
            ),
            "by_tier": _rows(
                con,
                f"SELECT liquidity_tier, count(*) AS n, round(count(*) FILTER (WHERE info) * 1.0 / count(*), 4) AS info_share FROM read_parquet('{p['cls']}') GROUP BY 1 ORDER BY 2 DESC",
            ),
        }
    con.close()
    return out


def _table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "_none_\n"
    cols = list(rows[0])
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        lines.append("| " + " | ".join("" if r[c] is None else str(r[c]) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def render(rep: dict[str, Any]) -> str:
    s = [
        f"# {C.NAME} phase 1a coverage report\n",
        f"Protocol sha256 `{rep['protocol_sha256']}`. {rep['no_outcome_statement']}\n",
    ]
    s.append(f"Sessions: {rep['sessions']}\n")
    s.append(
        "## Symbols\n"
        + f"{rep['symbols']['candidates']} ineligible: {rep['symbols']['ineligible_reasons']}\n\n"
        + _table(rep["symbols"]["by_source_set"])
    )
    s.append(
        "## Bars\n"
        + f"{ {k: v for k, v in rep['bars'].items() if not isinstance(v, list)} }\n\n"
        + _table(rep["bars"]["eligible_symbols_with_bars_by_source_set"])
    )
    s.append(
        "## Universe\n"
        + _table(rep["universe"]["by_year"])
        + "\n"
        + _table(rep["universe"]["members_by_tier"])
        + f"\nSegments: {rep['universe']['segments']}\n"
    )
    s.append(
        "## Shocks (counts only)\n"
        + _table(rep["shocks"]["by_year_sign"])
        + "\n"
        + _table(rep["shocks"]["by_half_sign"])
        + "\n"
        + _table(rep["shocks"]["by_tier_sign"])
        + "\n"
        + _table(rep["shocks"]["share_from_ended_early_by_year"])
        + f"\nSize quantiles: {rep['shocks']['ret_atr_quantiles']}\n"
    )
    for key, title in (
        ("news", "News"),
        ("cik_mapping", "CIK mapping"),
        ("filings", "Filings"),
        ("classification", "Classification"),
    ):
        if key in rep:
            s.append(f"## {title}\n")
            for sub, val in rep[key].items():
                s.append(f"### {sub}\n" + (_table(val) if isinstance(val, list) else f"{val}\n"))
    return "\n".join(s)
