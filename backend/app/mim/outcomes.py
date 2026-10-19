"""mim-test-v1 freeze gate, trades and statistics.

Gate: `protocol/freeze.json` must exist in the store and carry the same protocol hash and code
hash as the running code, else nothing here runs; the freeze refuses once a session table or an
outcome file exists.
"""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import numpy as np
import pyarrow as pa

from app.mim import costs
from app.mim import protocol as P
from app.mim import sessions as S
from app.shock.outcomes import block_mean, holm
from app.shock.store import ShockStore

FREEZE_REL: Final = "protocol/freeze.json"
TRADES_REL: Final = "outcomes/trades.parquet"
HALVES: Final = ("screening", "confirmation")


class FreezeError(RuntimeError):
    pass


# -- freeze -----------------------------------------------------------------------------------


def freeze(store: ShockStore, doc: Path | None = None) -> dict[str, Any]:
    if store.exists(FREEZE_REL):
        raise FreezeError("already frozen")
    if any(store.root.glob("outcomes/*")) or store.exists(S.REL):
        raise FreezeError("outcome-bearing files exist; the freeze must precede them")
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
    store.set_meta("protocol_sha256", payload["protocol_sha256"])
    store.set_meta("code_sha256", payload["code_sha256"])
    return payload


def check_frozen(store: ShockStore) -> dict[str, Any]:
    if not store.exists(FREEZE_REL):
        raise FreezeError("protocol/freeze.json is missing: freeze before any outcome step")
    fz: dict[str, Any] = json.loads(store.path(FREEZE_REL).read_text(encoding="utf-8"))
    if fz["protocol_sha256"] != P.protocol_hash():
        raise FreezeError("the protocol changed after the freeze")
    if fz["code_sha256"] != P.code_hash():
        raise FreezeError("the code of app/mim changed after the freeze")
    return fz


# -- trades -----------------------------------------------------------------------------------


def trade(
    direction: int,
    entry_open: float,
    exit_ref: float,
    exit_is_auction: bool,
    cost: dict[str, float],
    day: Any,
) -> tuple[float, float, float]:
    """(gross, net, fee) for one unit of notional. A long pays the costs on entry and, for a
    market exit, on exit; a short the mirror image. The auction print carries no spread."""
    c_in = (cost["half_spread_bps"] + cost["slippage_bps"]) / 1e4
    c_out = 0.0 if exit_is_auction else c_in
    if direction > 0:
        entry_fill = entry_open * (1 + c_in)
        exit_fill = exit_ref * (1 - c_out)
        fee = costs.sell_fee_fraction(day, exit_fill, P.NOTIONAL_USD)
        gross = exit_ref / entry_open - 1
        net = exit_fill / entry_fill - 1 - fee
    else:
        entry_fill = entry_open * (1 - c_in)
        exit_fill = exit_ref * (1 + c_out)
        fee = costs.sell_fee_fraction(day, entry_fill, P.NOTIONAL_USD)
        gross = 1 - exit_ref / entry_open
        net = 1 - exit_fill / entry_fill - fee
    return gross, net, fee


