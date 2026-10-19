"""Session table for mim-test-v1 (gated: runs only after the freeze, because it carries the
closing prices that are the outcome).

One row per instrument and session: the prior official close, the 09:59 and 15:29 bar closes
(the two signals), the entry bar (15:30, or the first bar to 15:34, flagged), the 15:59 bar
close, the daily close (auction proxy), the early-close flag from the exchange calendar, the
regular-bar count and the prior-session range with its trailing median.
"""

from datetime import date
from typing import Any, Final

import pyarrow as pa

from app.core.calendar import MarketCalendar
from app.mim import protocol as P
from app.shock.store import ShockStore

REL: Final = "sessions/table.parquet"
MIN_REGULAR_BARS: Final = 300
VOL_LOOKBACK: Final = 252
VOL_MIN: Final = 60


def build(store: ShockStore, rel: str = REL) -> None:
    if store.exists(rel):
        return
    con = store.connect()
    minutes = (store.root / "bars" / "minute" / "*.parquet").as_posix()
    daily = store.path("bars/daily.parquet").as_posix()
    lo_e, hi_e = P.ENTRY_WINDOW_MINUTES
    rows = con.execute(
        f"""
        WITH m AS (
            SELECT symbol, open, close,
                   CAST(ts AT TIME ZONE 'America/New_York' AS DATE) AS session,
                   hour(ts AT TIME ZONE 'America/New_York') * 60
                     + minute(ts AT TIME ZONE 'America/New_York') AS hm
            FROM read_parquet('{minutes}')
        ),
        agg AS (
            SELECT symbol, session,
                max(CASE WHEN hm = 599 THEN close END) AS p_0959,
                max(CASE WHEN hm = 929 THEN close END) AS p_1529,
                arg_min(open, hm) FILTER (WHERE hm BETWEEN {lo_e} AND {hi_e}) AS entry_open,
                min(hm) FILTER (WHERE hm BETWEEN {lo_e} AND {hi_e}) AS entry_hm,
                max(CASE WHEN hm = 959 THEN close END) AS p_1559,
                count(*) FILTER (WHERE hm BETWEEN 570 AND 959) AS regular_bars
            FROM m GROUP BY 1, 2
        ),
        d AS (
            SELECT symbol, session, open AS day_open, high, low, close AS auction_close, volume,
                   lag(close) OVER w AS prior_close,
                   lag((high - low) / close) OVER w AS prior_range,
                   quantile_cont((high - low) / close, 0.5) OVER (
                       w ROWS BETWEEN {VOL_LOOKBACK} PRECEDING AND 1 PRECEDING) AS range_median,
                   count(*) OVER (w ROWS BETWEEN {VOL_LOOKBACK} PRECEDING AND 1 PRECEDING)
                       AS range_n
            FROM read_parquet('{daily}') WHERE adj = 'raw'
            WINDOW w AS (PARTITION BY symbol ORDER BY session)
        )
        SELECT d.*, a.p_0959, a.p_1529, a.entry_open, a.entry_hm, a.p_1559,
               coalesce(a.regular_bars, 0) AS regular_bars
        FROM d LEFT JOIN agg a USING (symbol, session)
        ORDER BY symbol, session
        """
    ).to_arrow_table()
    con.close()
    cal = MarketCalendar()
    out: list[dict[str, Any]] = []
    for r in rows.to_pylist():
        s = cal.session(r["session"])
        r["is_trading_day"] = s is not None
        r["early_close"] = bool(s.is_early_close) if s else True
        r["half"] = "screening" if r["session"] <= P.SCREENING_END else "confirmation"
        r["in_study"] = P.START <= r["session"] <= P.END
        r["vol_high"] = (
            r["prior_range"] is not None
            and r["range_median"] is not None
            and (r["range_n"] or 0) >= VOL_MIN
            and r["prior_range"] > r["range_median"]
        )
        pc = r["prior_close"]
        r["sig_gao"] = r["p_0959"] / pc - 1 if pc and r["p_0959"] else None
        r["sig_baltussen"] = r["p_1529"] / pc - 1 if pc and r["p_1529"] else None
        r["entry_late"] = r["entry_hm"] is not None and r["entry_hm"] > lo_e
        if pc and r["day_open"] and abs(r["day_open"] / pc - 1) > 0.2:
            raise AssertionError(f"unadjusted jump {r['symbol']} {r['session']}: check splits")
        r["eligible"] = bool(
            r["in_study"]
            and r["is_trading_day"]
            and not r["early_close"]
            and pc
            and r["entry_open"]
            and r["p_1559"]
            and r["auction_close"]
            and (r["regular_bars"] or 0) >= MIN_REGULAR_BARS
        )
        out.append(r)
    store.write_table(rel, pa.Table.from_pylist(out), rule="mim protocol")


def sessions(store: ShockStore) -> list[date]:
    t = store.read_table(REL)
    return sorted(set(t.column("session").to_pylist()))
