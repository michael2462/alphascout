"""Historical symbol → CIK remedy from the SEC fails-to-deliver files (phase 1b, step 1).

SEC publishes CNS fails-to-deliver positions twice a month (`cnsfails{YYYYMM}{a|b}.zip`,
pipe-delimited: settlement date, CUSIP, symbol, quantity, description, price). A symbol with a
fails position on any settlement day appears with the issuer name in force on that day, which
gives a point-in-time symbol → CUSIP → name record for names the current ticker map no longer
carries.

Identity is never taken from the symbol or the name alone. A mapping is accepted only when
(1) the FTD record for the symbol overlaps the span of the symbol's member sessions in this
store, (2) the normalized name resolves to EDGAR filers, and (3) the candidate filer's own
submissions document confirms the name (current or former) and shows periodic or current
reports filed inside the span. Everything else stays unmapped with an explicit reason, and
every candidate decision is logged.
"""

import io
import json
import re
import zipfile
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Final

import pyarrow as pa

from app.research.filings import OLDER_URL, SUBMISSIONS_URL, SecFetcher
from app.shock import filings
from app.shock.store import ShockStore

FTD_URL: Final = "https://www.sec.gov/files/data/fails-deliver-data/{name}.zip"
INDEX_URL: Final = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"
_LINK: Final = re.compile(r"""href=["']([^"']*?cnsfails(\d{6})([ab])[^"']*?\.zip)["']""", re.I)
PERIODIC_FORMS: Final = frozenset(
    {
        "10-K",
        "10-K/A",
        "10-KT",
        "10-K405",
        "10-Q",
        "10-Q/A",
        "10-QT",
        "8-K",
        "8-K/A",
        "20-F",
        "20-F/A",
        "40-F",
        "40-F/A",
        "6-K",
        "6-K/A",
    }
)
OVERLAP_SLACK_DAYS: Final = 30  # FTD record vs member-session span
ACTIVITY_SLACK_DAYS: Final = 180  # filings vs member-session span
TRUNCATED_LEN: Final = 28  # FTD descriptions are cut at about 30 characters
MAX_CANDIDATES: Final = 8  # more name hits than this is ambiguity, not a lookup problem

NAMES_SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("cusip", pa.string()),
        ("description", pa.string()),
        ("first_date", pa.date32()),
        ("last_date", pa.date32()),
        ("days", pa.int32()),
    ]
)
MAP_SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("cik", pa.int64()),
        ("method", pa.string()),
        ("name_norm", pa.string()),
        ("cusip6", pa.string()),
        ("valid_from", pa.date32()),
        ("valid_to", pa.date32()),
        ("evidence", pa.string()),
    ]
)
LOG_SCHEMA: Final = pa.schema(
    [
        ("symbol", pa.string()),
        ("cusip6", pa.string()),
        ("description", pa.string()),
        ("name_norm", pa.string()),
        ("match_kind", pa.string()),
        ("cik", pa.int64()),
        ("name_ok", pa.bool_()),
        ("filings_in_span", pa.int32()),
        ("ticker_match", pa.bool_()),
        ("decision", pa.string()),
    ]
)

