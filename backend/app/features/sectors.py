"""Symbol -> sector benchmark ETF, from the SEC SIC code (`data/research/sic_codes.json`).

SIC is not GICS, so this is an approximation (`sectors-v1`) and is recorded with every
feature row. Unknown or unmapped codes fall back to SPY. The table is ordered: exact codes
first, then ranges; the first match wins.
"""

import json
from pathlib import Path
from typing import Final

SECTORS_VERSION: Final = "sectors-v1"
FALLBACK: Final = "SPY"
SECTOR_ETFS: Final = (
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "XLI",
    "XLY",
    "XLP",
    "XLU",
    "XLB",
    "XLRE",
    "XLC",
    "SMH",
)

EXACT: Final[dict[int, str]] = {
    3674: "SMH",  # semiconductors
    6798: "XLRE",  # REITs
    5331: "XLP",  # variety stores (Walmart, Target)
    5411: "XLP",  # grocery
    5912: "XLP",  # drug stores
    5961: "XLY",  # catalog and mail-order (Amazon)
    3711: "XLY",  # motor vehicles
    3714: "XLY",  # motor vehicle parts
    7011: "XLY",  # hotels
    5812: "XLY",  # eating places
    4724: "XLY",  # travel agencies
    7310: "XLC",  # advertising
    7812: "XLC",  # motion pictures
    7819: "XLC",
    7841: "XLC",  # video rental / streaming (Netflix's SIC)
    2711: "XLC",  # newspapers
    4922: "XLE",  # natural gas transmission
    4923: "XLE",
    4924: "XLE",  # natural gas distribution (pipelines/utilities mix: pipelines dominate here)
    5047: "XLV",  # medical equipment wholesale
    8731: "XLV",  # biological research
    7359: "XLI",  # equipment rental
    8711: "XLI",  # engineering services
}
RANGES: Final[tuple[tuple[int, int, str], ...]] = (
    (2833, 2836, "XLV"),  # pharma, biotech
    (3841, 3851, "XLV"),  # medical devices
    (8000, 8099, "XLV"),  # health services
    (3570, 3579, "XLK"),  # computers, peripherals
    (3661, 3679, "XLK"),  # communications and electronic components (3674 handled above)
    (3812, 3829, "XLK"),  # instruments
    (7370, 7379, "XLK"),  # software and IT services (incl. interactive media under SIC)
    (4812, 4899, "XLC"),  # telecom, broadcasting, cable
    (7900, 7999, "XLC"),  # amusement and recreation
    (6500, 6599, "XLRE"),  # real estate
    (6000, 6799, "XLF"),  # banks, brokers, insurance, finance
    (1311, 1389, "XLE"),  # crude petroleum, drilling, oil services
    (2911, 2911, "XLE"),  # refining
    (5171, 5172, "XLE"),  # petroleum wholesale
    (4911, 4961, "XLU"),  # utilities
    (2000, 2099, "XLP"),  # food
    (2100, 2199, "XLP"),  # tobacco
    (2840, 2844, "XLP"),  # soap, cosmetics
    (5140, 5149, "XLP"),  # groceries wholesale
    (2800, 2899, "XLB"),  # chemicals (2833-2836 and 2840-2844 handled above)
    (100, 999, "XLB"),  # agriculture (Corteva's SIC)
    (1000, 1099, "XLB"),  # metal mining
    (1400, 1499, "XLB"),  # non-metallic mining
    (2600, 2699, "XLB"),  # paper
    (3210, 3299, "XLB"),  # glass, cement, stone, concrete
    (3310, 3399, "XLB"),  # primary metals
    (2300, 2399, "XLY"),  # apparel
    (3021, 3021, "XLY"),  # footwear
    (3942, 3949, "XLY"),  # toys, sporting goods
    (5200, 5999, "XLY"),  # retail (exact XLP exceptions above)
    (7000, 7099, "XLY"),  # lodging
    (1500, 1799, "XLI"),  # construction
    (2421, 2499, "XLI"),  # lumber, wood
    (3400, 3499, "XLI"),  # fabricated metal
    (3510, 3599, "XLI"),  # machinery (3570-3579 handled above)
    (3600, 3629, "XLI"),  # electrical industrial equipment (3661-3679 handled above)
    (3710, 3799, "XLI"),  # transport equipment (3711/3714 handled above)
    (4000, 4799, "XLI"),  # rail, trucking, air, water transport, services (4724 above)
    (5000, 5099, "XLI"),  # wholesale durables (5047 above)
    (7340, 7359, "XLI"),  # building services, equipment rental
)


def sector_for_sic(sic: int | None) -> str:
    if sic is None:
        return FALLBACK
    if sic in EXACT:
        return EXACT[sic]
    for lo, hi, etf in RANGES:
        if lo <= sic <= hi:
            return etf
    return FALLBACK


def load_sector_map(data_dir: Path) -> dict[str, tuple[str, int | None]]:
    """symbol -> (benchmark ETF, sic). Symbols absent from the file map to SPY."""
    path = Path(data_dir) / "research" / "sic_codes.json"
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, tuple[str, int | None]] = {}
    for sym, row in payload.get("symbols", {}).items():
        raw = row.get("sic")
        sic = int(raw) if raw not in (None, "") else None
        out[sym] = (sector_for_sic(sic), sic)
    return out
