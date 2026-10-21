"""kronos-test-v1 frozen constants. `protocol()` is hashed into `protocol/freeze.json` together
with the code hash; the outcome step refuses to run if either changes. Nothing in this module is
read from a result."""

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Final

from app.experiments.holdout import DEV_END, DEV_START, HOLDOUT_END, HOLDOUT_START
from app.kronos import costs

NAME: Final = "kronos-test-v1"

# -- model (pinned; the freeze records the sha256 of every weight file and the vendored commit) --
MODEL_REPO: Final = "NeoQuasar/Kronos-small"
MODEL_REVISION: Final = "901c26c1332695a2a8f243eb2f37243a37bea320"
TOKENIZER_REPO: Final = "NeoQuasar/Kronos-Tokenizer-base"
TOKENIZER_REVISION: Final = "0e0117387f39004a9016484a186a908917e22426"
KRONOS_COMMIT: Final = "67b630e67f6a18c9e9be918d9b4337c960db1e9a"
PRETRAINING_CUTOFF_CLAIMED: Final = "2024-06 (paper arXiv 2508.02739; unverified for the weights)"

# -- inference ----------------------------------------------------------------------------------
LOOKBACK: Final = 90  # sessions of OHLCV + amount per window
PRED_LEN: Final = 10  # sessions decoded
HORIZONS: Final = (1, 5, 10)
PRIMARY_HORIZONS: Final = (1, 5)
PATHS: Final = 10  # stored paths per symbol-session (duplicated entries, sample_count 1)
TEMPERATURE: Final = 0.6
TOP_P: Final = 0.9
TOP_K: Final = 0
MAX_CONTEXT: Final = 512
CLIP: Final = 5
BATCH_SEQUENCES: Final = 100  # 10 symbols x 10 paths per forward batch (Tier 0 optimum)
VRAM_FRACTION: Final = 0.85  # torch.cuda.set_per_process_memory_fraction (no silent spill)
MIN_AVAILABLE_RAM_MB: Final = 3000  # start condition, checked before the torch import
DEVICE: Final = "cuda"

# -- data ---------------------------------------------------------------------------------------
UNIVERSE_NAME: Final = "m2-dev"
UNIVERSE_SYMBOLS_HASH: Final = "56c64528200a254b47a56ba25cc355454988dd578550d09a0fe5ccaf7f2eb379"
NON_MEMBERS_IN_BAR_STORE: Final = frozenset(
    {
        "SPY",
        "QQQ",
        "SMH",
        "XLB",
        "XLC",
        "XLE",
        "XLF",
        "XLI",
        "XLK",
        "XLP",
        "XLRE",
        "XLU",
        "XLV",
        "XLY",
    }
)
BAR_START: Final = date(2024, 7, 1)  # first daily bar used anywhere (after the claimed cutoff)
BAR_END: Final = DEV_END  # 2026-04-15; never a bar from the holdout
STAMP_END: Final = date(2026, 6, 30)  # future session *dates* only, for y_timestamp
ADJUSTMENT: Final = "split"
FEED: Final = "sip"
POST_PAPER_START: Final = date(2025, 8, 4)  # first session after the paper was posted
RV_FIRST_SESSION: Final = DEV_START  # 5-minute store begins here

# -- comparators --------------------------------------------------------------------------------
CONTROLS: Final = ("mom21", "mom63_5", "rev5", "vol21", "dvol21")
RIDGE_FEATURES: Final = ("r1", "rev5", "mom21", "mom63_5", "vol21", "dvol21")
RIDGE_ALPHA: Final = 10.0
REFIT_EVERY: Final = 21  # sessions
MIN_FIT_SESSIONS: Final = 60
AR_MIN_OBS: Final = 60
EWMA_LAMBDA: Final = 0.94
GARCH_MIN_OBS: Final = 120
GARCH_REFIT_EVERY: Final = 63
HGB_PARAMS: Final = {
    "max_iter": 200,
    "learning_rate": 0.05,
    "max_depth": 3,
    "min_samples_leaf": 50,
    "l2_regularization": 1.0,
    "random_state": 0,
}
VOL_HORIZON: Final = 5

# -- statistics ---------------------------------------------------------------------------------
ALPHA: Final = 0.05
BOOTSTRAP_DRAWS: Final = 10_000
BLOCK_SESSIONS: Final = 10
PERMUTATIONS: Final = 1000
SEED: Final = 20261021
PRIMARY_TESTS: Final = ("rankic_h1", "rankic_h5", "vol_qlike_vs_har")

# -- trading utility (secondary) ----------------------------------------------------------------
NOTIONAL_USD: Final = 3000.0
HOLD_SESSIONS: Final = 5
DECILE: Final = 0.10
TOP_N_SMALL_ACCOUNT: Final = 3
COST_SETS: Final = {
    "touch": {"half_spread_bps": 0.5, "slippage_bps": 1.0},
    "baseline": {"half_spread_bps": 0.5, "slippage_bps": 5.0},
}

VERDICT_RULE: Final = {
    "feature_grade": [
        "at least one primary test passes Holm at alpha on the full window",
        "that metric has the same sign in both halves and in the post-paper window, "
        "with t >= 1.0 in the confirmation half",
        "return tests: residual RankIC after the controls keeps >= 50% of the raw magnitude; "
        "volatility: Kronos beats HAR (not only EWMA)",
        "seed-to-seed forecast rank correlation >= 0.8 (Tier 0: 0.977)",
    ],
    "trade_grade": [
        "feature_grade",
        "long-only top decile net positive under baseline costs in both halves (bootstrap p<0.05)",
        "best 5% of formation sessions carry < 50% of gross P&L",
    ],
    "stop": [
        "no primary test passes Holm",
        "or the confirmation half has the opposite sign",
        "or the Kronos signal is explained by the momentum/reversal/volatility controls",
    ],
}


