"""Fail-closed validation of a Claude answer against the bundle it was given.

Any failure makes the gate `insufficient_data` (no trade). Claude may not write market-data
values: digits are forbidden in prose, and metrics are referenced as (item_id, field) pointers
that must exist (and not be missing) in the bundle; the code fills in the values.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.research.schema import MAX_CLAIMS, MAX_STATEMENT, MAX_SUMMARY, GateOutput

DIGIT = re.compile(r"\d")
URL = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(com|net|org|io|gov|co)\b)", re.IGNORECASE)

# Reason codes, in the order they are checked.
SCHEMA_INVALID = "schema_invalid"
REFUSED_OR_TRUNCATED = "refused_or_truncated"
INVALID_CITATION = "invalid_citation"
INVALID_METRIC_FIELD = "invalid_metric_field"
UNSUPPORTED_NUMBER = "unsupported_number"
URL_IN_OUTPUT = "url_in_output"
MISSING_EVIDENCE = "missing_evidence"


@dataclass(frozen=True)
class Validation:
    output: GateOutput | None
    errors: list[str] = field(default_factory=list)  # "code: detail"

    @property
    def ok(self) -> bool:
        return self.output is not None and not self.errors

    @property
    def reason(self) -> str | None:
        return self.errors[0].split(":", 1)[0] if self.errors else None


def bundle_fields(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {it["id"]: it.get("fields", {}) for it in bundle["items"]}


def validate(raw_text: str | None, stop_reason: str | None, bundle: dict[str, Any]) -> Validation:
    if stop_reason != "end_turn":
        return Validation(None, [f"{REFUSED_OR_TRUNCATED}: stop_reason={stop_reason}"])
    try:
        out = GateOutput.model_validate(json.loads(raw_text or ""))
    except (json.JSONDecodeError, ValidationError) as exc:
        return Validation(None, [f"{SCHEMA_INVALID}: {type(exc).__name__}"])

    errors: list[str] = []
    items = bundle_fields(bundle)
    ids = set(items)

    if len(out.claims) > MAX_CLAIMS:
        errors.append(f"{SCHEMA_INVALID}: {len(out.claims)} claims")
    if len(out.summary) > MAX_SUMMARY:
        errors.append(f"{SCHEMA_INVALID}: summary too long")
    for c in out.claims:
        if len(c.statement) > MAX_STATEMENT:
            errors.append(f"{SCHEMA_INVALID}: statement too long")

    cited = [*out.catalyst.evidence_ids]
    for f in out.risk_flags:
        cited += f.evidence_ids
    for c in out.claims:
        cited += c.evidence_ids
        for m in c.metrics:
            cited.append(m.item_id)
    for cid in cited:
        if cid not in ids:
            errors.append(f"{INVALID_CITATION}: {cid!r}")

    for c in out.claims:
        for m in c.metrics:
            fields = items.get(m.item_id)
            if fields is not None and (m.field not in fields or fields[m.field] is None):
                errors.append(f"{INVALID_METRIC_FIELD}: {m.item_id}.{m.field}")

    texts = [out.summary, *(c.statement for c in out.claims)]
    if any(DIGIT.search(t) for t in texts):
        errors.append(f"{UNSUPPORTED_NUMBER}: digit in prose")
    blob = json.dumps(out.model_dump())
    if URL.search(blob):
        errors.append(f"{URL_IN_OUTPUT}: url")

    if out.verdict in ("pass", "reject") and not any(c.evidence_ids for c in out.claims):
        errors.append(f"{MISSING_EVIDENCE}: {out.verdict} without cited claims")
    if out.catalyst.type != "none" and not out.catalyst.evidence_ids:
        errors.append(f"{MISSING_EVIDENCE}: catalyst without evidence")
    if any(not f.evidence_ids for f in out.risk_flags):
        errors.append(f"{MISSING_EVIDENCE}: risk flag without evidence")
    if any(not c.evidence_ids for c in out.claims):
        errors.append(f"{MISSING_EVIDENCE}: claim without evidence")

    order = [
        SCHEMA_INVALID,
        INVALID_CITATION,
        INVALID_METRIC_FIELD,
        UNSUPPORTED_NUMBER,
        URL_IN_OUTPUT,
        MISSING_EVIDENCE,
    ]
    errors.sort(key=lambda e: order.index(e.split(":", 1)[0]))
    return Validation(out, errors)