_FTD_TAIL: Final = frozenset(
    {
        "COM",
        "COMMON",
        "ORD",
        "ORDINARY",
        "SHS",
        "SH",
        "STK",
        "STOCK",
        "CL",
        "CLASS",
        "A",
        "B",
        "C",
        "NEW",
        "ADR",
        "ADS",
        "SPON",
        "SPONSORED",
        "PAR",
        "USD",
        "NPV",
        "REG",
        "DEL",
        "USA",
        "DE",
        "MD",
        "NV",
        "NEV",
        "NEVADA",
        "DELAWARE",
        "MARYLAND",
        "RTS",
        "INT",
        "BEN",
        "OF",
        "UNIT",
        "UNITS",
        "WT",
        "WTS",
        "PFD",
        "SER",
        "SERIES",
        "F",
        "(DE)",
        "(MD)",
    }
)
_PAREN: Final = re.compile(r"\([^)]*\)?")
_WORD: Final = re.compile(r"[A-Z0-9]+")
# FTD descriptions abbreviate; each entry lists the expansions tried (several when ambiguous).
_ABBREV: Final[dict[str, tuple[str, ...]]] = {
    "HLDGS": ("HOLDINGS",),
    "HLDG": ("HOLDING",),
    "HOLDGS": ("HOLDINGS",),
    "TR": ("TRUST",),
    "INDS": ("INDUSTRIES",),
    "IND": ("INDUSTRIES", "INDUSTRIAL"),
    "MGMT": ("MANAGEMENT",),
    "FIN": ("FINANCIAL", "FINANCE"),
    "FINL": ("FINANCIAL",),
    "SVCS": ("SERVICES",),
    "SVC": ("SERVICE", "SERVICES"),
    "BANCSHS": ("BANCSHARES",),
    "TECH": ("TECHNOLOGY", "TECHNOLOGIES"),
    "TECHS": ("TECHNOLOGIES",),
    "PHARMA": ("PHARMACEUTICALS", "PHARMACEUTICAL"),
    "ENTMT": ("ENTERTAINMENT",),
    "CMNTY": ("COMMUNITY",),
    "NATL": ("NATIONAL",),
    "AMERN": ("AMERICAN",),
    "AMER": ("AMERICAN", "AMERICA"),
    "PWR": ("POWER",),
    "RES": ("RESOURCES",),
    "PPTYS": ("PROPERTIES",),
    "PPTY": ("PROPERTY",),
    "RLTY": ("REALTY",),
    "MED": ("MEDICAL",),
    "SYS": ("SYSTEMS",),
    "PETE": ("PETROLEUM",),
    "EXPL": ("EXPLORATION",),
    "COMMUN": ("COMMUNICATIONS",),
    "ELEC": ("ELECTRIC", "ELECTRONICS"),
    "EQUIP": ("EQUIPMENT",),
    "MFG": ("MANUFACTURING",),
    "PRODS": ("PRODUCTS",),
    "CAP": ("CAPITAL",),
    "INVT": ("INVESTMENT",),
    "ACQ": ("ACQUISITION",),
    "UTD": ("UNITED",),
    "ASSOC": ("ASSOCIATES",),
    "BK": ("BANK",),
    "BKS": ("BANKS",),
    "CTR": ("CENTER",),
    "CTRS": ("CENTERS",),
    "DEV": ("DEVELOPMENT",),
    "INS": ("INSURANCE",),
    "MKTS": ("MARKETS",),
    "NETWK": ("NETWORK",),
    "COMWLTH": ("COMMONWEALTH",),
    "CONN": ("CONNECTICUT",),
    "BIOSCI": ("BIOSCIENCES",),
    "LABS": ("LABORATORIES",),
    "GRP": ("GROUP",),
    "INTL": ("INTERNATIONAL",),
    "ENVIR": ("ENVIRONMENTAL",),
    "TRANSN": ("TRANSPORTATION",),
    "TRANS": ("TRANSPORTATION", "TRANSPORT"),
    "ENGY": ("ENERGY",),
    "PTNRS": ("PARTNERS",),
    "SCI": ("SCIENCES", "SCIENTIFIC"),
    "GENL": ("GENERAL",),
    "HLTH": ("HEALTH",),
    "HLTHCARE": ("HEALTHCARE",),
    "SOLUTNS": ("SOLUTIONS",),
    "SOLNS": ("SOLUTIONS",),
    "WTR": ("WATER",),
    "STL": ("STEEL",),
    "RESTR": ("RESTAURANTS",),
    "RESTAURNTS": ("RESTAURANTS",),
    "MTLS": ("METALS",),
    "MINLS": ("MINERALS",),
    "CHEM": ("CHEMICAL", "CHEMICALS"),
    "AIRLS": ("AIRLINES",),
    "AIRL": ("AIRLINES",),
    "MTRS": ("MOTORS",),
    "FDS": ("FOODS",),
    "MATLS": ("MATERIALS",),
    "SVGS": ("SAVINGS",),
    "FNCL": ("FINANCIAL",),
    "CP": ("CORP",),
    "INTERNATL": ("INTERNATIONAL",),
    "CORPORATN": ("CORPORATION",),
    "BANCORPORATION": ("BANCORP",),
    "COMMUNS": ("COMMUNICATIONS",),
    "SEMICONDUCTR": ("SEMICONDUCTOR",),
    "SEMICOND": ("SEMICONDUCTOR",),
    "PRTNRS": ("PARTNERS",),
    "RESTAURANT": (),
    "BRDS": ("BRANDS",),
    "BRANDS": (),
    "APPAREL": (),
}
MAX_VARIANTS: Final = 12
# Tokens that mark a security which is not common equity (funds, notes, preferreds, units).
_NON_COMMON_MARKERS: Final = frozenset(
    {
        "FD",
        "FUND",
        "FUNDS",
        "ETF",
        "ETFS",
        "ETN",
        "ETNS",
        "ETRACS",
        "PFD",
        "PREF",
        "PREFERRED",
        "DEP",
        "DEPOSITARY",
        "DEPOSITRY",
        "UT",
        "UNIT",
        "UNITS",
        "WT",
        "WTS",
        "WARRANT",
        "WARRANTS",
        "NT",
        "NTS",
        "NOTE",
        "NOTES",
        "DEB",
        "DEBS",
        "DEBENTURE",
        "DEBENTURES",
        "BD",
        "BOND",
        "BONDS",
        "RT",
        "RTS",
        "RIGHT",
        "RIGHTS",
        "PORTFOLIO",
        "INDEX",
        "IDX",
        "IDXD",
        "ISHARES",
        "SPDR",
        "PROSHARES",
        "DIREXION",
        "WISDOMTREE",
        "VANECK",
    }
)


