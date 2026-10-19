"""Symbol → CIK mapping and the EDGAR filing index for the candidates (phase 1a, step 4).

SEC's `company_tickers.json` is current-only, so delisted names are mapped by exact normalized
company name against EDGAR's historical name list (`cik-lookup-data.txt`, every name a filer
ever used). Ambiguous or missing names stay unmapped and are counted in the coverage report;
their events fall back to news-only classification, labelled.

The filing index stores every form (not only 8-K) as returned by the submissions API, with the
acceptance instant parsed by the rule verified in M4 (`research.filings.parse_acceptance`).
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Final

import pyarrow as pa

from app.research.filings import OLDER_URL, SUBMISSIONS_URL, SecFetcher, parse_acceptance

LOOKUP_URL: Final = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"
TICKERS_URL: Final = "https://www.sec.gov/files/company_tickers.json"

_SUFFIX = {
    "INC",
    "INCORPORATED",
    "CORP",
    "CORPORATION",
    "CO",
    "COMPANY",
    "LTD",
    "LIMITED",
    "PLC",
    "LLC",
    "LP",
    "L P",
    "NV",
    "N V",
    "SA",
    "S A",
    "AG",
    "SE",
    "THE",
    "HOLDINGS",
    "HOLDING",
    "GROUP",
    "COMPANIES",
    "COS",
    "ENTERPRISES",
    "INTERNATIONAL",
    "INTL",
}
_SECURITY_TAIL = re.compile(
    r"\b(common stock|ordinary shares?|class [a-c]( common)?( stock)?|american depositary shares?"
    r"|american depositary receipts?|depositary shares?|each representing.*|adr|ads|new|"
    r"when issued|units?|warrants?|shares?)\b.*$",
    re.I,
)
_NON_ALNUM = re.compile(r"[^A-Z0-9 ]+")
_EDGAR_TAG = re.compile(r"/[A-Z ]*/?$")  # e.g. "/DE/", "/NEW/", "/CA/"
_PUNCT_SPACE = re.compile(r"\s+")

INDEX_SCHEMA: Final = pa.schema(
    [
        ("cik", pa.int64()),
        ("accession", pa.string()),
        ("form", pa.string()),
        ("items", pa.string()),
        ("filing_date", pa.date32()),
        ("acceptance_raw", pa.string()),
        ("acceptance_at", pa.timestamp("us", tz="UTC")),
    ]
)


def normalize_name(name: str) -> str:
    s = name.upper().replace("&", " AND ")
    s = _EDGAR_TAG.sub(" ", s)
    s = _SECURITY_TAIL.sub(" ", s)
    s = _NON_ALNUM.sub(" ", s)
    tokens = [t for t in _PUNCT_SPACE.split(s) if t]
    while tokens and tokens[-1] in _SUFFIX:
        tokens.pop()
    while tokens and tokens[0] == "THE":
        tokens.pop(0)
    return " ".join(tokens)


def load_lookup(text: str) -> dict[str, set[int]]:
    """`NAME:CIK:` lines → normalized name → CIKs."""
    out: dict[str, set[int]] = {}
    for line in text.splitlines():
        parts = line.rstrip(":").rsplit(":", 1)
        if len(parts) != 2 or not parts[1].strip().isdigit():
            continue
        key = normalize_name(parts[0])
        if key:
            out.setdefault(key, set()).add(int(parts[1]))
    return out


def current_map(payload: Mapping[str, Any]) -> dict[str, int]:
    return {
        str(v["ticker"]).upper().replace(".", "-").replace("/", "-"): int(v["cik_str"])
        for v in payload.values()
    }


def map_symbols(
    candidates: Iterable[tuple[str, str | None]],
    current: Mapping[str, int],
    lookup: Mapping[str, set[int]],
) -> list[dict[str, Any]]:
    """(symbol, name) → {symbol, cik, method, name_norm}. Current ticker map first (only
    trustworthy for names still listed), then exact normalized-name match."""
    rows = []
    for sym, name in candidates:
        norm = normalize_name(name) if name else ""
        cik: int | None = None
        method = "none"
        if sym in current:
            cik, method = current[sym], "current_ticker"
        elif norm and norm in lookup:
            hits = lookup[norm]
            if len(hits) == 1:
                cik, method = next(iter(hits)), "name_exact"
            else:
                method = "name_ambiguous"
        elif not name:
            method = "no_name"
        rows.append({"symbol": sym, "cik": cik, "method": method, "name_norm": norm})
    return rows


def _rows(cik: int, block: Mapping[str, Any]) -> list[dict[str, Any]]:
    acc = block.get("accessionNumber") or []
    items = block.get("items") or [""] * len(acc)
    out = []
    for i, a in enumerate(acc):
        raw = str(block["acceptanceDateTime"][i])
        out.append(
            {
                "cik": cik,
                "accession": str(a),
                "form": str(block["form"][i])[:20],
                "items": str(items[i] or ""),
                "filing_date": date.fromisoformat(str(block["filingDate"][i])),
                "acceptance_raw": raw[:40],
                "acceptance_at": parse_acceptance(raw),
            }
        )
    return out


def fetch_index(fetcher: SecFetcher, cik: int, covered_from: date) -> list[dict[str, Any]] | None:
    """Every filing of `cik` back to `covered_from` (recent block plus older pages that reach
    into the range). None when EDGAR has no submissions document for the CIK."""
    body = fetcher.get_json(SUBMISSIONS_URL.format(cik=cik))
    if not body:
        return None
    filings = body.get("filings") or {}
    rows = _rows(cik, filings.get("recent") or {})
    for page in filings.get("files") or []:
        if date.fromisoformat(page["filingTo"]) >= covered_from:
            older = fetcher.get_json(OLDER_URL.format(name=page["name"]))
            rows += _rows(cik, older or {})
    return [r for r in rows if r["filing_date"] >= covered_from]


def pull_index(
    fetcher: SecFetcher,
    ciks: Sequence[int],
    covered_from: date,
    log: Callable[[str], None] = print,
) -> tuple[pa.Table, pa.Table]:
    """(index table, per-CIK fetch log). Sequential, under the SEC rate limit."""
    rows: list[dict[str, Any]] = []
    fetched: list[dict[str, Any]] = []
    for n, cik in enumerate(sorted(set(ciks)), start=1):
        got = fetch_index(fetcher, cik, covered_from)
        fetched.append({"cik": cik, "found": got is not None, "filings": len(got or [])})
        rows.extend(got or [])
        if n % 200 == 0:
            log(f"filings: {n}/{len(set(ciks))} CIKs, {len(rows)} rows")
    return (
        pa.Table.from_pylist(rows, schema=INDEX_SCHEMA),
        pa.Table.from_pylist(
            fetched,
            schema=pa.schema([("cik", pa.int64()), ("found", pa.bool_()), ("filings", pa.int64())]),
        ),
    )
