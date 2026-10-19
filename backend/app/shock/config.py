"""Frozen phase-1a parameters of `shock-test-v1`.

Everything here is declared before any data is pulled. The study window ends before the first
session of the development data (`DEV_START`), so the data examined by ORB, features-test-v1
and sip-test-v1 is never touched, and the M8 holdout is further away still.
"""

import hashlib
import json
from datetime import date, time
from typing import Any, Final

from app.experiments.holdout import DEV_START

NAME: Final = "shock-test-v1"
PHASE: Final = "1a"

# Bars are pulled from WARMUP_START so that the first study session has its warm-up; the
# universe and events are built from STUDY_START to STUDY_END only.
WARMUP_START: Final = date(2017, 7, 3)
STUDY_START: Final = date(2018, 1, 2)
STUDY_END: Final = date(2024, 9, 30)
SCREENING_END: Final = date(2021, 6, 30)  # screening = STUDY_START..SCREENING_END
assert STUDY_END < DEV_START, "the study window must end before the development data"

# Universe membership, decided from data available before the session's open.
MIN_PRIOR_CLOSE: Final = 5.0
MIN_ADV20_DOLLARS: Final = 2_000_000.0
MIN_PRIOR_BARS: Final = 60
ADV_SESSIONS: Final = 20
SEGMENT_GAP_DAYS: Final = 30  # a longer hole in the series starts a new integrity segment

# Shocks, from the session's own bars and the trailing ATR.
ATR_SESSIONS: Final = 14
SHOCK_ATR_MULTIPLE: Final = 2.0

# Information window for session d: (previous session 16:00 ET, d 16:00 ET].
CUTOFF_ET: Final = time(16, 0)
INFO_8K_ITEMS: Final = ("1.01", "1.03", "2.02", "5.02", "7.01", "8.01")
INFO_NEWS_MAX_SYMBOLS: Final = 3

LIQUIDITY_TIERS: Final = (  # by 20-session median dollar volume, bps spread proxy (phase 1b)
    ("large", 50_000_000.0, 5),
    ("mid", 10_000_000.0, 10),
    ("small", 0.0, 25),
)

PLAIN_SYMBOL: Final = r"^[A-Z]{1,5}$"
LISTED_EXCHANGES: Final = frozenset({"NYSE", "NASDAQ", "AMEX"})


def protocol() -> dict[str, Any]:
    return {
        "name": NAME,
        "phase": PHASE,
        "warmup_start": WARMUP_START.isoformat(),
        "study_start": STUDY_START.isoformat(),
        "study_end": STUDY_END.isoformat(),
        "screening_end": SCREENING_END.isoformat(),
        "min_prior_close": MIN_PRIOR_CLOSE,
        "min_adv20_dollars": MIN_ADV20_DOLLARS,
        "min_prior_bars": MIN_PRIOR_BARS,
        "adv_sessions": ADV_SESSIONS,
        "segment_gap_days": SEGMENT_GAP_DAYS,
        "atr_sessions": ATR_SESSIONS,
        "shock_atr_multiple": SHOCK_ATR_MULTIPLE,
        "cutoff_et": CUTOFF_ET.isoformat(),
        "info_8k_items": list(INFO_8K_ITEMS),
        "info_news_max_symbols": INFO_NEWS_MAX_SYMBOLS,
        "liquidity_tiers": [list(t) for t in LIQUIDITY_TIERS],
        "forward_returns": "none (phase 1a computes no outcome)",
    }


def protocol_hash() -> str:
    blob = json.dumps(protocol(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
