"""Candidate symbol enumeration (phase 1a, step 1).

Sources, each recorded per symbol: the active and inactive Alpaca asset masters, symbols named
in Alpaca corporate-action records, and symbols tagged in news (added after the news pull).
The asset master misses most delistings before 2018 and after 2022 (measured 2026-10-19), so
enumeration from several sources is the point, and the residual gap is reported, not hidden.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa

from app.shock.config import LISTED_EXCHANGES, PLAIN_SYMBOL

_PLAIN = re.compile(PLAIN_SYMBOL)
# Name fragments that mark instruments the study excludes (not common stock or ADR).
NON_COMMON = re.compile(
    r"warrant|\bunits?\b|\betfs?\b|\betns?\b|preferred|\bpfd\b|\bnotes?\b|%|\btrust\b|\bfund\b"
    r"|acquisition|\bspac\b|\brights?\b|\bcontra\b|\besc\b|tender|\bcvr\b|\bwts\b|debenture"
    r"|\bdepositary\b.*\b(?:pref|share representing)|\bbond\b|\bindex\b|\bportfolio\b"
    r"|\bcapital corp\b|\bbancorp\b.*\bdepositary\b",
    re.I,
)


@dataclass
class Candidate:
    symbol: str
    name: str | None = None
    exchange: str | None = None
    sources: set[str] = field(default_factory=set)
    status: str | None = None  # active | inactive | None (not in the asset master)
    tradable: bool | None = None

    @property
    def plain(self) -> bool:
        return bool(_PLAIN.match(self.symbol))

    @property
    def listed(self) -> bool | None:
        return None if self.exchange is None else self.exchange in LISTED_EXCHANGES

    @property
    def non_common(self) -> bool | None:
        return None if not self.name else bool(NON_COMMON.search(self.name))

    @property
    def nameless(self) -> bool:
        """Known only from corporate actions or news tags: no master record, no name."""
        return self.status is None and not self.name

    @property
    def nameless_ok(self) -> bool:
        """A nameless five-letter symbol is kept only with a class-share fifth letter (A, B, K);
        the other Nasdaq fifth-letter conventions mark funds (X), foreign OTC (F), ADR (Y),
        bankruptcy (Q), warrants (W), units (U), rights (R), preferred (P) and when-issued (V)."""
        return len(self.symbol) <= 4 or self.symbol[4] in "ABK"

    @property
    def eligible(self) -> bool:
        """Plain symbol, not known to be OTC-only, not known to be a non-common instrument, and
        for nameless symbols a fifth letter that does not mark a non-common instrument."""
        return (
            self.plain
            and self.listed is not False
            and self.non_common is not True
            and (not self.nameless or self.nameless_ok)
        )


def from_assets(assets: Iterable[Mapping[str, Any]], status: str) -> dict[str, Candidate]:
    out: dict[str, Candidate] = {}
    for a in assets:
        sym = str(a.get("symbol") or "")
        if not sym:
            continue
        c = out.get(sym) or Candidate(symbol=sym)
        c.name = c.name or (str(a.get("name") or "") or None)
        c.exchange = c.exchange or (str(a.get("exchange") or "") or None)
        c.sources.add(f"assets_{status}")
        c.status = status if c.status is None or status == "active" else c.status
        if a.get("tradable") is not None:
            c.tradable = bool(a.get("tradable")) if c.tradable is None else c.tradable
        out[sym] = c
    return out


def merge(*groups: Mapping[str, Candidate]) -> dict[str, Candidate]:
    """Union by symbol. Active-master fields win over inactive ones; names and exchanges fill
    in from any source that has them."""
    out: dict[str, Candidate] = {}
    for g in groups:
        for sym, c in g.items():
            if sym not in out:
                out[sym] = Candidate(sym, c.name, c.exchange, set(c.sources), c.status, c.tradable)
                continue
            o = out[sym]
            o.sources |= c.sources
            if o.status != "active" and c.status == "active":
                o.status, o.name, o.exchange, o.tradable = (
                    c.status,
                    c.name or o.name,
                    c.exchange or o.exchange,
                    c.tradable,
                )
            else:
                o.name, o.exchange = o.name or c.name, o.exchange or c.exchange
                o.status = o.status or c.status
                o.tradable = o.tradable if o.tradable is not None else c.tradable
    return out


def corporate_action_symbols(payload: Mapping[str, Any]) -> dict[str, set[str]]:
    """Every symbol-valued field in a corporate-actions response (old/new/acquirer/acquiree),
    by action type, so the coverage report can say which records contributed a symbol."""
    by_type: dict[str, set[str]] = {}
    for kind, rows in payload.items():
        for row in rows or []:
            for k, v in row.items():
                if k.endswith("symbol") and isinstance(v, str) and v:
                    by_type.setdefault(str(kind), set()).add(v)
    return by_type


def from_symbols(symbols: Iterable[str], source: str) -> dict[str, Candidate]:
    return {s: Candidate(symbol=s, sources={source}) for s in symbols}


def to_table(cands: Mapping[str, Candidate]) -> pa.Table:
    rows = sorted(cands.values(), key=lambda c: c.symbol)
    return pa.table(
        {
            "symbol": [c.symbol for c in rows],
            "name": [c.name for c in rows],
            "exchange": [c.exchange for c in rows],
            "status": [c.status for c in rows],
            "tradable": [c.tradable for c in rows],
            "sources": [sorted(c.sources) for c in rows],
            "plain": [c.plain for c in rows],
            "listed": [c.listed for c in rows],
            "non_common": [c.non_common for c in rows],
            "nameless": [c.nameless for c in rows],
            "eligible": [c.eligible for c in rows],
        }
    )
