"""Frozen phase-1b protocol of `shock-test-v1`: the outcome experiment.

Everything that turns the phase-1a event table into a result is declared here, hashed with the
code of `app/shock/`, and recorded in the store (`protocol/freeze_1b.json`) before any forward
return is computed. `outcomes.py` refuses to run unless the recorded hashes equal the current
ones. Phase 1a parameters are inherited from `config.py` and nested by their hash.
"""

import hashlib
import json
from pathlib import Path
from typing import Any, Final

from app.shock import config as C
from app.shock import costs

NAME: Final = "shock-test-v1"
PHASE: Final = "1b"

# -- trades (long only; negative shocks are tabulated, never executed) ------------------------
HORIZONS: Final = (1, 3, 5)
NOTIONAL_USD: Final = 1_000.0
SLIPPAGE_BPS: Final = 5  # each way, on top of half the spread proxy
SPREAD_BPS_BY_TIER: Final = {name: bps for name, _, bps in C.LIQUIDITY_TIERS}
ENTRY: Final = "open of the next session in the same integrity segment (d+1)"
EXIT: Final = "close of session d+H in the same integrity segment; no stops"
EXCLUSIONS: Final = (
    "symbols whose fails-to-deliver description marks a fund, ETF/ETN, preferred, depositary "
    "share, unit, warrant, right or debt security for the session (ftd_non_common): counted",
    "shock sessions without five following sessions in the study window",
    "events missing any bar d+1..d+5 within the integrity segment (delisting, halt): counted",
    "events whose entry open is not positive",
)

# -- classification ---------------------------------------------------------------------------
NEWS_SPECIFIC_MAX_SYMBOLS: Final = C.INFO_NEWS_MAX_SYMBOLS  # 3
NOVELTY_PRIOR_DAYS: Final = 30  # features-v1 NEWS_PRIOR_DAYS (calendar days)
NOVELTY_PRIOR_MAX_SYMBOLS: Final = 5  # features-v1 ROUNDUP_MIN_TICKERS (exclusive)
NOVELTY_NEW_BELOW: Final = 0.5  # features-v1 NOVELTY_NEW_BELOW
NOVELTY_SENSITIVITY: Final = (0.3, 0.7)
NEWS_COVERAGE_DAYS: Final = 365
NEWS_COVERAGE_MAX_SYMBOLS: Final = 10
CLASSES: Final = ("INFO", "NO_INFO", "UNKNOWN")
CLASSIFICATION_RULE: Final = (
    "INFO: an 8-K with a predeclared item accepted in the window by a CIK mapped for the "
    "session (validity range honoured), or at least one verifiable specific Benzinga item in "
    "the window whose headline is novel (TF-IDF cosine against the symbol's prior headlines "
    "below NOVELTY_NEW_BELOW). "
    "UNKNOWN (missing evidence, never counted as NO_INFO): not INFO and any of: no CIK mapped "
    "for the session; no Benzinga coverage of the symbol in the coverage window; a specific "
    "item in the window edited after the cutoff. "
    "NO_INFO: a mapped CIK with no qualifying 8-K, Benzinga coverage present, every specific "
    "item verifiable and none novel (or no specific item). "
    "Earnings subgroup: INFO with an 8-K Item 2.02 in the window."
)
CIK_MAPPING_RULE: Final = (
    "phase-1a map (current ticker map for listed names; exact normalized historical name) plus "
    "the fails-to-deliver remedy: FTD record overlapping the member span, grouped by CUSIP "
    "issuer prefix, normalized name resolved on EDGAR's historical name list, accepted only if "
    "the filer's submissions document matches the name (current or former) and shows periodic "
    "or current reports inside the span; otherwise unmapped with a logged reason"
)

