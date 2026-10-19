"""Frozen protocol of `mim-test-v1` (market intraday momentum, SPY and QQQ).

Declared before any minute bar is read for a return. `protocol()` is hashed together with the
code of `app/mim/`; both hashes are recorded in the store before the session table (which
carries the closing prices) and the outcomes are built, and every gated step refuses to run if
either hash differs from the running code.
"""

import hashlib
import json
from datetime import date, time
from pathlib import Path
from typing import Any, Final

from app.experiments.holdout import DEV_START
from app.mim import costs

NAME: Final = "mim-test-v1"
INSTRUMENTS: Final = ("SPY", "QQQ")
START: Final = date(2016, 1, 4)
END: Final = date(2024, 9, 30)
SCREENING_END: Final = date(2020, 12, 31)  # screening = START..SCREENING_END
assert END < DEV_START, "the study window must end before the development data"

# -- signals and the trade (one per instrument per session) ------------------------------------
SIGNALS: Final = {
    "gao": "close of the 09:59 ET minute bar / prior session official close - 1 (Gao et al.)",
    "baltussen": "close of the 15:29 ET minute bar / prior session official close - 1 "
    "(Baltussen et al., rest-of-day)",
}
DECISION_ET: Final = time(15, 30)
ENTRY: Final = (
    "open of the 15:30 ET minute bar (first trade at or after 15:30:00); if that bar is absent, "
    "the first bar from 15:31 to 15:34, flagged; later than that the session is excluded"
)
ENTRY_WINDOW_MINUTES: Final = (930, 934)  # minutes since midnight ET
EXITS: Final = {
    "moc": "official closing auction print (the session's daily bar close); no spread or "
    "slippage on the auction print; MOC must be entered by 15:50 ET, which the 15:30 decision "
    "satisfies",
    "last": "market exit at the close of the 15:59 ET bar with the cost set applied (the missed "
    "or rejected MOC case)",
}
MOC_MISS_PROBABILITY: Final = 0.05  # blended sensitivity: expected = 0.95 moc + 0.05 last
DIRECTION: Final = "sign of the signal: long if > 0, short if < 0, no trade if exactly 0"
NOTIONAL_USD: Final = 3_000.0  # one position at 1x, the mandate
ARMS: Final = ("long_short", "long_only", "short_only")
PRIMARY: Final = {"arm": "long_short", "exit": "moc", "costs": "touch", "outcome": "net"}

# -- costs ------------------------------------------------------------------------------------
COST_SETS: Final = {
    "touch": {"half_spread_bps": 0.5, "slippage_bps": 1.0},
    "baseline": {"half_spread_bps": 0.5, "slippage_bps": 5.0},
}
COST_RULE: Final = (
    "market entry pays half spread plus slippage against the direction; a market exit (last) "
    "pays the same; the auction print (moc) pays nothing; SEC Section 31 and FINRA TAF at the "
    "dated rates on the sell leg (exit of a long, entry of a short); no commission at Alpaca; "
    "no borrow fee (SPY and QQQ are easy to borrow and the paper account charges none)"
)

# -- account rules the arms are judged against --------------------------------------------
ACCOUNT_RULES: Final = (
    "FINRA Rule 4210 pattern-day-trader provisions were retired on 2026-06-04 (Regulatory "
    "Notice 26-10); Alpaca replaced them with an intraday margin framework: no day-trade "
    "count, no $25,000 minimum, dynamic intraday buying power, 4x intraday buying power for "
    "leverage-enabled accounts with at least $2,000 equity, Regulation T overnight, margin "
    "calls due in two business days, 90-day restriction after repeated unmet calls. All "
    "Alpaca accounts are limited-purpose margin accounts, so a $3,000 account may hold one "
    "intraday long or short position in SPY or QQQ at 1x notional"
)
EXECUTABLE_ARMS: Final = ("long_short", "long_only", "short_only")
RESEARCH_ONLY: Final = (
    "volatility subset (prior-session range above its trailing 252-session median)",
    "in-sample and out-of-sample R-squared of the last-half-hour return on the signal",
    "the last-bar exit and the blended missed-MOC sensitivity",
    "the baseline cost set (ORB single-stock slippage applied to an index ETF)",
)