def build_trades(store: ShockStore, rel: str = TRADES_REL) -> None:
    if store.exists(rel):
        return
    check_frozen(store)
    S.build(store)
    rows = []
    for r in store.read_table(S.REL).to_pylist():
        for sig in P.SIGNALS:
            x = r.get(f"sig_{sig}")
            ok = bool(r["eligible"]) and x is not None
            d = 0 if not ok or x == 0 else (1 if x > 0 else -1)
            t: dict[str, Any] = {
                "symbol": r["symbol"],
                "session": r["session"],
                "half": r["half"],
                "year": r["session"].year,
                "signal": sig,
                "signal_value": x,
                "direction": d,
                "eligible": ok,
                "entry_late": bool(r.get("entry_late")),
                "vol_high": bool(r.get("vol_high")),
                "entry_open": r["entry_open"],
                "p_1559": r["p_1559"],
                "auction_close": r["auction_close"],
                "auction_minus_last_bps": (
                    (r["auction_close"] / r["p_1559"] - 1) * 1e4
                    if r["auction_close"] and r["p_1559"]
                    else None
                ),
                "last_half_hour_return": (
                    r["auction_close"] / r["entry_open"] - 1
                    if r["auction_close"] and r["entry_open"]
                    else None
                ),
            }
            for ex in P.EXITS:
                ref = r["auction_close"] if ex == "moc" else r["p_1559"]
                for cs, cost in P.COST_SETS.items():
                    g = n = f = None
                    if d != 0:
                        g, n, f = trade(d, r["entry_open"], ref, ex == "moc", cost, r["session"])
                    t[f"gross_{ex}"] = g
                    t[f"net_{ex}_{cs}"] = n
                    t[f"fee_{ex}_{cs}"] = f
            for cs in P.COST_SETS:
                m, last = t[f"net_moc_{cs}"], t[f"net_last_{cs}"]
                t[f"net_blend_{cs}"] = (
                    (1 - P.MOC_MISS_PROBABILITY) * m + P.MOC_MISS_PROBABILITY * last
                    if m is not None and last is not None
                    else None
                )
            rows.append(t)
    store.write_table(rel, pa.Table.from_pylist(rows), rule="mim protocol", frozen=True)


# -- statistics -------------------------------------------------------------------------------


def _arm_mask(direction: np.ndarray, arm: str) -> np.ndarray:
    if arm == "long_only":
        return np.asarray(direction > 0)
    if arm == "short_only":
        return np.asarray(direction < 0)
    return np.asarray(direction != 0)


def _ols(x: np.ndarray, y: np.ndarray) -> dict[str, float]:
    if len(x) < 10:
        return {"n": len(x)}
    xc, yc = x - x.mean(), y - y.mean()
    beta = float((xc * yc).sum() / max((xc**2).sum(), 1e-18))
    resid = yc - beta * xc
    r2 = 1 - float((resid**2).sum() / max((yc**2).sum(), 1e-18))
    se = float(np.sqrt((resid**2).sum() / (len(x) - 2) / max((xc**2).sum(), 1e-18)))
    return {"n": len(x), "slope": round(beta, 5), "t": round(beta / se, 3), "r2": round(r2, 5)}


def _oos_r2(x: np.ndarray, y: np.ndarray, slope: float, alpha: float) -> float:
    pred = alpha + slope * x
    return round(1 - float(((y - pred) ** 2).sum() / max(((y - y.mean()) ** 2).sum(), 1e-18)), 5)


