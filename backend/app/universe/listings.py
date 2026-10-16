"""US exchange listing directory (Nasdaq Trader "Symbol Directory").

Alpaca's asset master has no security-type field (verified against docs.alpaca.markets
2026-10-16: no ETF/common-stock flag), so ETF exclusion uses the exchanges' own daily listing
files, which carry an explicit `ETF` Y/N flag and a `Test Issue` flag for every listed security:

    nasdaqlisted.txt  Symbol|Security Name|Market Category|Test Issue|Financial Status|
                      Round Lot Size|ETF|NextShares
    otherlisted.txt   ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|
                      Test Issue|NASDAQ Symbol      (NYSE, NYSE American, NYSE Arca, Cboe, IEX)

Both end with a "File Creation Time: MMDDYYYYHH:MM" trailer. Columns are located by header
name, so a format change fails loudly instead of silently mis-reading flags.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Final

import httpx

from app.core.calendar import ET

SYMDIR_BASE_URL: Final = "https://www.nasdaqtrader.com/dynamic/SymDir"
FILES: Final = ("nasdaqlisted.txt", "otherlisted.txt")


class ListingFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Listing:
    symbol: str  # as used by Alpaca, e.g. BRK.B
    name: str
    etf: bool
    test_issue: bool
    source: str  # file name


@dataclass(frozen=True, slots=True)
class ListingFile:
    name: str
    sha256: str
    created_at: datetime | None  # from the trailer, ET
    rows: int


@dataclass(frozen=True, slots=True)
class ListingDirectory:
    listings: dict[str, Listing]
    files: tuple[ListingFile, ...]

    def provenance(self) -> list[dict[str, object]]:
        return [
            {
                "file": f.name,
                "sha256": f.sha256,
                "created_at": f.created_at.isoformat() if f.created_at else None,
                "rows": f.rows,
            }
            for f in self.files
        ]


_COLUMNS: Final = {
    "nasdaqlisted.txt": ("Symbol", "Security Name", "ETF", "Test Issue"),
    "otherlisted.txt": ("ACT Symbol", "Security Name", "ETF", "Test Issue"),
}


def parse_listing_file(name: str, text: str) -> tuple[list[Listing], ListingFile]:
    if name not in _COLUMNS:
        raise ListingFormatError(f"unknown listing file {name!r}")
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        raise ListingFormatError(f"{name} is empty")
    header = lines[0].split("|")
    try:
        idx = [header.index(col) for col in _COLUMNS[name]]
    except ValueError as exc:
        raise ListingFormatError(f"{name}: unexpected header {header!r}") from exc

    created_at: datetime | None = None
    out: list[Listing] = []
    for ln in lines[1:]:
        if ln.startswith("File Creation Time:"):
            created_at = _parse_trailer(ln)
            continue
        cells = ln.split("|")
        if len(cells) < len(header):
            raise ListingFormatError(f"{name}: short row {ln!r}")
        sym, sec_name, etf, test = (cells[i].strip() for i in idx)
        if etf not in ("Y", "N") or test not in ("Y", "N"):
            raise ListingFormatError(f"{name}: bad flags in row {ln!r}")
        out.append(Listing(sym, " ".join(sec_name.split()), etf == "Y", test == "Y", name))
    if created_at is None:
        raise ListingFormatError(f"{name}: missing File Creation Time trailer (truncated?)")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return out, ListingFile(name, digest, created_at, len(out))


def build_directory(texts: dict[str, str]) -> ListingDirectory:
    listings: dict[str, Listing] = {}
    files: list[ListingFile] = []
    for name in FILES:
        rows, meta = parse_listing_file(name, texts[name])
        files.append(meta)
        for row in rows:
            # A symbol listed in both files would be ambiguous; keep the first and never guess.
            listings.setdefault(row.symbol, row)
    return ListingDirectory(listings, tuple(files))


def fetch_directory(client: httpx.Client | None = None) -> ListingDirectory:
    http = client or httpx.Client(base_url=SYMDIR_BASE_URL, timeout=60.0)
    texts: dict[str, str] = {}
    for name in FILES:
        resp = http.get(f"/{name}")
        resp.raise_for_status()
        texts[name] = resp.text
    return build_directory(texts)


def _parse_trailer(line: str) -> datetime:
    stamp = line.split(":", 1)[1].split("|", 1)[0].strip()  # e.g. 1016202610:01
    try:
        return datetime.strptime(stamp, "%m%d%Y%H:%M").replace(tzinfo=ET)
    except ValueError as exc:
        raise ListingFormatError(f"bad File Creation Time {stamp!r}") from exc
