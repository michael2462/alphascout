"""Phase 1b outcomes: forward returns, costs and the predeclared statistics.

Gate: nothing here runs unless `protocol/freeze_1b.json` exists in the store and records the
same protocol hash and code hash as the running code. The freeze itself refuses to run once an
outcome file exists. Trades are long only; negative shocks are carried through the same
arithmetic and tabulated, never counted as trades.
"""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final

import numpy as np
import pyarrow as pa

from app.shock import config as C
from app.shock import costs
from app.shock import protocol1b as P
from app.shock.store import ShockStore

FREEZE_REL: Final = "protocol/freeze_1b.json"
TRADES_REL: Final = "outcomes/trades.parquet"
CHUNK: Final = 2_000
TIERS: Final = tuple(name for name, _, _ in C.LIQUIDITY_TIERS)


class FreezeError(RuntimeError):
    pass


# -- freeze -----------------------------------------------------------------------------------


def freeze(store: ShockStore, doc: Path | None = None) -> dict[str, Any]:
    if store.exists(FREEZE_REL):
        raise FreezeError("already frozen")
    if any(store.root.glob("outcomes/*")):
        raise FreezeError("outcome files exist; the freeze must precede them")
    payload = {
        "protocol": P.protocol(),
        "protocol_sha256": P.protocol_hash(),
        "code_sha256": P.code_hash(),
        "doc_sha256": hashlib.sha256(doc.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        if doc
        else None,
        "frozen_at": datetime.now(UTC).isoformat(),
        "store_files": len(store.manifest()["files"]),
        "store_mismatches": store.verify(),
    }
    store.write_json(FREEZE_REL, payload)
    store.set_meta("protocol_1b_sha256", payload["protocol_sha256"])
    store.set_meta("code_1b_sha256", payload["code_sha256"])
    return payload


def check_frozen(store: ShockStore) -> dict[str, Any]:
    if not store.exists(FREEZE_REL):
        raise FreezeError("protocol/freeze_1b.json is missing: freeze before computing outcomes")
    fz: dict[str, Any] = json.loads(store.path(FREEZE_REL).read_text(encoding="utf-8"))
    if fz["protocol_sha256"] != P.protocol_hash():
        raise FreezeError("the protocol changed after the freeze")
    if fz["code_sha256"] != P.code_hash():
        raise FreezeError("the code of app/shock changed after the freeze")
    return fz


# -- trades -----------------------------------------------------------------------------------


def build_trades(store: ShockStore, sessions: Sequence[date], rel: str = TRADES_REL) -> None:
    if store.exists(rel):
        return
    check_frozen(store)
    h_max = max(P.HORIZONS)
    study = [s for s in sessions if C.STUDY_START <= s <= C.STUDY_END]
    last_ok = study[-(h_max + 1)]
    con = store.connect()
    daily = store.path("bars/daily.parquet").as_posix()
    uni = store.path("universe/daily_universe.parquet").as_posix()
    cls = store.path("events/shocks_classified_2.parquet").as_posix()
    picks = ", ".join(
        f"max(CASE WHEN q.k = ev.k + {h} THEN q.close END) AS close_{h}, "
        f"max(CASE WHEN q.k = ev.k + {h} THEN q.session END) AS session_{h}"
        for h in P.HORIZONS
    )
    tbl = con.execute(
        f"""
        WITH seq AS (
            SELECT u.symbol, u.session, u.segment, b.open, b.close,
                   row_number() OVER (PARTITION BY u.symbol, u.segment ORDER BY u.session) AS k
            FROM read_parquet('{uni}') u
            JOIN read_parquet('{daily}') b USING (symbol, session)
            WHERE b.adj = 'split'
        ),
        ev AS (
            SELECT c.*, q.k FROM read_parquet('{cls}') c JOIN seq q USING (symbol, session)
        ),
        fwd AS (
            SELECT ev.symbol, ev.session,
                max(CASE WHEN q.k = ev.k + 1 THEN q.open END) AS open_1,
                {picks},
                count(*) AS n_fwd
            FROM ev JOIN seq q
              ON q.symbol = ev.symbol AND q.segment = ev.segment
             AND q.k BETWEEN ev.k + 1 AND ev.k + {h_max}
            GROUP BY 1, 2
        )
        SELECT ev.* EXCLUDE (k), fwd.* EXCLUDE (symbol, session)
        FROM ev LEFT JOIN fwd USING (symbol, session)
        ORDER BY ev.session, ev.symbol
        """
    ).to_arrow_table()
    con.close()
    rows = tbl.to_pylist()
    for r in rows:
        tier_bps = P.SPREAD_BPS_BY_TIER[r["liquidity_tier"]]
        cost_in = tier_bps / 2 / 1e4 + P.SLIPPAGE_BPS / 1e4
        r["spread_bps"] = tier_bps
        r["cost_to_risk"] = (tier_bps / 1e4) / r["atr_pct"] if r["atr_pct"] else None
        non_common = bool(r.get("non_common_ftd"))
        ok = (
            not non_common
            and r["session"] <= last_ok
            and (r.get("n_fwd") or 0) == h_max
            and r.get("open_1") is not None
            and r["open_1"] > 0
            and all(r.get(f"close_{h}") is not None for h in P.HORIZONS)
        )
        r["tradable"] = bool(ok)
        r["exclusion"] = (
            None
            if ok
            else "non_common_ftd"
            if non_common
            else "after_last_full_window"
            if r["session"] > last_ok
            else "missing_forward_bar"
            if (r.get("n_fwd") or 0) < h_max or any(r.get(f"close_{h}") is None for h in P.HORIZONS)
            else "entry_open_not_positive"
        )
        entry = r["open_1"] * (1 + cost_in) if ok else None
        r["entry_fill"] = entry
        for h in P.HORIZONS:
            if not ok:
                r[f"gross_r_{h}"] = r[f"net_r_{h}"] = r[f"fee_frac_{h}"] = None
                continue
            exit_fill = r[f"close_{h}"] * (1 - cost_in)
            fee = costs.sell_fee_fraction(r[f"session_{h}"], exit_fill, P.NOTIONAL_USD)
            r[f"gross_r_{h}"] = r[f"close_{h}"] / r["open_1"] - 1
            r[f"fee_frac_{h}"] = fee
            r[f"net_r_{h}"] = exit_fill / entry - 1 - fee if entry else None
    store.write_table(rel, pa.Table.from_pylist(rows), rule="protocol1b", frozen=True)


# -- statistics -------------------------------------------------------------------------------


def _draws(rng: np.random.Generator, n_s: int, draws: int) -> Any:
    done = 0
    while done < draws:
        k = min(CHUNK, draws - done)
        yield rng.multinomial(n_s, np.full(n_s, 1 / n_s), size=k).astype(float)
        done += k


def _summary(point: float, d: np.ndarray, extra: dict[str, Any]) -> dict[str, Any]:
    lo, hi = np.percentile(d, [2.5, 97.5])
    return {
        **extra,
        "point": round(float(point), 6),
        "ci95": [round(float(lo), 6), round(float(hi), 6)],
        "p_one_sided": round(float(np.mean(d <= 0.0)), 5),
        "draws": len(d),
    }


def block_mean(r: np.ndarray, sess: np.ndarray, mask: np.ndarray, seed: int) -> dict[str, Any]:
    """Mean of r[mask] with a session-block bootstrap (one-sided p for mean > 0)."""
    n_s = int(sess.max()) + 1
    s = np.bincount(sess[mask], weights=r[mask], minlength=n_s)
    n = np.bincount(sess[mask], minlength=n_s).astype(float)
    tot = n.sum()
    if tot == 0:
        return {"n": 0}
    rng = np.random.default_rng(seed)
    d = np.concatenate(
        [(w @ s) / np.maximum(w @ n, 1e-9) for w in _draws(rng, n_s, P.BOOTSTRAP_DRAWS)]
    )
    return _summary(s.sum() / tot, d, {"n": int(tot)})


def block_diff(
    r: np.ndarray, sess: np.ndarray, a: np.ndarray, b: np.ndarray, seed: int
) -> dict[str, Any]:
    """mean(r[a]) - mean(r[b]), unmatched, session-block bootstrap."""
    n_s = int(sess.max()) + 1
    sa = np.bincount(sess[a], weights=r[a], minlength=n_s)
    na = np.bincount(sess[a], minlength=n_s).astype(float)
    sb = np.bincount(sess[b], weights=r[b], minlength=n_s)
    nb = np.bincount(sess[b], minlength=n_s).astype(float)
    if na.sum() == 0 or nb.sum() == 0:
        return {"n_a": int(na.sum()), "n_b": int(nb.sum())}
    rng = np.random.default_rng(seed)
    d = np.concatenate(
        [
            (w @ sa) / np.maximum(w @ na, 1e-9) - (w @ sb) / np.maximum(w @ nb, 1e-9)
            for w in _draws(rng, n_s, P.BOOTSTRAP_DRAWS)
        ]
    )
    point = sa.sum() / na.sum() - sb.sum() / nb.sum()
    return _summary(
        point,
        d,
        {
            "n_a": int(na.sum()),
            "n_b": int(nb.sum()),
            "mean_a": round(float(sa.sum() / na.sum()), 6),
            "mean_b": round(float(sb.sum() / nb.sum()), 6),
        },
    )


def matched_diff(
    r: np.ndarray,
    sess: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    strata: np.ndarray,
    seed: int,
) -> dict[str, Any]:
    """Stratified (ATT-weighted) difference a - b with a session-block bootstrap: within each
    stratum the difference of means, combined with weights equal to the number of a-events in
    the stratum; strata lacking either arm in a draw are dropped from that draw."""
    n_s, n_k = int(sess.max()) + 1, int(strata.max()) + 1
    idx = sess * n_k + strata

    def agg(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        sums = np.bincount(idx[mask], weights=r[mask], minlength=n_s * n_k).reshape(n_s, n_k)
        cnts = np.bincount(idx[mask], minlength=n_s * n_k).reshape(n_s, n_k).astype(float)
        return sums, cnts

    sa, na = agg(a)
    sb, nb = agg(b)
    if na.sum() == 0 or nb.sum() == 0:
        return {"n_a": int(na.sum()), "n_b": int(nb.sum())}

    def stat(w: np.ndarray) -> np.ndarray:
        wa, wn_a, wb, wn_b = w @ sa, w @ na, w @ sb, w @ nb
        valid = (wn_a > 0) & (wn_b > 0)
        diff_k = np.where(valid, wa / np.maximum(wn_a, 1e-9) - wb / np.maximum(wn_b, 1e-9), 0.0)
        wk = np.where(valid, wn_a, 0.0)
        out: np.ndarray = (diff_k * wk).sum(axis=1) / np.maximum(wk.sum(axis=1), 1e-9)
        return out

    ones = np.ones((1, n_s))
    point = float(stat(ones)[0])
    valid0 = (na.sum(axis=0) > 0) & (nb.sum(axis=0) > 0)
    rng = np.random.default_rng(seed)
    d = np.concatenate([stat(w) for w in _draws(rng, n_s, P.BOOTSTRAP_DRAWS)])
    return _summary(
        point,
        d,
        {
            "n_a": int(na.sum()),
            "n_b": int(nb.sum()),
            "n_a_in_matched_strata": int(na.sum(axis=0)[valid0].sum()),
            "strata_used": int(valid0.sum()),
            "strata_total": int(n_k),
        },
    )


def holm(p: dict[str, float]) -> dict[str, float]:
    items = sorted(p.items(), key=lambda kv: kv[1])
    out: dict[str, float] = {}
    running = 0.0
    for i, (k, v) in enumerate(items):
        running = max(running, min(1.0, (len(items) - i) * v))
        out[k] = round(running, 5)
    return out


def verdict(per_half: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """`per_half[half][str(h)]` holds `p_holm` and `info_mean_net`."""
    s, c = per_half["screening"], per_half["confirmation"]
    both = [
        h
        for h in P.HORIZONS
        if s[str(h)]["p_holm"] < P.ALPHA
        and c[str(h)]["p_holm"] < P.ALPHA
        and s[str(h)]["info_mean_net"] > 0
        and c[str(h)]["info_mean_net"] > 0
    ]
    screen_any = any(s[str(h)]["p_holm"] < P.ALPHA for h in P.HORIZONS)
    confirm_any = any(c[str(h)]["p_holm"] < P.ALPHA for h in P.HORIZONS)
    return {
        "horizons_supported": both,
        "verdict": "supported"
        if both
        else "screen_only"
        if screen_any
        else "confirm_only"
        if confirm_any
        else "not_supported",
    }


# -- analysis ---------------------------------------------------------------------------------


def _arm_stats(r: np.ndarray, g: np.ndarray, mask: np.ndarray) -> dict[str, Any]:
    if not mask.any():
        return {"n": 0}
    x, y = r[mask], g[mask]
    return {
        "n": int(mask.sum()),
        "mean_net": round(float(x.mean()), 6),
        "mean_gross": round(float(y.mean()), 6),
        "median_net": round(float(np.median(x)), 6),
        "sd_net": round(float(x.std(ddof=1)), 6) if len(x) > 1 else None,
        "share_positive_net": round(float((x > 0).mean()), 4),
        "mean_cost": round(float((y - x).mean()), 6),
    }


def _deciles(x: np.ndarray, fit_mask: np.ndarray) -> np.ndarray:
    edges = np.quantile(x[fit_mask], np.linspace(0, 1, P.SIZE_DECILES + 1)[1:-1])
    return np.searchsorted(edges, x, side="right")


def analyse(store: ShockStore) -> dict[str, Any]:
    fz = check_frozen(store)
    t = store.read_table(TRADES_REL).to_pandas()
    out: dict[str, Any] = {
        "protocol_sha256": fz["protocol_sha256"],
        "code_sha256": fz["code_sha256"],
        "events_total": len(t),
        "exclusions": {
            str(k): int(v) for k, v in t["exclusion"].value_counts(dropna=False).items()
        },
        "halves": {},
        "negative_shocks_tabulated": {},
    }
    pos = t[(t["sign"] == 1) & t["tradable"]]
    per_half_verdict: dict[str, dict[str, Any]] = {}
    for half in ("screening", "confirmation"):
        d = pos[pos["half"] == half]
        days = sorted(d["session"].unique())
        sess = np.array([days.index(s) for s in d["session"]])
        cls = d["info_class"].to_numpy()
        info, noinfo, unknown = cls == "INFO", cls == "NO_INFO", cls == "UNKNOWN"
        tier = np.array([TIERS.index(x) for x in d["liquidity_tier"]])
        dec = _deciles(d["ret_atr"].to_numpy(dtype=float), info | noinfo)
        strata = dec * len(TIERS) + tier
        earn = d["earnings_info"].to_numpy(dtype=bool)
        ctr = d["cost_to_risk"].to_numpy(dtype=float)
        ctr_edges = np.quantile(ctr[info | noinfo], [1 / 3, 2 / 3])
        ctr_bin = np.searchsorted(ctr_edges, ctr, side="right")
        hv: dict[str, Any] = {
            "sessions": len(days),
            "events": len(d),
            "classes": {k: int((cls == k).sum()) for k in P.CLASSES},
            "horizons": {},
        }
        per_half_verdict[half] = {}
        p_net: dict[str, float] = {}
        for h in P.HORIZONS:
            r = d[f"net_r_{h}"].to_numpy(dtype=float)
            g = d[f"gross_r_{h}"].to_numpy(dtype=float)
            seed = P.SEED + h
            res: dict[str, Any] = {
                "arms": {k: _arm_stats(r, g, cls == k) for k in P.CLASSES},
                "primary_matched_net": matched_diff(r, sess, info, noinfo, strata, seed),
                "primary_matched_gross": matched_diff(g, sess, info, noinfo, strata, seed),
                "unmatched_net": block_diff(r, sess, info, noinfo, seed),
                "info_vs_zero_net": block_mean(r, sess, info, seed),
                "info_vs_zero_gross": block_mean(g, sess, info, seed),
                "noinfo_vs_zero_net": block_mean(r, sess, noinfo, seed),
                "unknown_vs_zero_net": block_mean(r, sess, unknown, seed),
                "earnings_vs_other_info_net": block_diff(r, sess, info & earn, info & ~earn, seed),
                "cost_to_risk_terciles_net": {
                    str(b): {
                        "edges": [round(float(e), 4) for e in ctr_edges],
                        **block_diff(r, sess, info & (ctr_bin == b), noinfo & (ctr_bin == b), seed),
                    }
                    for b in range(3)
                },
                "sensitivity": {},
            }
            for name, col in (
                ("classification_1a", "info_class_1a"),
                ("novelty_0.3", "info_class_low"),
                ("novelty_0.7", "info_class_high"),
            ):
                c2 = d[col].to_numpy()
                a2, b2 = c2 == "INFO", c2 == "NO_INFO"
                dec2 = _deciles(d["ret_atr"].to_numpy(dtype=float), a2 | b2)
                res["sensitivity"][name] = {
                    "n_info": int(a2.sum()),
                    "n_noinfo": int(b2.sum()),
                    "matched_net": matched_diff(r, sess, a2, b2, dec2 * len(TIERS) + tier, seed),
                }
            hv["horizons"][str(h)] = res
            p_net[str(h)] = res["primary_matched_net"].get("p_one_sided", 1.0)
        adj = holm(p_net)
        for h in P.HORIZONS:
            hv["horizons"][str(h)]["p_holm_primary_net"] = adj[str(h)]
            per_half_verdict[half][str(h)] = {
                "p_holm": adj[str(h)],
                "info_mean_net": hv["horizons"][str(h)]["arms"]["INFO"].get("mean_net", 0.0),
            }
        hv["holm_primary_net"] = adj
        out["halves"][half] = hv
    out["verdict"] = {**verdict(per_half_verdict), "inputs": per_half_verdict}
    neg = t[(t["sign"] == -1) & t["tradable"]]
    for half in ("screening", "confirmation"):
        d = neg[neg["half"] == half]
        out["negative_shocks_tabulated"][half] = {
            k: {
                "n": int((d["info_class"] == k).sum()),
                **{
                    f"mean_gross_r_{h}": round(
                        float(d.loc[d["info_class"] == k, f"gross_r_{h}"].mean()), 6
                    )
                    for h in P.HORIZONS
                    if (d["info_class"] == k).any()
                },
            }
            for k in P.CLASSES
        }
    return out


# -- report -----------------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.3f}%"


def render(res: dict[str, Any]) -> str:
    s = [
        "# shock-test-v1 phase 1b results\n",
        f"Protocol sha256 `{res['protocol_sha256']}`; code sha256 `{res['code_sha256']}`.\n",
        f"Events in the table: {res['events_total']}; exclusions: {res['exclusions']}.\n",
        f"**Verdict: `{res['verdict']['verdict']}`** "
        f"(horizons passing both halves: {res['verdict']['horizons_supported']}).\n",
    ]
    for half, hv in res["halves"].items():
        s.append(f"\n## {half}: {hv['events']} positive shocks, {hv['sessions']} sessions\n")
        s.append(f"Classes: {hv['classes']}\n")
        s.append("\n| H | arm | n | gross mean | net mean | share net > 0 | mean cost |")
        s.append("|---|---|---|---|---|---|---|")
        for h, r in hv["horizons"].items():
            for arm, a in r["arms"].items():
                if a.get("n"):
                    s.append(
                        f"| {h} | {arm} | {a['n']} | {_pct(a['mean_gross'])} | "
                        f"{_pct(a['mean_net'])} | {a['share_positive_net']:.3f} | "
                        f"{_pct(a['mean_cost'])} |"
                    )
        s.append("\n| H | INFO - NO_INFO net (matched) | 95% CI | p | Holm p | INFO vs 0 net | p |")
        s.append("|---|---|---|---|---|---|---|")
        for h, r in hv["horizons"].items():
            m, z = r["primary_matched_net"], r["info_vs_zero_net"]
            s.append(
                f"| {h} | {_pct(m.get('point'))} | {[_pct(c) for c in m.get('ci95', [])]} | "
                f"{m.get('p_one_sided')} | {r['p_holm_primary_net']} | {_pct(z.get('point'))} | "
                f"{z.get('p_one_sided')} |"
            )
        s.append(
            "\n| H | gross matched diff | earnings - other INFO (net) "
            "| sens 1a | sens 0.3 | sens 0.7 |"
        )
        s.append("|---|---|---|---|---|---|")
        for h, r in hv["horizons"].items():
            sn = r["sensitivity"]
            s.append(
                f"| {h} | {_pct(r['primary_matched_gross'].get('point'))} | "
                f"{_pct(r['earnings_vs_other_info_net'].get('point'))} "
                f"(p {r['earnings_vs_other_info_net'].get('p_one_sided')}) | "
                + " | ".join(
                    f"{_pct(sn[k]['matched_net'].get('point'))} "
                    f"(p {sn[k]['matched_net'].get('p_one_sided')})"
                    for k in ("classification_1a", "novelty_0.3", "novelty_0.7")
                )
                + " |"
            )
    s.append("\n## Negative shocks (tabulated, never executed; gross next-session returns)\n")
    s.append(f"{json.dumps(res['negative_shocks_tabulated'], indent=1)}\n")
    return "\n".join(s) + "\n"