def analyse(store: ShockStore) -> dict[str, Any]:
    fz = check_frozen(store)
    t = store.read_table(TRADES_REL).to_pandas()
    out: dict[str, Any] = {
        "protocol_sha256": fz["protocol_sha256"],
        "code_sha256": fz["code_sha256"],
        "rows": len(t),
        "eligible_rows": int(t["eligible"].sum()),
        "entry_late_share": round(float(t.loc[t["eligible"], "entry_late"].mean()), 4),
        "auction_minus_last_bps": {},
        "halves": {},
    }
    e = t[t["eligible"]]
    ab = e["auction_minus_last_bps"].dropna().to_numpy(dtype=float)
    out["auction_minus_last_bps"] = {
        "mean": round(float(ab.mean()), 3),
        "mean_abs": round(float(np.abs(ab).mean()), 3),
        "p50_abs": round(float(np.percentile(np.abs(ab), 50)), 3),
        "p90_abs": round(float(np.percentile(np.abs(ab), 90)), 3),
        "share_abs_over_2bps": round(float((np.abs(ab) > 2).mean()), 4),
    }
    pa_, pe, pc_ = P.PRIMARY["arm"], P.PRIMARY["exit"], P.PRIMARY["costs"]
    primary_col = f"net_{pe}_{pc_}"
    slopes: dict[tuple[str, str], dict[str, float]] = {}
    verdict_inputs: dict[str, dict[str, Any]] = {}
    for half in HALVES:
        h = e[e["half"] == half]
        hv: dict[str, Any] = {"sessions": int(h["session"].nunique()), "tests": {}}
        p_primary: dict[str, float] = {}
        for sym in P.INSTRUMENTS:
            for sig in P.SIGNALS:
                d = h[(h["symbol"] == sym) & (h["signal"] == sig)]
                direction = d["direction"].to_numpy()
                sess = np.arange(len(d))
                key = f"{sym}:{sig}"
                res: dict[str, Any] = {"n_sessions": len(d), "arms": {}}
                for arm in P.ARMS:
                    mask = _arm_mask(direction, arm)
                    a: dict[str, Any] = {"n": int(mask.sum())}
                    if mask.any():
                        for ex in P.EXITS:
                            g = d[f"gross_{ex}"].to_numpy(dtype=float)
                            a[f"gross_{ex}_mean_bps"] = round(float(g[mask].mean()) * 1e4, 3)
                            for cs in P.COST_SETS:
                                col = f"net_{ex}_{cs}"
                                r = d[col].to_numpy(dtype=float)
                                seed = P.SEED + hash((sym, sig, arm, ex, cs)) % 10_000
                                bm = block_mean(r, sess, mask, seed)
                                a[col] = {
                                    "mean_bps": round(float(r[mask].mean()) * 1e4, 3),
                                    "sd_bps": round(float(r[mask].std(ddof=1)) * 1e4, 2)
                                    if mask.sum() > 1
                                    else None,
                                    "share_positive": round(float((r[mask] > 0).mean()), 4),
                                    "ci95_bps": [round(c * 1e4, 3) for c in bm["ci95"]],
                                    "p_one_sided": bm["p_one_sided"],
                                }
                        for cs in P.COST_SETS:
                            r = d[f"net_blend_{cs}"].to_numpy(dtype=float)
                            a[f"net_blend_{cs}_mean_bps"] = round(float(r[mask].mean()) * 1e4, 3)
                    res["arms"][arm] = a
                # research: regression of the last-half-hour return on the signal
                x = d["signal_value"].to_numpy(dtype=float)
                y = d["last_half_hour_return"].to_numpy(dtype=float)
                ols = _ols(x, y)
                res["ols_in_sample"] = ols
                if half == "screening" and "slope" in ols:
                    slopes[(sym, sig)] = {
                        "slope": ols["slope"],
                        "alpha": float(y.mean() - ols["slope"] * x.mean()),
                    }
                elif half == "confirmation" and (sym, sig) in slopes:
                    sl = slopes[(sym, sig)]
                    res["oos_r2_with_screening_slope"] = _oos_r2(x, y, sl["slope"], sl["alpha"])
                # research: volatility subset and by-year, primary column
                mask = _arm_mask(direction, pa_)
                r = d[primary_col].to_numpy(dtype=float)
                vol = d["vol_high"].to_numpy(dtype=bool)
                res["vol_high_primary_mean_bps"] = (
                    round(float(r[mask & vol].mean()) * 1e4, 3) if (mask & vol).any() else None
                )
                res["vol_high_n"] = int((mask & vol).sum())
                res["by_year_primary_mean_bps"] = {
                    str(yr): round(float(r[mask & (d["year"].to_numpy() == yr)].mean()) * 1e4, 3)
                    for yr in sorted(d["year"].unique())
                    if (mask & (d["year"].to_numpy() == yr)).any()
                }
                hv["tests"][key] = res
                prim = res["arms"][pa_]
                p_primary[key] = prim.get(primary_col, {}).get("p_one_sided", 1.0)
        adj = holm(p_primary)
        hv["holm_primary"] = adj
        for key, res in hv["tests"].items():
            res["p_holm_primary"] = adj[key]
            prim = res["arms"][pa_]
            verdict_inputs.setdefault(key, {})[half] = {
                "p_holm": adj[key],
                "net_touch_bps": prim.get(primary_col, {}).get("mean_bps", 0.0),
                "net_baseline_bps": prim.get(f"net_{pe}_baseline", {}).get("mean_bps", 0.0),
                "gross_bps": prim.get(f"gross_{pe}_mean_bps", 0.0),
            }
        out["halves"][half] = hv
    out["verdict"] = verdict(verdict_inputs)
    return out


