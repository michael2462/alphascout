"""News evidence per shock with the `features-v1` novelty rule (phase 1b, step 3).

For every shock (both signs) and its information window (previous session 16:00 ET, session
16:00 ET]:

- specific items: Benzinga items created in the window that tag at most
  `NEWS_SPECIFIC_MAX_SYMBOLS` symbols; those edited after the cutoff are counted as
  unverifiable (the version visible at the cutoff is unknown) and never used as evidence;
- novelty: for each verifiable specific item, the maximum TF-IDF cosine of its headline against
  the symbol's prior headlines (items tagging fewer than `NOVELTY_PRIOR_MAX_SYMBOLS` symbols,
  created in the `NOVELTY_PRIOR_DAYS` before the window, not edited after the cutoff); the
  item is novel when that similarity is below `NOVELTY_NEW_BELOW`;
- coverage: whether Benzinga tagged the symbol at all (at most `NEWS_COVERAGE_MAX_SYMBOLS`
  symbols) in the `NEWS_COVERAGE_DAYS` before the cutoff.

Nothing created or edited after the cutoff is read; `max_source_ts` records the latest instant
used and the writer refuses a row where it exceeds the cutoff.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import pyarrow as pa

from app.features.compute import cosine_tfidf
from app.shock import events
from app.shock import protocol1b as P
from app.shock.store import ShockStore

SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("session", pa.date32()),
        ("n_specific", pa.int32()),
        ("n_specific_unverifiable", pa.int32()),
        ("n_prior_headlines", pa.int32()),
        ("min_novelty_sim", pa.float64()),
        ("n_novel", pa.int32()),
        ("n_novel_low", pa.int32()),
        ("n_novel_high", pa.int32()),
        ("news_covered", pa.bool_()),
        ("n_items_coverage_window", pa.int32()),
        ("first_specific_at", pa.timestamp("us", tz="UTC")),
        ("max_source_ts", pa.timestamp("us", tz="UTC")),
    ]
)

Item = tuple[datetime, datetime, int, str]  # created_at, updated_at, n_symbols, headline


def evidence(items: Sequence[Item], win_start: datetime, win_end: datetime) -> dict[str, Any]:
    """Pure: `items` sorted by created_at, any range; only what was visible by `win_end`."""
    lo_prior = win_end - timedelta(days=P.NOVELTY_PRIOR_DAYS)
    lo_cov = win_end - timedelta(days=P.NEWS_COVERAGE_DAYS)
    fresh: list[Item] = []
    prior: list[str] = []
    unverifiable = 0
    covered = 0
    max_ts: datetime | None = None
    for it in items:
        created, updated, n_sym, headline = it
        if created > win_end:
            break
        if updated > win_end:
            if win_start < created and n_sym <= P.NEWS_SPECIFIC_MAX_SYMBOLS:
                unverifiable += 1
            continue  # edited after the cutoff: unknown version, never evidence
        max_ts = updated if max_ts is None or updated > max_ts else max_ts
        if created >= lo_cov and n_sym <= P.NEWS_COVERAGE_MAX_SYMBOLS:
            covered += 1
        if win_start < created:
            if n_sym <= P.NEWS_SPECIFIC_MAX_SYMBOLS:
                fresh.append(it)
        elif lo_prior <= created and n_sym < P.NOVELTY_PRIOR_MAX_SYMBOLS:
            prior.append(headline)
    sims = [cosine_tfidf(f[3], prior) for f in fresh]
    low, mid, high = P.NOVELTY_SENSITIVITY[0], P.NOVELTY_NEW_BELOW, P.NOVELTY_SENSITIVITY[1]
    return {
        "n_specific": len(fresh),
        "n_specific_unverifiable": unverifiable,
        "n_prior_headlines": len(prior),
        "min_novelty_sim": min(sims) if sims else None,
        "n_novel": sum(1 for s in sims if s < mid),
        "n_novel_low": sum(1 for s in sims if s < low),
        "n_novel_high": sum(1 for s in sims if s < high),
        "news_covered": covered > 0,
        "n_items_coverage_window": covered,
        "first_specific_at": fresh[0][0] if fresh else None,
        "max_source_ts": max_ts,
    }


def build_by_symbol(store: ShockStore, rel: str = "news/by_symbol.parquet") -> None:
    """News exploded to one row per (symbol, item) for symbols that have a shock, items tagging
    at most `NEWS_COVERAGE_MAX_SYMBOLS` symbols, sorted by symbol then created_at."""
    if store.exists(rel):
        return
    con = store.connect()
    news = (store.root / "news" / "*.parquet").as_posix()
    shocks = store.path("events/shocks.parquet").as_posix()
    out = store.path(rel)
    tmp = out.with_suffix(".parquet.tmp")
    con.execute(
        f"""
        COPY (
        SELECT n.symbol, n.id, n.created_at, n.updated_at, n.n_symbols, n.headline
        FROM (SELECT id, created_at, updated_at, n_symbols, headline, unnest(symbols) AS symbol
              FROM read_parquet('{news}') WHERE n_symbols <= {P.NEWS_COVERAGE_MAX_SYMBOLS}) n
        WHERE n.symbol IN (SELECT DISTINCT symbol FROM read_parquet('{shocks}'))
        ORDER BY n.symbol, n.created_at, n.id
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 50000)
        """
    )
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()
    con.close()
    tmp.replace(out)
    store._record(rel, out, int(n[0]) if n else None, {"rule": "protocol1b.protocol()"})


def build(
    store: ShockStore,
    sessions: Sequence[date],
    rel: str = "events/news_evidence.parquet",
    log: Callable[[str], None] = print,
) -> None:
    if store.exists(rel):
        return
    build_by_symbol(store)
    con = store.connect()
    con.register("win", events.windows(sessions))
    shocks = store.path("events/shocks.parquet").as_posix()
    by_symbol = store.path("news/by_symbol.parquet").as_posix()
    # instants come back naive in UTC (DuckDB needs pytz for tz-aware values); UTC is attached
    todo = [
        (sym, session, ws.replace(tzinfo=UTC), we.replace(tzinfo=UTC))
        for sym, session, ws, we in con.execute(
            f"""SELECT s.symbol, s.session, w.win_start AT TIME ZONE 'UTC',
                       w.win_end AT TIME ZONE 'UTC'
                FROM read_parquet('{shocks}') s JOIN win w USING (session)
                ORDER BY s.symbol, s.session"""
        ).fetchall()
    ]
    rows: list[dict[str, Any]] = []
    current: str | None = None
    items: list[Item] = []
    for i, (sym, session, win_start, win_end) in enumerate(todo, start=1):
        assert win_start is not None, f"first session has no window: {sym} {session}"
        if sym != current:
            current = sym
            items = [
                (c.replace(tzinfo=UTC), u.replace(tzinfo=UTC), int(k), str(h or ""))
                for c, u, k, h in con.execute(
                    f"""SELECT created_at AT TIME ZONE 'UTC', updated_at AT TIME ZONE 'UTC',
                               n_symbols, headline
                        FROM read_parquet('{by_symbol}') WHERE symbol = ?
                        ORDER BY created_at, id""",
                    [sym],
                ).fetchall()
            ]
        ev = evidence(items, win_start, win_end)
        if ev["max_source_ts"] is not None and ev["max_source_ts"] > win_end:
            raise AssertionError(f"look-ahead in news evidence: {sym} {session}")
        rows.append({"symbol": sym, "session": session, **ev})
        if i % 10_000 == 0:
            log(f"novelty: {i}/{len(todo)} shocks")
    con.close()
    store.write_table(rel, pa.Table.from_pylist(rows, schema=SCHEMA), rule="protocol1b")
