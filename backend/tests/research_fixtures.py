"""Shared fakes for M4 research tests: a bundle, Claude answers and a fake Anthropic client."""

import json
from dataclasses import dataclass, field
from typing import Any

BUNDLE: dict[str, Any] = {
    "spec": "orb-gate-bundle-v1",
    "subject": "SUBJECT",
    "items": [
        {"id": "P1", "kind": "subject_profile", "fields": {"exchange": "NASDAQ"}},
        {"id": "D1", "kind": "prior_sessions", "fields": {"ret_d1_pct": 1.5, "ret_20d_pct": None}},
        {"id": "N1", "kind": "news", "fields": {"headline": "SUBJECT raises guidance"}},
    ],
}


def answer(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "verdict": "pass",
        "catalyst": {"type": "guidance", "evidence_ids": ["N1"]},
        "risk_flags": [],
        "claims": [
            {
                "statement": "Guidance was raised shortly before the cutoff.",
                "stance": "supports_long",
                "evidence_ids": ["N1"],
                "metrics": [{"item_id": "D1", "field": "ret_d1_pct"}],
            }
        ],
        "confidence": "medium",
        "recognized_subject": False,
        "summary": "Recent positive guidance supports a long breakout.",
    }
    base.update(over)
    return base


def message(text: str, stop: str = "end_turn", model: str = "claude-opus-5-5") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "stop_reason": stop,
        "content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": text}],
        "usage": {
            "input_tokens": 1200,
            "output_tokens": 900,
            "cache_read_input_tokens": 2000,
            "cache_creation_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
        },
    }


@dataclass
class _Msg:
    body: dict[str, Any]

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        return self.body


@dataclass
class _Raw:
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=lambda: {"request-id": "req_test"})

    def parse(self) -> _Msg:
        return _Msg(self.body)


class FakeAnthropic:
    """Stands in for anthropic.Anthropic: records every request, answers from a function."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply  # callable(params) -> message dict, or an exception to raise
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _WithRaw:
            def create(self, **params: Any) -> _Raw:
                outer.requests.append(params)
                r = outer.reply(params)
                if isinstance(r, Exception):
                    raise r
                return _Raw(r)

        class _Messages:
            with_raw_response = _WithRaw()

        self.messages = _Messages()


def replying(payload: dict[str, Any] | str, stop: str = "end_turn") -> FakeAnthropic:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return FakeAnthropic(lambda _params: message(text, stop))
