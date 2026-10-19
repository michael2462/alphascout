"""Research gate orchestration: bundle -> (cached) Claude call -> validation -> gate, all
persisted insert-only. Offline runs (no client) reproduce stored verdicts and never call the API.

Cache order for a symbol-day under one research config:
  1. a stored gate row (symbol, session, config_hash);
  2. a stored bundle; with no research items the gate is insufficient_data without a call;
  3. a stored successful call for (bundle_hash, config_hash, purpose) -> re-validated;
  4. otherwise a new call (online only), which the budget must allow.
An API error aborts the run: a gap in verdicts is never silently turned into a decision.
"""

import json
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import ResearchBundle, ResearchCall, ResearchGate
from app.obs.logging import get_logger
from app.research.bundle import Bundle, BundleBuilder
from app.research.client import Budget, CallResult, ClaudeResearchClient, build_params, load_prompt
from app.research.config import BUNDLE_SPEC, ResearchConfig
from app.research.gate import GateDecision, gate_from_validation, no_research_decision
from app.research.pricing import PRICE_VERSION
from app.research.schema import ProbeOutput
from app.research.validate import validate

log = get_logger("research.service")
Key = tuple[str, date]


class GateCacheMiss(LookupError):
    """An offline run needed a verdict that was never computed."""


@dataclass(frozen=True)
class StoredBundle:
    symbol: str
    session: date
    bundle_hash: str
    payload: dict[str, Any]
    research_items: int


def spent(sessions: sessionmaker[Session], scope: str) -> Decimal:
    with sessions() as s:
        v = s.scalar(
            select(func.coalesce(func.sum(ResearchCall.cost_usd), 0)).where(
                ResearchCall.budget_scope == scope
            )
        )
    return Decimal(v or 0)