# -- files ------------------------------------------------------------------------------------


def file_names(start: date, end: date) -> list[str]:
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out += [f"cnsfails{y:04d}{m:02d}a", f"cnsfails{y:04d}{m:02d}b"]
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def parse_index(html: str) -> dict[str, str]:
    """`cnsfailsYYYYMM{a|b}` → absolute URL from the SEC archive page. A few files carry an
    extra suffix (`cnsfails201910a_0.zip`) or live in another folder, so the page is the
    authority, not the naming pattern."""
    out: dict[str, str] = {}
    for href, yyyymm, half in _LINK.findall(html):
        key = f"cnsfails{yyyymm}{half.lower()}"
        url = href if href.startswith("http") else "https://www.sec.gov" + href
        out.setdefault(key, url)
    return out


def parse(blob: bytes) -> list[tuple[date, str, str, str]]:
    """(settlement date, CUSIP, symbol, description) for every data line of one zip."""
    z = zipfile.ZipFile(io.BytesIO(blob))
    out: list[tuple[date, str, str, str]] = []
    for info in z.infolist():
        text = z.read(info.filename).decode("latin-1")
        for line in text.splitlines():
            parts = line.split("|")
            if len(parts) != 6 or not parts[0].strip().isdigit():
                continue
            d = parts[0].strip()
            try:
                day = date(int(d[:4]), int(d[4:6]), int(d[6:8]))
            except ValueError:
                continue
            out.append((day, parts[1].strip(), parts[2].strip(), parts[4].strip()))
    return out


def pull(
    store: ShockStore,
    get: Callable[[str], bytes],
    names: Sequence[str],
    urls: Mapping[str, str] | None = None,
    log: Callable[[str], None] = print,
) -> list[str]:
    """Raw zips under `filings/ftd/`, write-once. `get` applies the SEC user agent and pace.
    Returns the names the archive page does not list (skipped, reported)."""
    urls = urls or {}
    missing = []
    for n, name in enumerate(names, start=1):
        rel = f"filings/ftd/{name}.zip"
        if store.exists(rel):
            continue
        url = urls.get(name) if urls else FTD_URL.format(name=name)
        if url is None:
            missing.append(name)
            continue
        store.write_bytes(rel, get(url), url=url)
        if n % 24 == 0:
            log(f"ftd: {n}/{len(names)} files")
    return missing


def build_names(store: ShockStore, rel: str = "filings/ftd_names.parquet") -> None:
    """One row per (symbol, CUSIP, description) with its first and last settlement date."""
    if store.exists(rel):
        return
    agg: dict[tuple[str, str, str], list[Any]] = {}
    for p in sorted((store.root / "filings" / "ftd").glob("*.zip")):
        for day, cusip, sym, desc in parse(p.read_bytes()):
            key = (sym, cusip, desc)
            cur = agg.get(key)
            if cur is None:
                agg[key] = [day, day, 1]
            else:
                cur[0], cur[1], cur[2] = min(cur[0], day), max(cur[1], day), cur[2] + 1
    rows = [
        {
            "symbol": k[0],
            "cusip": k[1],
            "description": k[2],
            "first_date": v[0],
            "last_date": v[1],
            "days": v[2],
        }
        for k, v in sorted(agg.items())
    ]
    store.write_table(rel, pa.Table.from_pylist(rows, schema=NAMES_SCHEMA))


