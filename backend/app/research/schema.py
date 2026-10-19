"""The structured output Claude must return (mirrors prompt/orb_gate_v1.schema.json). Length
limits are enforced here, not in the API schema, so a violation fails closed in validation."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Verdict = Literal["pass", "reject", "insufficient_data"]
CatalystType = Literal[
    "earnings_results",
    "guidance",
    "analyst_action",
    "product_or_contract",
    "mna_target",
    "mna_acquirer",
    "offering_or_dilution",
    "legal_regulatory",
    "management_change",
    "macro_or_sector",
    "other",
    "none",
]
RiskFlag = Literal[
    "offering_or_dilution",
    "binary_event_today",
    "mna_pinned",
    "trading_halt",
    "negative_guidance",
    "legal_regulatory",
    "going_concern",
    "other",
]
Stance = Literal["supports_long", "against_long", "neutral"]

MAX_STATEMENT = 240
MAX_SUMMARY = 400
MAX_CLAIMS = 8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Catalyst(_Strict):
    type: CatalystType
    evidence_ids: list[str]


class Flag(_Strict):
    flag: RiskFlag
    evidence_ids: list[str]


class MetricRef(_Strict):
    item_id: str
    field: str


class Claim(_Strict):
    statement: str
    stance: Stance
    evidence_ids: list[str]
    metrics: list[MetricRef]


class GateOutput(_Strict):
    verdict: Verdict
    catalyst: Catalyst
    risk_flags: list[Flag]
    claims: list[Claim]
    confidence: Literal["low", "medium", "high"]
    recognized_subject: bool
    summary: str


class ProbeOutput(_Strict):
    guess_ticker: str
    guess_company: str
    guess_date: str
    confidence: Literal["none", "low", "medium", "high"]
