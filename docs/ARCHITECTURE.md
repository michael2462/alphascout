# Architecture (as implemented)

This file describes **only what exists in the code today**. The target architecture is in
[PHASE0_REVIEW.md](PHASE0_REVIEW.md), section C.

## Processes (`docker-compose.yml`)

| Service | Role |
|---|---|
| `postgres` | Postgres 16. Operational state and the audit log. Bound to `127.0.0.1:5433`. |
| `migrate` | One-shot `alembic upgrade head`; `api` and `engine` start only after it succeeds. |
| `api` | FastAPI on `:8000`. Read-mostly; its only writes are rows in `commands` (operator commands) plus their audit events. |
| `engine` | The only component that changes operational state. It must hold the leader lease to act. |
| `frontend` | nginx serving the built dashboard on `:8080`; proxies `/api` and `/health` to `api`. |

The `api` and `engine` run from the same backend image with different commands. Separating them
means an API or UI restart never interrupts the engine.

## Backend modules (`backend/app`)

| Module | Responsibility |
|---|---|
| `config/paper_guard.py` | Accepts only `https://paper-api.alpaca.markets` (exact match). A test asserts the live host literal appears nowhere in `app/`. |
| `config/settings.py` | pydantic-settings. Loads the single root `.env` by absolute path (Compose loads the same file via `env_file`). `trading_mode` is `Literal["paper"]`. Capital is limited to $1k–$5k. Secrets are `SecretStr`. `public_dict()` is the only config the API exposes. |
| `core/clock.py` | `Clock` protocol with `SystemClock` and `FixedClock`. All internal times are timezone-aware UTC. |
| `core/calendar.py` | XNYS sessions via `exchange_calendars`: holidays, early closes, DST, session phase. |
| `core/ids.py` | Deterministic `trade_intent_id` (sha256 of strategy version, variant, symbol, date and bar timestamp) and `client_order_id` derived from it. |
| `obs/logging.py` | structlog JSON output. A redaction processor masks sensitive keys and key-shaped values (Anthropic keys, Alpaca key IDs, bearer tokens, URL passwords). |
| `obs/events.py` | `record_event()` writes the redacted payload to the `events` table and to the log. |
| `db/` | SQLAlchemy 2 models, repositories, and the Alembic baseline `0001`. |
| `engine/leader.py` | `LeaderLease`: a session-level `pg_try_advisory_lock` held on a dedicated connection. `still_held()` checks ownership in `pg_locks`; if the lock is lost, the engine stops acting. |
| `engine/scheduler.py` | `DailySchedule`. Jobs anchor to a fixed ET time, the session open, or the session close, so early closes shift the close-relative jobs automatically. Phase 1 only publishes the next job; no job runs any action yet. |
| `engine/runtime.py` | `EngineRuntime.tick()`: ensure leadership, apply pending commands (row-locked with `SKIP LOCKED`), write the heartbeat and next job. |
| `api/` | `create_app()` with injected settings, sessions, clock and calendar. `/api/status` reports components that are not built as `not_implemented` and never invents values. |

## Database (Alembic `0001`)

- **`events`:** the append-only audit spine. A trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`. Indexed by `ts`, `type`, `symbol`, `trade_intent_id`, `order_id` and `experiment_id`.
- **`bot_state`:** a single row (`CHECK id = 1`) holding pause and new-entry state, the engine heartbeat and the next job.
- **`commands`:** `pause | resume | stop_new_trades | allow_new_trades`, with status `pending → applied`.
- **`config_snapshots`:** content-addressed (sha256 of canonical JSON) immutable configuration.

All timestamps are `timestamptz`. Money columns use `NUMERIC(18,6)` by convention, though no
money columns exist yet.

## Daily schedule (defaults)

| Job | Anchor | Regular day | Early close (13:00) |
|---|---|---|---|
| research_start | 08:00 ET | 08:00 | 08:00 |
| universe_freeze | 09:00 ET | 09:00 | 09:00 |
| opening_range_complete | open + 5m | 09:35 | 09:35 |
| no_new_entries | close − 30m | 15:30 | 12:30 |
| eod_liquidation | close − 15m | 15:45 | 12:45 |
| daily_report | close + 15m | 16:15 | 13:15 |

The spec gives these as fixed clock times. Close-relative anchoring is a deliberate choice so the
cutoffs stay meaningful on early-close days.