# -- statistics -------------------------------------------------------------------------------
SIZE_DECILES: Final = 10  # ret_atr deciles within each half, over INFO and NO_INFO events
MATCHING: Final = "stratified by shock-size decile x liquidity tier, INFO-weighted (ATT)"
BOOTSTRAP_DRAWS: Final = 10_000
SEED: Final = 20261019
ALPHA: Final = 0.05
PRIMARY: Final = (
    "INFO minus NO_INFO mean net return per trade, matched, one-sided (INFO higher), "
    "session-block bootstrap; Holm across the three horizons within each half"
)
SECONDARY: Final = (
    "INFO vs zero (net and gross); earnings vs non-earnings INFO; UNKNOWN arm reported; "
    "unmatched difference; spread-proxy-to-ATR terciles (daily cost-to-risk) in place of the "
    "intraday features-v1 cost-to-risk, which does not exist in daily data"
)
SENSITIVITIES: Final = (
    "phase-1a classification (any specific item, no novelty; UNKNOWN pooled into NO_INFO)",
    "novelty threshold 0.3 and 0.7",
    "gross returns (no spread, slippage or fees)",
)
VERDICT_RULE: Final = (
    "supported only if, at the same horizon, Holm-adjusted p < ALPHA in both halves and the "
    "INFO mean net return > 0 in both halves; otherwise screen_only (screening passes at some "
    "horizon), confirm_only, or not_supported"
)
TABULATED_ONLY: Final = "negative shocks: same returns and classes, reported, never executed"


def protocol() -> dict[str, Any]:
    return {
        "name": NAME,
        "phase": PHASE,
        "phase_1a_protocol_sha256": C.protocol_hash(),
        "horizons": list(HORIZONS),
        "notional_usd": NOTIONAL_USD,
        "slippage_bps_each_way": SLIPPAGE_BPS,
        "spread_bps_by_tier": dict(SPREAD_BPS_BY_TIER),
        "half_spread_each_way": True,
        "fees": costs.schedule_dict(),
        "entry": ENTRY,
        "exit": EXIT,
        "exclusions": list(EXCLUSIONS),
        "bars": "split-adjusted daily SIP bars stored in phase 1a (dividends not adjusted)",
        "info_8k_items": list(C.INFO_8K_ITEMS),
        "news_specific_max_symbols": NEWS_SPECIFIC_MAX_SYMBOLS,
        "novelty": {
            "prior_days": NOVELTY_PRIOR_DAYS,
            "prior_max_symbols_exclusive": NOVELTY_PRIOR_MAX_SYMBOLS,
            "new_below": NOVELTY_NEW_BELOW,
            "sensitivity": list(NOVELTY_SENSITIVITY),
            "text": "headline only; features-v1 cosine_tfidf",
        },
        "news_coverage": {"days": NEWS_COVERAGE_DAYS, "max_symbols": NEWS_COVERAGE_MAX_SYMBOLS},
        "classes": list(CLASSES),
        "classification_rule": CLASSIFICATION_RULE,
        "cik_mapping_rule": CIK_MAPPING_RULE,
        "size_deciles": SIZE_DECILES,
        "matching": MATCHING,
        "bootstrap_draws": BOOTSTRAP_DRAWS,
        "seed": SEED,
        "alpha": ALPHA,
        "primary": PRIMARY,
        "secondary": SECONDARY,
        "sensitivities": list(SENSITIVITIES),
        "verdict_rule": VERDICT_RULE,
        "tabulated_only": TABULATED_ONLY,
        "split": {
            "screening": [C.STUDY_START.isoformat(), C.SCREENING_END.isoformat()],
            "confirmation": [
                (C.SCREENING_END).isoformat() + " (exclusive)",
                C.STUDY_END.isoformat(),
            ],
        },
        "labels": [
            "point-in-time universe with measured residual survivorship",
            "pre-2018 delistings absent",
            "costs are tier proxies; no historical spreads, borrow or halts",
            "deterministic classifier only; no LLM",
            "a screen, not evidence of live executability",
        ],
    }


def protocol_hash() -> str:
    blob = json.dumps(protocol(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def code_hash(package_dir: Path | None = None) -> str:
    """sha256 over the sorted sources of `app/shock/` (line endings normalised)."""
    root = package_dir or Path(__file__).parent
    h = hashlib.sha256()
    for p in sorted(root.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()
