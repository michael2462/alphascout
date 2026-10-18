"""The research-gate contract seen by strategy code (backtest engine and the future live
runtime). The gate is decided before the open, once per symbol and session; a signal may only
be taken when its symbol-day gate is PASS. Strategy A uses no gate."""

from datetime import date
from typing import Final, Protocol

PASS: Final = "pass"  # noqa: S105 - a gate value, not a secret
REJECT: Final = "reject"
INSUFFICIENT: Final = "insufficient_data"
GATES: Final = (PASS, REJECT, INSUFFICIENT)


class SignalGate(Protocol):
    def decide(self, symbol: str, session: date) -> str:
        """PASS, REJECT or INSUFFICIENT for this symbol-day. Never blocks on I/O."""
        ...


class StaticGate:
    """A precomputed gate (dictionary lookup). Missing keys raise: a gated simulation must
    never silently treat an unknown verdict as anything."""

    def __init__(self, decisions: dict[tuple[str, date], str]) -> None:
        self.decisions = decisions
        self.requested: set[tuple[str, date]] = set()

    def decide(self, symbol: str, session: date) -> str:
        key = (symbol, session)
        self.requested.add(key)
        return self.decisions[key]


class RecordingGate:
    """Records which symbol-days a simulation asks for. Unknown keys are reported as missing
    (and blocked for this pass) so the caller can fetch them and simulate again until no key
    is missing (a deterministic fixed point)."""

    def __init__(self, decisions: dict[tuple[str, date], str]) -> None:
        self.decisions = decisions
        self.missing: set[tuple[str, date]] = set()

    def decide(self, symbol: str, session: date) -> str:
        key = (symbol, session)
        if key not in self.decisions:
            self.missing.add(key)
            return INSUFFICIENT
        return self.decisions[key]