# -- exclusions ---------------------------------------------------------------------------------
EXCLUSIONS: Final = (
    "early-close sessions (calendar close before 16:00 ET)",
    "the first session of each instrument (no prior close)",
    "sessions missing the 09:59 bar (gao), the 15:29 bar (baltussen), an entry bar in "
    "15:30-15:34, the 15:59 bar or the daily close",
    "sessions with fewer than 300 regular-session minute bars",
)
VOL_SUBSET: Final = (
    "prior-session (high - low) / close above the median of the 252 preceding sessions, "
    "at least 60 available"
)

# -- statistics -----------------------------------------------------------------------------------
BOOTSTRAP_DRAWS: Final = 10_000
SEED: Final = 20261019
ALPHA: Final = 0.05
TEST_FAMILY: Final = "instrument x signal (4 tests) on the primary arm, Holm within each half"
STOP_RULES: Final = (
    "stop if the gross mean last-half-hour return per trade of the primary arm is below 5 bps "
    "in either half for every instrument and signal",
    "stop if the primary net mean (touch costs, moc exit) is not positive with Holm p < 0.05 "
    "in both halves for the same instrument and signal",
    "stop if the effect is positive only before 2020 (by-year table, no retest)",
    "continue to a prospective paper test only if, in addition, the net mean under the "
    "baseline cost set is positive in both halves for that instrument and signal",
)
VERDICT_RULE: Final = (
    "supported: some instrument x signal has Holm p < ALPHA in both halves with positive "
    "primary net mean in both halves and positive baseline-cost net mean in both halves; "
    "screen_only / confirm_only: the Holm condition holds in one half only; otherwise "
    "not_supported"
)


def protocol() -> dict[str, Any]:
    return {
        "name": NAME,
        "instruments": list(INSTRUMENTS),
        "start": START.isoformat(),
        "end": END.isoformat(),
        "screening_end": SCREENING_END.isoformat(),
        "data": "Alpaca SIP 1-minute bars (raw) and daily bars (raw), regular session only",
        "signals": dict(SIGNALS),
        "decision_et": DECISION_ET.isoformat(),
        "entry": ENTRY,
        "entry_window_minutes": list(ENTRY_WINDOW_MINUTES),
        "exits": dict(EXITS),
        "moc_miss_probability": MOC_MISS_PROBABILITY,
        "direction": DIRECTION,
        "notional_usd": NOTIONAL_USD,
        "arms": list(ARMS),
        "primary": dict(PRIMARY),
        "cost_sets": {k: dict(v) for k, v in COST_SETS.items()},
        "cost_rule": COST_RULE,
        "fees": costs.schedule_dict(),
        "account_rules": ACCOUNT_RULES,
        "executable_arms": list(EXECUTABLE_ARMS),
        "research_only": list(RESEARCH_ONLY),
        "exclusions": list(EXCLUSIONS),
        "vol_subset": VOL_SUBSET,
        "bootstrap_draws": BOOTSTRAP_DRAWS,
        "seed": SEED,
        "alpha": ALPHA,
        "test_family": TEST_FAMILY,
        "stop_rules": list(STOP_RULES),
        "verdict_rule": VERDICT_RULE,
        "labels": [
            "backtest on delayed SIP data; auction print proxied by the daily bar close",
            "no queue position; small-order assumption",
            "development window (2024-10-16 onward) and the M8 holdout are never read",
        ],
    }


def protocol_hash() -> str:
    blob = json.dumps(protocol(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def code_hash(package_dir: Path | None = None) -> str:
    root = package_dir or Path(__file__).parent
    h = hashlib.sha256()
    for p in sorted(root.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()