def verdict(inputs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    supported, screen_any, confirm_any = [], False, False
    gross_floor_fail = True
    for key, v in inputs.items():
        s, c = v.get("screening", {}), v.get("confirmation", {})
        if not s or not c:
            continue
        if s["gross_bps"] >= 5 and c["gross_bps"] >= 5:
            gross_floor_fail = False
        holm_both = s["p_holm"] < P.ALPHA and c["p_holm"] < P.ALPHA
        screen_any |= s["p_holm"] < P.ALPHA
        confirm_any |= c["p_holm"] < P.ALPHA
        if (
            holm_both
            and s["net_touch_bps"] > 0
            and c["net_touch_bps"] > 0
            and s["net_baseline_bps"] > 0
            and c["net_baseline_bps"] > 0
        ):
            supported.append(key)
    return {
        "supported_tests": supported,
        "stop_rule_1_gross_below_5bps_everywhere": gross_floor_fail,
        "verdict": "supported"
        if supported
        else "screen_only"
        if screen_any and not confirm_any
        else "confirm_only"
        if confirm_any and not screen_any
        else "both_halves_but_not_net_positive"
        if screen_any and confirm_any
        else "not_supported",
        "inputs": inputs,
    }


# -- report -----------------------------------------------------------------------------------


def render(res: dict[str, Any]) -> str:
    s = [
        "# mim-test-v1 results\n",
        f"Protocol sha256 `{res['protocol_sha256']}`; code sha256 `{res['code_sha256']}`.\n",
        f"Rows {res['rows']}, eligible {res['eligible_rows']}; late entry bar share "
        f"{res['entry_late_share']}; auction minus 15:59 close (bps): "
        f"{res['auction_minus_last_bps']}.\n",
        f"**Verdict: `{res['verdict']['verdict']}`**; supported tests "
        f"{res['verdict']['supported_tests']}; gross below 5 bps everywhere: "
        f"{res['verdict']['stop_rule_1_gross_below_5bps_everywhere']}.\n",
    ]
    for half, hv in res["halves"].items():
        s.append(f"\n## {half} ({hv['sessions']} sessions)\n")
        s.append(
            "| test | arm | n | gross moc bps | net moc touch bps (CI) | p | Holm p | "
            "net moc baseline bps | net last touch bps | blend touch bps |"
        )
        s.append("|---|---|---|---|---|---|---|---|---|---|")
        for key, res_ in hv["tests"].items():
            for arm, a in res_["arms"].items():
                if not a.get("n"):
                    continue
                m = a["net_moc_touch"]
                s.append(
                    f"| {key} | {arm} | {a['n']} | {a['gross_moc_mean_bps']} | "
                    f"{m['mean_bps']} {m['ci95_bps']} | {m['p_one_sided']} | "
                    f"{res_['p_holm_primary'] if arm == P.PRIMARY['arm'] else ''} | "
                    f"{a['net_moc_baseline']['mean_bps']} | {a['net_last_touch']['mean_bps']} | "
                    f"{a['net_blend_touch_mean_bps']} |"
                )
        s.append("\n| test | OLS n | slope | t | R2 | OOS R2 | vol-high n | vol-high net bps |")
        s.append("|---|---|---|---|---|---|---|---|")
        for key, res_ in hv["tests"].items():
            o = res_["ols_in_sample"]
            s.append(
                f"| {key} | {o.get('n')} | {o.get('slope')} | {o.get('t')} | {o.get('r2')} | "
                f"{res_.get('oos_r2_with_screening_slope', '')} | {res_['vol_high_n']} | "
                f"{res_['vol_high_primary_mean_bps']} |"
            )
        s.append("\nBy year, primary net bps:\n")
        for key, res_ in hv["tests"].items():
            s.append(f"- {key}: {res_['by_year_primary_mean_bps']}")
    return "\n".join(s) + "\n"