# -- names ------------------------------------------------------------------------------------


def normalize_description(desc: str) -> str:
    s = _PAREN.sub(" ", desc.upper())
    norm = filings.normalize_name(s)
    tokens = norm.split()
    while tokens and (tokens[-1] in _FTD_TAIL or tokens[-1] in filings._SUFFIX):
        tokens.pop()
    return " ".join(tokens)


_PAR_TOKEN: Final = re.compile(r"(USD|EUR|GBP|CAD|CHF)?\d+([.,]\d+)?[A-Z]?|\d+P")


def _strip_tails(tokens: list[str]) -> str:
    """Drop trailing security descriptors, corporate suffixes and par-value fragments
    (`USD0 01`). Applied to both the FTD description and the EDGAR name, so the comparison is
    symmetric."""
    tokens = list(tokens)
    while tokens and (
        tokens[-1] in _FTD_TAIL
        or tokens[-1] in filings._SUFFIX
        or (len(tokens) > 1 and _PAR_TOKEN.fullmatch(tokens[-1]))
    ):
        tokens.pop()
    return " ".join(tokens)


def normalize_filer_name(name: str) -> str:
    """EDGAR-side normalisation for FTD matching: the phase-1a normaliser plus the tails."""
    return _strip_tails(filings.normalize_name(name).split())


def description_variants(desc: str) -> list[str]:
    """Normalized forms of an FTD description: as written, then with abbreviations expanded
    (every combination when a token is ambiguous, capped), each with security and corporate
    tails stripped. The first element is `normalize_description(desc)`."""
    base = filings.normalize_name(_PAREN.sub(" ", desc.upper())).split()
    variants: list[list[str]] = [[]]
    for tok in base:
        options = (tok, *_ABBREV.get(tok, ()))
        variants = [[*v, o] for v in variants for o in options][:MAX_VARIANTS]
    out: list[str] = []
    for v in variants:
        s = _strip_tails(v)
        if s and s not in out:
            out.append(s)
    return out


def is_truncated(desc: str) -> bool:
    return len(desc.strip()) >= TRUNCATED_LEN


def is_non_common(desc: str) -> bool:
    """Funds, ETF/ETNs, preferreds, depositary shares, units, warrants, rights and debt, as
    the FTD description marks them. Trusts alone are not marked (REITs are trusts)."""
    return any(t in _NON_COMMON_MARKERS for t in _WORD.findall(_PAREN.sub(" ", desc.upper())))


class NameIndex:
    """Exact and prefix lookup over EDGAR's normalized historical names."""

    def __init__(self, lookup: Mapping[str, set[int]]) -> None:
        """`lookup` maps phase-1a normalized names to CIKs; keys are re-normalized with the
        FTD tails so both sides of the comparison use the same rule."""
        merged: dict[str, set[int]] = {}
        for key, ciks in lookup.items():
            k2 = _strip_tails(key.split())
            if k2:
                merged.setdefault(k2, set()).update(ciks)
        self._lookup = merged
        self._keys = sorted(merged)

    def exact(self, norm: str) -> set[int]:
        return set(self._lookup.get(norm, ()))

    def prefix(self, norm: str) -> set[int]:
        out: set[int] = set()
        i = bisect_left(self._keys, norm)
        while i < len(self._keys) and self._keys[i].startswith(norm):
            out |= self._lookup[self._keys[i]]  # truncation can cut a word: plain prefix
            i += 1
        return out


def match_name(norm: str, truncated: bool, index: NameIndex) -> tuple[set[int], str]:
    if not norm:
        return set(), "none"
    hits = index.exact(norm)
    if hits:
        return hits, "exact"
    if truncated and len(norm) >= 8:
        hits = index.prefix(norm)
        if hits:
            return hits, "prefix"
    return set(), "none"


def match_description(desc: str, index: NameIndex) -> tuple[set[int], str, str]:
    """(CIKs, kind, variant): exact hits over every variant first; a plain prefix over the
    variants (and, since truncation can cut mid-word, each variant minus its last token) only
    when the description is truncated."""
    truncated = is_truncated(desc)
    variants = description_variants(desc)
    hits: set[int] = set()
    used = ""
    for v in variants:
        h = index.exact(v)
        if h:
            hits |= h
            used = used or v
    if hits:
        return hits, "exact", used
    if truncated:
        probes = list(variants) + [
            _strip_tails(v.split()[:-1]) for v in variants if len(v.split()) >= 3
        ]
        for v in probes:
            if len(v) < 8:
                continue
            h = index.prefix(v)
            if h:
                hits |= h
                used = used or v
        if hits:
            return hits, "prefix", used
    return set(), "none", variants[0] if variants else ""


