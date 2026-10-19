"""The only module that talks to Anthropic.

Requests carry no tools (so no web search or any other tool can run), a pinned model, effort
and token cap, the versioned system prompt (prompt-cached) and the JSON-schema output format.
Every call records usage, cost (dated price table), latency, served model, request id and stop
reason. A `Budget` is checked before each call: a run that would exceed it aborts instead of
degrading.

Verified against anthropic==1.15.0: `messages.create(output_config={"effort": ..., "format":
{"type": "json_schema", "schema": ...}}, thinking={"type": "adaptive"})`; `usage` has
input/output/cache tokens and `output_tokens_details`; Message Batches take the same params.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import anthropic

from app.research.config import PROMPT_DIR
from app.research.pricing import PRICE_VERSION, call_cost

OUTPUT_TOKEN_PRICE_CEILING = Decimal("20") / Decimal(1_000_000)
INPUT_TOKEN_PRICE_CEILING = Decimal("5") / Decimal(1_000_000)


class BudgetExhausted(RuntimeError):
    """The next call could exceed the approved budget; the run stops."""


class ResearchApiError(RuntimeError):
    pass


class Budget:
    """Thread-safe spend guard for one budget scope. Each call reserves its worst case (full
    prompt plus max_tokens of output) before it is sent and settles to the actual cost after."""

    def __init__(self, scope: str, limit_usd: Decimal, already_spent: Decimal) -> None:
        self.scope, self.limit = scope, limit_usd
        self.spent = already_spent
        self.reserved = Decimal(0)
        self._lock = threading.Lock()

    def reserve(self, worst_case: Decimal) -> None:
        with self._lock:
            if self.spent + self.reserved + worst_case > self.limit:
                raise BudgetExhausted(
                    f"budget {self.scope}: spent {self.spent:.4f} + in flight "
                    f"{self.reserved:.4f} + next {worst_case:.4f} > limit {self.limit:.2f} USD"
                )
            self.reserved += worst_case

    def settle(self, worst_case: Decimal, actual: Decimal) -> None:
        with self._lock:
            self.reserved -= worst_case
            self.spent += actual


@dataclass(frozen=True)
class CallResult:
    status: str  # "ok" | "error"
    text: str | None
    stop_reason: str | None
    model_served: str | None
    request_id: str | None
    usage: dict[str, Any]
    cost_usd: Decimal
    latency_ms: int | None
    response: dict[str, Any] | None
    error: str | None = None
    batch_id: str | None = None


def load_prompt(prompt_file: str, schema_file: str) -> tuple[str, dict[str, Any]]:
    return (
        (PROMPT_DIR / prompt_file).read_text(encoding="utf-8"),
        json.loads((PROMPT_DIR / schema_file).read_text(encoding="utf-8")),
    )


def build_params(
    model: str,
    effort: str,
    max_tokens: int,
    system_prompt: str,
    schema: dict[str, Any],
    bundle_payload: dict[str, Any],
) -> dict[str, Any]:
    """The complete request. Deliberately no `tools` and no `tool_choice`."""
    return {
        "model": model,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}],
        "messages": [
            {
                "role": "user",
                "content": json.dumps(bundle_payload, ensure_ascii=False, separators=(",", ":")),
            }
        ],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    }


def worst_case_cost(params: dict[str, Any]) -> Decimal:
    chars = len(json.dumps(params))
    return (
        Decimal(chars) / 3 * INPUT_TOKEN_PRICE_CEILING
        + Decimal(params["max_tokens"]) * OUTPUT_TOKEN_PRICE_CEILING
    )


def _text(message: dict[str, Any]) -> str:
    return "".join(b.get("text", "") for b in message.get("content", []) if b.get("type") == "text")


class ClaudeResearchClient:
    def __init__(
        self,
        api_key: str,
        *,
        client: Any = None,
        today: Callable[[], date] = date.today,
        max_retries: int = 4,
    ) -> None:
        self._client = client or anthropic.Anthropic(api_key=api_key, max_retries=max_retries)
        self._today = today

    def call(self, params: dict[str, Any], budget: Budget) -> CallResult:
        assert "tools" not in params and "tool_choice" not in params
        worst = worst_case_cost(params)
        budget.reserve(worst)
        actual = Decimal(0)
        started = time.monotonic()
        try:
            raw = self._client.messages.with_raw_response.create(**params)
            message = raw.parse()
            latency = int((time.monotonic() - started) * 1000)
            body = message.model_dump(mode="json")
            usage = body.get("usage") or {}
            actual = call_cost(params["model"], self._today(), usage, batch=False)
            return CallResult(
                "ok",
                _text(body),
                body.get("stop_reason"),
                body.get("model"),
                raw.headers.get("request-id"),
                usage,
                actual,
                latency,
                body,
            )
        except anthropic.APIError as exc:
            latency = int((time.monotonic() - started) * 1000)
            return CallResult(
                "error",
                None,
                None,
                None,
                getattr(exc, "request_id", None),
                {},
                Decimal(0),
                latency,
                None,
                f"{type(exc).__name__}: {str(exc)[:300]}",
            )
        finally:
            budget.settle(worst, actual)

    # -- Message Batches (bulk historical runs: 50% price) ---------------------------------

    def submit_batch(self, requests: list[tuple[str, dict[str, Any]]], budget: Budget) -> str:
        worst = sum((worst_case_cost(p) for _, p in requests), Decimal(0)) / 2
        budget.reserve(worst)  # stays reserved until results are settled
        batch = self._client.messages.batches.create(
            requests=[{"custom_id": cid, "params": p} for cid, p in requests]  # type: ignore[typeddict-item]
        )
        return str(batch.id)

    def batch_status(self, batch_id: str) -> str:
        return str(self._client.messages.batches.retrieve(batch_id).processing_status)

    def batch_results(
        self, batch_id: str, model: str, budget: Budget, reserved: Decimal
    ) -> dict[str, CallResult]:
        out: dict[str, CallResult] = {}
        total = Decimal(0)
        for item in self._client.messages.batches.results(batch_id):
            r = item.model_dump(mode="json")
            res = r.get("result") or {}
            if res.get("type") == "succeeded":
                body = res["message"]
                usage = body.get("usage") or {}
                cost = call_cost(model, self._today(), usage, batch=True)
                total += cost
                out[r["custom_id"]] = CallResult(
                    "ok",
                    _text(body),
                    body.get("stop_reason"),
                    body.get("model"),
                    None,
                    usage,
                    cost,
                    None,
                    body,
                    batch_id=batch_id,
                )
            else:
                out[r["custom_id"]] = CallResult(
                    "error",
                    None,
                    None,
                    None,
                    None,
                    {},
                    Decimal(0),
                    None,
                    None,
                    f"batch result {res.get('type')}: {json.dumps(res.get('error'))[:300]}",
                    batch_id=batch_id,
                )
        budget.settle(reserved, total)
        return out


PRICE_TABLE_VERSION = PRICE_VERSION