class GateService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        builder: BundleBuilder,
        cfg: ResearchConfig,
        client: ClaudeResearchClient | None,
    ) -> None:
        self.sessions, self.builder, self.cfg, self.client = sessions, builder, cfg, client
        self.mode = builder.mode
        self.prompt, self.schema = load_prompt(cfg.prompt_file, cfg.schema_file)
        self.stats: dict[str, int] = {
            "gate_cache_hits": 0,
            "call_cache_hits": 0,
            "calls": 0,
            "no_research": 0,
            "bundles_built": 0,
        }

    # -- bundles ---------------------------------------------------------------------------

    def bundle(self, symbol: str, session: date) -> StoredBundle:
        with self.sessions() as s:
            row = s.get(ResearchBundle, (symbol, session, BUNDLE_SPEC))
            if row is not None:
                return StoredBundle(
                    symbol, session, row.bundle_hash, row.payload, row.research_items
                )
        b = self.builder.build(symbol, session)
        self.stats["bundles_built"] += 1
        self._store_bundle(b)
        return StoredBundle(symbol, session, b.bundle_hash, b.payload, b.research_items)

    def _store_bundle(self, b: Bundle) -> None:
        with self.sessions() as s:
            s.execute(
                insert(ResearchBundle)
                .values(
                    symbol=b.symbol,
                    session=b.session,
                    spec=BUNDLE_SPEC,
                    mode=b.mode,
                    cutoff_at=b.cutoff_at,
                    bundle_hash=b.bundle_hash,
                    payload=b.payload,
                    sources=b.sources,
                    mask_hash=b.mask_hash,
                    research_items=b.research_items,
                )
                .on_conflict_do_nothing()
            )
            s.commit()

    # -- gates -----------------------------------------------------------------------------

    def gates(
        self,
        keys: Iterable[Key],
        budget: Budget | None,
        concurrency: int = 4,
    ) -> dict[Key, GateDecision]:
        keys = sorted(set(keys))
        out: dict[Key, GateDecision] = {}
        pending: list[tuple[Key, StoredBundle]] = []
        for key in keys:
            stored = self._stored_gate(key)
            if stored is not None:
                out[key] = stored
                self.stats["gate_cache_hits"] += 1
                continue
            b = self.bundle(*key)
            if b.research_items == 0:
                d = no_research_decision()
                self._store_gate(key, b, d, None)
                self.stats["no_research"] += 1
                out[key] = d
                continue
            cached = self._cached_call(b.bundle_hash, "gate")
            if cached is not None:
                call_id, text, stop = cached
                d = gate_from_validation(validate(text, stop, b.payload), self.cfg)
                self._store_gate(key, b, d, call_id)
                self.stats["call_cache_hits"] += 1
                out[key] = d
                continue
            pending.append((key, b))
        if pending:
            if self.client is None or budget is None:
                raise GateCacheMiss(f"{len(pending)} verdicts not cached (offline run)")
            out.update(self._call_many(pending, budget, concurrency))
        return out

    def gates_batch(
        self,
        keys: Iterable[Key],
        budget: Budget,
        poll_s: float = 60.0,
        sleep: Any = None,
    ) -> dict[Key, GateDecision]:
        """Like `gates`, but uncached calls go through one Message Batch (50% price). Results
        that succeed are stored even if others fail; any failure then aborts the run."""
        import time

        sleep = sleep or time.sleep
        keys = sorted(set(keys))
        out: dict[Key, GateDecision] = {}
        pending: list[tuple[Key, StoredBundle]] = []
        for key in keys:
            try:
                out.update(self.gates([key], None))
            except GateCacheMiss:
                pending.append((key, self.bundle(*key)))
        if not pending:
            return out
        if self.client is None:
            raise GateCacheMiss(f"{len(pending)} verdicts not cached (offline run)")
        params = {
            f"k{i}": self._params(b.payload, self.prompt, self.schema)
            for i, (_, b) in enumerate(pending)
        }
        from app.research.client import worst_case_cost

        reserved = sum((worst_case_cost(p) for p in params.values()), Decimal(0)) / 2
        batch_id = self.client.submit_batch(list(params.items()), budget)
        log.info("research_batch_submitted", batch_id=batch_id, requests=len(params))
        while self.client.batch_status(batch_id) != "ended":
            sleep(poll_s)
        results = self.client.batch_results(batch_id, self.cfg.model, budget, reserved)
        failed = []
        for i, (key, b) in enumerate(pending):
            cid = f"k{i}"
            res = results.get(cid) or CallResult(
                "error",
                None,
                None,
                None,
                None,
                {},
                Decimal(0),
                None,
                None,
                "missing batch result",
                batch_id,
            )
            call_id = self._store_call(
                "gate", b.bundle_hash, self.cfg.config_hash, params[cid], res, budget
            )
            if res.status != "ok":
                failed.append((key, res.error))
                continue
            d = gate_from_validation(validate(res.text, res.stop_reason, b.payload), self.cfg)
            self._store_gate(key, b, d, call_id)
            out[key] = d
            self.stats["calls"] += 1
        if failed:
            raise RuntimeError(f"{len(failed)} batch requests failed, e.g. {failed[0]}")
        return out

    def _call_many(
        self, pending: Sequence[tuple[Key, StoredBundle]], budget: Budget, concurrency: int
    ) -> dict[Key, GateDecision]:
        assert self.client is not None
        client = self.client

        def one(item: tuple[Key, StoredBundle]) -> tuple[Key, GateDecision]:
            key, b = item
            params = self._params(b.payload, self.prompt, self.schema)
            res = client.call(params, budget)
            call_id = self._store_call(
                "gate", b.bundle_hash, self.cfg.config_hash, params, res, budget
            )
            if res.status != "ok":
                raise RuntimeError(f"research call failed for {key}: {res.error}")
            d = gate_from_validation(validate(res.text, res.stop_reason, b.payload), self.cfg)
            self._store_gate(key, b, d, call_id)
            return key, d

        out: dict[Key, GateDecision] = {}
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            for i, (key, d) in enumerate(pool.map(one, pending), start=1):
                out[key] = d
                self.stats["calls"] += 1
                if i % 25 == 0:
                    log.info("research_calls", done=i, of=len(pending), spent=str(budget.spent))
        return out

    def _params(
        self, payload: dict[str, Any], prompt: str, schema: dict[str, Any]
    ) -> dict[str, Any]:
        c = self.cfg
        return build_params(c.model, c.effort, c.max_tokens, prompt, schema, payload)

    # -- probes and stability re-asks ------------------------------------------------------

    def probe(
        self, keys: Iterable[Key], budget: Budget, concurrency: int = 4
    ) -> list[dict[str, Any]]:
        """Ask Claude to identify company and date from the same blind bundle."""
        assert self.client is not None
        client = self.client
        prompt, schema = load_prompt(self.cfg.probe_prompt_file, self.cfg.probe_schema_file)

        def one(key: Key) -> dict[str, Any]:
            b = self.bundle(*key)
            params = self._params(b.payload, prompt, schema)
            res = client.call(params, budget)
            self._store_call("probe", b.bundle_hash, self.cfg.probe_hash, params, res, budget)
            if res.status != "ok":
                raise RuntimeError(f"probe failed for {key}: {res.error}")
            try:
                p = ProbeOutput.model_validate(json.loads(res.text or ""))
            except ValueError:
                return {"symbol": key[0], "session": key[1].isoformat(), "valid": False}
            return {
                "symbol": key[0],
                "session": key[1].isoformat(),
                "valid": True,
                "ticker_hit": p.guess_ticker.strip().upper().lstrip("$") == key[0],
                "date_hit": _date_close(p.guess_date, key[1], 3),
                "confidence": p.confidence,
            }

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            return list(pool.map(one, sorted(set(keys))))

    def reask(
        self, keys: Iterable[Key], repeats: int, budget: Budget, concurrency: int = 4
    ) -> list[dict[str, Any]]:
        """Stability: ask the same bundles again; the gate always keeps the first answer."""
        assert self.client is not None
        client = self.client

        def one(key: Key) -> dict[str, Any]:
            b = self.bundle(*key)
            gates = []
            for _ in range(repeats):
                params = self._params(b.payload, self.prompt, self.schema)
                res = client.call(params, budget)
                self._store_call(
                    "stability", b.bundle_hash, self.cfg.config_hash, params, res, budget
                )
                if res.status != "ok":
                    raise RuntimeError(f"stability call failed for {key}: {res.error}")
                gates.append(
                    gate_from_validation(
                        validate(res.text, res.stop_reason, b.payload), self.cfg
                    ).gate
                )
            return {"symbol": key[0], "session": key[1].isoformat(), "gates": gates}

        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            return list(pool.map(one, sorted(set(keys))))

    # -- persistence -----------------------------------------------------------------------

    def _stored_gate(self, key: Key) -> GateDecision | None:
        with self.sessions() as s:
            row = s.get(ResearchGate, (key[0], key[1], self.cfg.config_hash))
            if row is None:
                return None
            return GateDecision(row.gate, row.reason, row.metadata_)

    def _cached_call(
        self, bundle_hash: str, purpose: str
    ) -> tuple[int, str | None, str | None] | None:
        with self.sessions() as s:
            row = s.scalars(
                select(ResearchCall)
                .where(
                    ResearchCall.bundle_hash == bundle_hash,
                    ResearchCall.config_hash == self.cfg.config_hash,
                    ResearchCall.purpose == purpose,
                    ResearchCall.status == "ok",
                )
                .order_by(ResearchCall.id)
            ).first()
            if row is None or row.response is None:
                return None
            text = "".join(
                b.get("text", "")
                for b in row.response.get("content", [])
                if b.get("type") == "text"
            )
            return row.id, text, row.stop_reason

    def _store_call(
        self,
        purpose: str,
        bundle_hash: str,
        config_hash: str,
        params: dict[str, Any],
        res: CallResult,
        budget: Budget,
    ) -> int:
        u = res.usage
        created = u.get("cache_creation") or {}
        writes = int(created.get("ephemeral_5m_input_tokens") or 0) + int(
            created.get("ephemeral_1h_input_tokens") or 0
        ) or int(u.get("cache_creation_input_tokens") or 0)
        with self.sessions() as s:
            row = ResearchCall(
                purpose=purpose,
                bundle_hash=bundle_hash,
                config_hash=config_hash,
                model_requested=params["model"],
                model_served=res.model_served,
                request_id=res.request_id,
                mode="batch" if res.batch_id else "sync",
                batch_id=res.batch_id,
                status=res.status,
                stop_reason=res.stop_reason,
                input_tokens=int(u.get("input_tokens") or 0),
                output_tokens=int(u.get("output_tokens") or 0),
                cache_read_tokens=int(u.get("cache_read_input_tokens") or 0),
                cache_write_tokens=writes,
                cost_usd=res.cost_usd,
                price_version=PRICE_VERSION,
                latency_ms=res.latency_ms,
                budget_scope=budget.scope,
                error=res.error,
                request=_request_record(params),
                response=res.response,
            )
            s.add(row)
            s.commit()
            return row.id

    def _store_gate(self, key: Key, b: StoredBundle, d: GateDecision, call_id: int | None) -> None:
        with self.sessions() as s:
            s.execute(
                insert(ResearchGate)
                .values(
                    symbol=key[0],
                    session=key[1],
                    config_hash=self.cfg.config_hash,
                    mode=self.mode,
                    contaminated=self.mode == "historical",
                    gate=d.gate,
                    reason=d.reason,
                    bundle_hash=b.bundle_hash,
                    call_id=call_id,
                    metadata=d.metadata,
                )
                .on_conflict_do_nothing()
            )
            s.commit()


def _request_record(params: dict[str, Any]) -> dict[str, Any]:
    """The request as sent, minus the (hashed, versioned) system prompt and schema text."""
    return {
        "model": params["model"],
        "max_tokens": params["max_tokens"],
        "thinking": params["thinking"],
        "effort": params["output_config"]["effort"],
        "no_tools": True,
        "user": params["messages"][0]["content"],
    }


def _date_close(guess: str, actual: date, days: int) -> bool:
    try:
        g = date.fromisoformat(guess.strip()[:10])
    except ValueError:
        return False
    return abs((g - actual).days) <= days
