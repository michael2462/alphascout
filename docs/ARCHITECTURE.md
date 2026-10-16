# Architecture (as implemented)

This file describes **only what exists in the code today**. The target architecture is in
[PHASE0_REVIEW.md](PHASE0_REVIEW.md), section C.

## Processes (`docker-compose.yml`)

| Service | Role |
|---|---|
| `postgres` | Postgres 16. Operational state and the audit log. Bound to `127.0.0.1:5433`. |
| `migrate` | One-shot `alembic upgrade head`; `api` and `engine` start only after it succeeds. |
| `api` | FastAPI on `:8000`. Read-mostly; its only writes are rows in `commands` (operator commands) plus their audit events. |
| `engine` | The only component that changes operational state. It must hold the leader lease to act. It also runs the live market-data freshness probe. |
| `frontend` | nginx serving the built dashboard on `:8080`; proxies `/api` and `/health` to `api`, re-resolving the `api` host through Docker DNS so a recreated container is found. |
| `tools` | Opt-in profile with read-write access to `./data`, used for backfills. `api` mounts `./data` read-only. |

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
| `domain/market.py` | Validated `Bar` (start-labelled, UTC, OHLC consistency, finite positive prices) and `Quote` (`spread_pct` is `None` unless the quote is two-sided: fail closed). `Provenance` records provider, feed, adjustment and received time. |
| `market_data/provider.py` | `MarketDataProvider` protocol. `DataEntitlementError` is raised instead of silently substituting another feed or range. |
| `market_data/alpaca.py` | Alpaca Data v2 REST: bars, daily bars (labelled by ET session), quotes (capped at `max_records`, truncation reported) and latest bars. Also `AlpacaAssets`, the trading-API asset master (paper host only). Pagination via `next_page_token`; retries on 429 and 5xx (honouring rate-limit headers, bounded); invalid records are rejected and counted, never kept. On the basic plan, SIP requests newer than 15 minutes raise. |
| `market_data/quality.py` | Regular-session filter (calendar-aware, so early closes and DST are handled) and gap report against the expected bar grid. Missing bars are reported, never filled. |
| `market_data/freshness.py` | A bar is usable only after it ends. Fresh means age ≤ one bar plus 90 s of grace; otherwise stale, or unavailable when there is no observation. |
| `market_data/probe.py` | `FreshnessProbe`: the engine fetches the latest 1-minute IEX bars for the probe symbols every 30 s and upserts `market_data_freshness`. A failed probe keeps the last good bar, so the computed age keeps growing. Audit events fire only when the probe changes between failing and recovered. |
| `market_data/parquet_store.py` | Parquet files, one per symbol-year (`bars/provider=/feed=/tf=/adj=/symbol=/YYYY.parquet`). Writes merge and dedupe (the newest fetch wins) and replace files atomically. Reads and coverage go through DuckDB via Arrow. |
| `market_data/backfill.py` | Backfill CLI and service. Works one 50-symbol group at a time (all calendar chunks, then quality read back from the store), so memory stays bounded. Filters to the regular session. Records a `bar_ingestions` manifest row (with the universe hash when `--universe` is used) and audit events. |
| `market_data/integrity.py` | Append-only registry of series boundaries (identity starts, corporate-action discontinuities), each with reason, evidence and source. `segments`, `check_window`, `lookback_window` and `EligibleBarReader` give the read path for backtests, indicators and Kronos windows. Raw Parquet is never modified. |
| `universe/listings.py` | Parses the Nasdaq Trader listing directory (`ETF` and `Test Issue` flags) by header name. A format change fails loudly. |
| `universe/rules.py` | `UniverseRules` (price, ADV, lookback, exchanges, ADR switch) and the name-based exclusions for non-common instruments. All rules are serialised into the universe and its hash. |
| `universe/builder.py` | `select_universe` is pure and deterministic: metadata screen, then liquidity filters, then ranking by dollar volume, then top N. `discover` does the I/O: the asset list, then daily bars for the survivors only. |
| `universe/store.py`, `universe/build.py` | Persist a frozen universe (one per name), and the build CLI. |
| `api/freshness.py` | Computes fresh, stale or unavailable at request time for the live probe and the stored series. |
| `api/` | `create_app()` with injected settings, sessions, clock and calendar. `/api/status` reports components that are not built as `not_implemented` and never invents values. M2 adds `/api/market-data/freshness`, `/api/market-data/boundaries`, `/api/universes` and `/api/universes/{name}`. |

## Database (Alembic `0001`–`0003`)

- **`events`:** the append-only audit spine. A trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`. Indexed by `ts`, `type`, `symbol`, `trade_intent_id`, `order_id` and `experiment_id`.
- **`bot_state`:** a single row (`CHECK id = 1`) holding pause and new-entry state, the engine heartbeat and the next job.
- **`commands`:** `pause | resume | stop_new_trades | allow_new_trades`, with status `pending → applied`.
- **`bar_ingestions`** (migration `0002`): one row per backfill, holding request, provider, feed, counts (written, rejected, expected, missing), per-symbol quality and any error.
- **`universes`** (migration `0003`): frozen symbol universes with rules, ranked members, funnel, exclusion lists, input provenance, `content_hash` and `symbols_hash`. A trigger rejects `UPDATE`, `DELETE` and `TRUNCATE`. Each name can be used only once.
- **`market_data_freshness`** (migration `0003`): the latest probe observation per provider, feed, symbol and timeframe: bar start, received time, checked time and last error. Freshness itself is computed at read time.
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
