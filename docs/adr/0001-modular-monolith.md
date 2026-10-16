# ADR 0001: Modular monolith with separate api, engine and (later) Kronos worker processes

- **Status:** Accepted (2026-10-16)
- **Context:** The spec prefers a modular monolith and asks us to avoid microservices without a
  strong reason.

## Decision

All domain code lives in one Python package, `backend/app`, and is deployed as **one image
running two processes**:

- **`engine`** is the single writer of operational state. It holds a Postgres advisory-lock
  leader lease. The scheduler, strategy runtime, risk engine, OMS and reconciliation will all
  live here.
- **`api`** is read-mostly. Its only write path is operator commands, which go into the
  `commands` table for the engine to apply.

The one planned exception is a **`kronos-worker`** container (Milestone 5). Kronos pins
dependencies that conflict with ours (`pandas==2.2.2`, `huggingface_hub==0.33.1`), pulls in
torch, and is not a pip package. AlphaScout must keep working when Kronos is down.

## Consequences

- An API or UI crash or redeploy cannot interrupt position management.
- At most one engine acts at a time, even if two are started by accident. A standby engine
  stays idle.
- Commands are asynchronous: the UI shows `pending` until the engine applies them.
- Shared logic (strategy, risk, fills) is pure Python inside the same package, used by both the
  live engine and the backtester.
