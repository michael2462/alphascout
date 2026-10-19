"""Blind bundles: the company is masked as SUBJECT and calendar dates are masked, so Claude is
less able to recall what actually happened next (it can still recognize events from content;
the contamination probe measures how often). The mask map is stored, never sent."""

import hashlib
import json
import re
from dataclasses import dataclass

SUBJECT = "SUBJECT"

_DESCRIPTORS = re.compile(
    r"\s*(,\s*)?(class [a-z]\b.*|common stock.*|ordinary shares.*|american depositary.*|"
    r"depositary shares.*|common shares.*|\bads\b.*|\badr\b.*|units?\b.*|shares of beneficial.*)$",
    re.IGNORECASE,
)
_SUFFIXES = re.compile(
    r"(,?\s+(inc\.?|incorporated|corporation|corp\.?|co\.?|company|ltd\.?|limited|plc|n\.v\.|"
    r"s\.a\.|ag|se|holdings?|group|l\.p\.|lp|llc|trust))+\s*$",
    re.IGNORECASE,
)
_MONTHS = (
    r"(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t(ember)?)?|"
    r"oct(ober)?|nov(ember)?|dec(ember)?)"
)
DATE_PATTERNS = (
    (re.compile(rf"\b{_MONTHS}\.?\s+\d{{1,2}}(st|nd|rd|th)?\b,?", re.IGNORECASE), "[DATE]"),
    (re.compile(r"\b\d{1,2}/\d{1,2}(/\d{2,4})?\b"), "[DATE]"),
    (re.compile(r"\b(19|20)\d{2}\b"), "[YEAR]"),
    (re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I), "[DAY]"),
)


@dataclass(frozen=True)
class Mask:
    symbol: str
    aliases: tuple[str, ...]  # longest first

    @property
    def mask_hash(self) -> str:
        blob = json.dumps({"symbol": self.symbol, "aliases": self.aliases}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def apply(self, text: str) -> str:
        out = text
        for alias in self.aliases:
            out = re.sub(rf"(?<![\w$]){re.escape(alias)}(?!\w)", SUBJECT, out, flags=re.IGNORECASE)
        # Ticker forms: $AAPL, NASDAQ:AAPL, (AAPL), and the bare uppercase ticker.
        t = re.escape(self.symbol)
        out = re.sub(rf"\$?\b(?:[A-Z]+:\s*)?{t}\b", SUBJECT, out)
        for rx, repl in DATE_PATTERNS:
            out = rx.sub(repl, out)
        return out


# A leading word of a multi-word name is masked on its own ("Ford" for "Ford Motor Company")
# unless it is generic enough to appear in unrelated headlines.
GENERIC_FIRST_WORDS = frozenset(
    (
        "advanced",
        "american",
        "applied",
        "arch",
        "atlantic",
        "baker",
        "banco",
        "bank",
        "best",
        "block",
        "boston",
        "british",
        "canadian",
        "capital",
        "carrier",
        "central",
        "charles",
        "china",
        "circle",
        "citizens",
        "community",
        "cooper",
        "crown",
        "delta",
        "digital",
        "dominion",
        "east",
        "eastern",
        "edison",
        "edwards",
        "energy",
        "expand",
        "fifth",
        "financial",
        "first",
        "flex",
        "general",
        "global",
        "great",
        "greenland",
        "health",
        "healthcare",
        "home",
        "huntington",
        "interactive",
        "international",
        "james",
        "kinder",
        "liberty",
        "life",
        "medical",
        "monster",
        "nasdaq",
        "national",
        "new",
        "north",
        "northern",
        "norwegian",
        "old",
        "pacific",
        "penguin",
        "public",
        "pure",
        "real",
        "realty",
        "regions",
        "rocket",
        "royal",
        "south",
        "southern",
        "southwest",
        "strive",
        "sun",
        "sunbelt",
        "super",
        "texas",
        "toast",
        "tractor",
        "trade",
        "united",
        "unity",
        "us",
        "usa",
        "viking",
        "wells",
        "west",
        "western",
        "williams",
        "world",
    )
)


def build_mask(symbol: str, name: str) -> Mask:
    """Aliases from the asset name: the full name without share-class descriptors, the core
    name without corporate suffixes or a leading "The", and a distinctive leading word (for
    example "Ford Motor Company Common Stock" -> "Ford Motor Company", "Ford Motor", "Ford";
    "The Kroger Co. Common Stock" -> "The Kroger Co.", "Kroger")."""
    full = _DESCRIPTORS.sub("", name).strip(" ,")
    core = re.sub(r"^the\s+", "", _SUFFIXES.sub("", full).strip(" ,"), flags=re.IGNORECASE)
    aliases = {a for a in (full, core) if len(a) >= 3}
    words = core.split()
    first = words[0].strip(".,") if words else ""
    if (
        len(words) >= 2
        and len(first) >= 4
        and first.isalpha()
        and first.lower() not in GENERIC_FIRST_WORDS
    ):
        aliases.add(first)
    alt = core.replace("&", "and")
    if alt != core and len(alt) >= 3:
        aliases.add(alt)
    return Mask(symbol.upper(), tuple(sorted(aliases, key=lambda a: (-len(a), a))))