def protocol() -> dict[str, Any]:
    return {
        "name": NAME,
        "model": {
            "repo": MODEL_REPO,
            "revision": MODEL_REVISION,
            "tokenizer": TOKENIZER_REPO,
            "tokenizer_revision": TOKENIZER_REVISION,
            "kronos_commit": KRONOS_COMMIT,
            "pretraining_cutoff": PRETRAINING_CUTOFF_CLAIMED,
        },
        "inference": {
            "lookback": LOOKBACK,
            "pred_len": PRED_LEN,
            "horizons": list(HORIZONS),
            "paths": PATHS,
            "temperature": TEMPERATURE,
            "top_p": TOP_P,
            "top_k": TOP_K,
            "max_context": MAX_CONTEXT,
            "clip": CLIP,
            "batch_sequences": BATCH_SEQUENCES,
            "vram_fraction": VRAM_FRACTION,
            "min_available_ram_mb": MIN_AVAILABLE_RAM_MB,
            "device": DEVICE,
            "normalisation": "library z-score over the 90-row window, clip 5",
            "amount": "vwap * volume",
            "timestamps": "session dates at 00:00 (x) and the next 10 XNYS sessions (y)",
            "seed": "sha256(protocol_sha256, session, first symbol of the batch) mod 2^31",
        },
        "data": {
            "universe": UNIVERSE_NAME,
            "symbols_hash": UNIVERSE_SYMBOLS_HASH,
            "non_members_in_bar_store": sorted(NON_MEMBERS_IN_BAR_STORE),
            "feed": FEED,
            "adjustment": ADJUSTMENT,
            "bar_start": BAR_START.isoformat(),
            "bar_end": BAR_END.isoformat(),
            "stamp_end": STAMP_END.isoformat(),
            "forecast_sessions": f"{DEV_START.isoformat()}..{DEV_END.isoformat()} with a complete "
            f"{LOOKBACK}-session window inside the eligible segment",
            "holdout_locked": f"{HOLDOUT_START.isoformat()}..{HOLDOUT_END.isoformat()}",
            "halves": "forecast sessions split in two equal chronological halves",
            "post_paper_start": POST_PAPER_START.isoformat(),
            "realized_return": "close[t+h] / close[t] - 1 (split-adjusted daily close)",
            "realized_variance_target": "sum of squared daily log close returns over 5 sessions",
            "rv_features": "5-minute SIP bars through the eligible research read path",
        },
        "comparators": {
            "naive": ["zero", "persistence(r1)"],
            "controls": list(CONTROLS),
            "ridge": {
                "features": list(RIDGE_FEATURES),
                "alpha": RIDGE_ALPHA,
                "refit_every": REFIT_EVERY,
                "min_fit_sessions": MIN_FIT_SESSIONS,
                "fit": "expanding, pooled, targets realised before the fit session",
            },
            "ar1": {"min_obs": AR_MIN_OBS},
            "hgb": {"params": HGB_PARAMS, "target": "sign(r5)", "features": list(RIDGE_FEATURES)},
            "har": {
                "features": "log RV_d, log mean RV_5, log mean RV_22 (5-minute RV)",
                "target": "log realised 5-session variance",
                "pooled_expanding": True,
            },
            "ewma": {"lambda": EWMA_LAMBDA},
            "garch": {"min_obs": GARCH_MIN_OBS, "refit_every": GARCH_REFIT_EVERY},
        },
        "metrics": {
            "primary": list(PRIMARY_TESTS),
            "rankic": "per-session Spearman(rhat_h, r_h); mean; Newey-West t with lag h",
            "vol": "QLIKE log F + R/F on 5-session variance, paired diff vs HAR, block bootstrap",
            "holm": "across the 3 primary tests, two-sided, alpha 0.05",
            "placebo": f"{PERMUTATIONS} session permutations of realised cross-sections",
            "calibration": "coverage of 50% and 90% path bands for the 5-session return",
        },
        "trading": {
            "formation": "close t by rhat_5; entry open t+1; exit close t+5",
            "arms": ["long_top_decile", "long_short_deciles", f"long_top{TOP_N_SMALL_ACCOUNT}"],
            "comparators": ["mom21", "ridge", "equal_weight_universe"],
            "cost_sets": COST_SETS,
            "fees": costs.schedule_dict(),
            "notional_usd": NOTIONAL_USD,
            "hold_sessions": HOLD_SESSIONS,
        },
        "statistics": {
            "alpha": ALPHA,
            "bootstrap_draws": BOOTSTRAP_DRAWS,
            "block_sessions": BLOCK_SESSIONS,
            "seed": SEED,
        },
        "verdict_rule": VERDICT_RULE,
        "constraints": [
            "no paid API calls",
            "no trades",
            "no production change",
            "no Kronos-base without a separate approval",
            "the holdout is never read",
            "rules fixed before any outcome is seen",
        ],
    }


def protocol_hash() -> str:
    return hashlib.sha256(
        json.dumps(protocol(), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def runner_path() -> Path:
    return Path(__file__).resolve().parents[3] / "tools" / "kronos" / "run_forecasts.py"


def code_hash(package_dir: Path | None = None) -> str:
    """sha256 over the package sources and the GPU runner, newline-normalised."""
    root = package_dir or Path(__file__).resolve().parent
    files = [*sorted(root.glob("*.py")), runner_path()]
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode())
        h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()