def _name_matches(candidate_norm: str, norm: str, truncated: bool) -> bool:
    if not candidate_norm or not norm:
        return False
    if candidate_norm == norm:
        return True
    return truncated and candidate_norm.startswith(norm)


def _filer_name_ok(norms: set[str], descriptions: Sequence[str]) -> bool:
    for d in descriptions:
        truncated = is_truncated(d)
        probes = description_variants(d)
        if truncated:
            probes += [_strip_tails(v.split()[:-1]) for v in probes if len(v.split()) >= 3]
        if any(_name_matches(n, v, truncated) for n in norms for v in probes if v):
            return True
    return False


# -- issuer groups ----------------------------------------------------------------------------


@dataclass
class IssuerGroup:
    cusip6: str
    description: str  # the latest description seen for the issuer
    first: date
    last: date
    descriptions: list[str] = field(default_factory=list)


def issuer_groups(
    rows: Iterable[Mapping[str, Any]], span_start: date, span_end: date
) -> list[IssuerGroup]:
    """FTD records of one symbol that overlap its member span, grouped by CUSIP issuer prefix
    (the first six characters identify the issuer; name changes keep it, ticker reuse by
    another company does not)."""
    lo = span_start - timedelta(days=OVERLAP_SLACK_DAYS)
    hi = span_end + timedelta(days=OVERLAP_SLACK_DAYS)
    groups: dict[str, IssuerGroup] = {}
    latest: dict[str, date] = {}
    for r in sorted(rows, key=lambda r: (r["first_date"], r["last_date"])):
        if r["last_date"] < lo or r["first_date"] > hi:
            continue
        key = str(r["cusip"])[:6]
        g = groups.get(key)
        if g is None:
            g = groups[key] = IssuerGroup(key, r["description"], r["first_date"], r["last_date"])
            latest[key] = r["last_date"]
        g.first, g.last = min(g.first, r["first_date"]), max(g.last, r["last_date"])
        if r["description"] not in g.descriptions:
            g.descriptions.append(r["description"])
        if r["last_date"] >= latest[key]:
            latest[key], g.description = r["last_date"], r["description"]
    return sorted(groups.values(), key=lambda g: g.first)


# -- verification -----------------------------------------------------------------------------


def fetch_submissions(
    fetcher: SecFetcher, cik: int, covered_from: date
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """The submissions document and every filing row back to `covered_from`."""
    body = fetcher.get_json(SUBMISSIONS_URL.format(cik=cik))
    if not body:
        return None
    sub = body.get("filings") or {}
    rows = filings._rows(cik, sub.get("recent") or {})
    for page in sub.get("files") or []:
        if date.fromisoformat(page["filingTo"]) >= covered_from:
            older = fetcher.get_json(OLDER_URL.format(name=page["name"]))
            rows += filings._rows(cik, older or {})
    return body, [r for r in rows if r["filing_date"] >= covered_from]


def verify(
    body: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    symbol: str,
    group: IssuerGroup,
    span: tuple[date, date],
) -> dict[str, Any]:
    """Does this filer's own record support the identity? Name (current or former) must match
    one of the group's descriptions, and periodic or current reports must exist inside the
    member span (with slack). The current ticker list is recorded as evidence only."""
    names = [str(body.get("name") or "")] + [
        str(f.get("name") or "") for f in body.get("formerNames") or []
    ]
    norms = {normalize_filer_name(n) for n in names if n}
    name_ok = _filer_name_ok(norms, group.descriptions)
    lo = span[0] - timedelta(days=ACTIVITY_SLACK_DAYS)
    hi = span[1] + timedelta(days=ACTIVITY_SLACK_DAYS)
    in_span = sum(1 for r in rows if r["form"] in PERIODIC_FORMS and lo <= r["filing_date"] <= hi)
    tickers = {str(t).upper() for t in body.get("tickers") or []}
    return {
        "name_ok": name_ok,
        "filings_in_span": in_span,
        "ticker_match": symbol in tickers,
        "ok": name_ok and in_span > 0,
    }


# -- remap ------------------------------------------------------------------------------------


Fetch = Callable[[int], tuple[dict[str, Any], list[dict[str, Any]]] | None]


def remap(
    spans: Mapping[str, tuple[date, date]],
    ftd_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    index: NameIndex,
    fetch: Fetch,
    log: Callable[[str], None] = print,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(map rows, decision log, filing rows of verified CIKs) for the unmapped symbols."""
    maps: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []
    cache: dict[int, tuple[dict[str, Any], list[dict[str, Any]]] | None] = {}
    verified_ciks: set[int] = set()

    def fetched(cik: int) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        if cik not in cache:
            cache[cik] = fetch(cik)
        return cache[cik]

    for n, (sym, span) in enumerate(sorted(spans.items()), start=1):
        groups = issuer_groups(ftd_rows.get(sym, ()), *span)
        if not groups:
            maps.append(_row(sym, None, "ftd_no_record", "", None, None, None, {}))
            continue
        many = len(groups) > 1
        for g in groups:
            vf = g.first - timedelta(days=OVERLAP_SLACK_DAYS) if many else None
            vt = g.last + timedelta(days=OVERLAP_SLACK_DAYS) if many else None
            if any(is_non_common(d) for d in g.descriptions):
                norm = normalize_description(g.description)
                logs.append(_log(sym, g, norm, "none", None, None, "non_common_security"))
                maps.append(_row(sym, None, "ftd_non_common", norm, g.cusip6, vf, vt, {}))
                continue
            cands, kind, norm = match_description(g.description, index)
            if not cands:
                logs.append(_log(sym, g, norm, kind, None, None, "no_name_match"))
                maps.append(_row(sym, None, "ftd_no_name_match", norm, g.cusip6, vf, vt, {}))
                continue
            if len(cands) > MAX_CANDIDATES:
                logs.append(_log(sym, g, norm, kind, None, None, "too_many_candidates"))
                maps.append(_row(sym, None, "ftd_ambiguous", norm, g.cusip6, vf, vt, {}))
                continue
            passing: list[tuple[int, dict[str, Any]]] = []
            for cik in sorted(cands):
                got = fetched(cik)
                if got is None:
                    logs.append(_log(sym, g, norm, kind, cik, None, "no_submissions"))
                    continue
                v = verify(got[0], got[1], sym, g, span)
                logs.append(_log(sym, g, norm, kind, cik, v, "pass" if v["ok"] else "fail"))
                if v["ok"]:
                    passing.append((cik, v))
            if len(passing) > 1:
                by_ticker = [p for p in passing if p[1]["ticker_match"]]
                passing = by_ticker if len(by_ticker) == 1 else passing
            if len(passing) == 1:
                cik, v = passing[0]
                method = "ftd_name_verified" if kind == "exact" else "ftd_prefix_verified"
                maps.append(_row(sym, cik, method, norm, g.cusip6, vf, vt, {**v, "match": kind}))
                if cik not in verified_ciks:
                    verified_ciks.add(cik)
                    got = fetched(cik)
                    index_rows += got[1] if got else []
            elif passing:
                maps.append(_row(sym, None, "ftd_ambiguous", norm, g.cusip6, vf, vt, {}))
            else:
                maps.append(_row(sym, None, "ftd_name_unverified", norm, g.cusip6, vf, vt, {}))
        if n % 200 == 0:
            log(f"ftd remap: {n}/{len(spans)} symbols, {len(verified_ciks)} CIKs verified")
    return maps, logs, index_rows


def _row(
    sym: str,
    cik: int | None,
    method: str,
    norm: str,
    cusip6: str | None,
    vf: date | None,
    vt: date | None,
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "symbol": sym,
        "cik": cik,
        "method": method,
        "name_norm": norm,
        "cusip6": cusip6,
        "valid_from": vf,
        "valid_to": vt,
        "evidence": json.dumps(dict(evidence), sort_keys=True, default=str),
    }


def _log(
    sym: str,
    g: IssuerGroup,
    norm: str,
    kind: str,
    cik: int | None,
    v: Mapping[str, Any] | None,
    decision: str,
) -> dict[str, Any]:
    return {
        "symbol": sym,
        "cusip6": g.cusip6,
        "description": g.description,
        "name_norm": norm,
        "match_kind": kind,
        "cik": cik,
        "name_ok": None if v is None else bool(v["name_ok"]),
        "filings_in_span": None if v is None else int(v["filings_in_span"]),
        "ticker_match": None if v is None else bool(v["ticker_match"]),
        "decision": decision,
    }
