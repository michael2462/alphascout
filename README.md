# AlphaScout AI

An experimental platform for **paper trading only**. It tests, with measurements, whether
Claude research and Kronos forecasting improve a deterministic intraday Opening Range Breakout
strategy on US equities.

> **PAPER TRADING ONLY.** The backend accepts exactly one broker endpoint,
> `https://paper-api.alpaca.markets`, and refuses to start with anything else. There is no live
> trading mode or toggle.

## Status

**Milestones 1–3 are implemented and Milestone 4 (Claude research gate) is in progress.**
Nothing trades yet.

- **Market data (M2):** the Development Universe (200 stocks) is frozen, two years of 5-minute
  SIP bars are stored, and live freshness is shown in the UI. All of it is verified against the
  real Alpaca API (see [docs/MARKET_DATA.md](docs/MARKET_DATA.md)).
- **Backtester (M3):** the ORB baseline backtester is complete.
- **Not built yet:** predictions and the broker. The UI says so rather than showing placeholder
  values.

The full review, architecture and roadmap are in
[docs/PHASE0_REVIEW.md](docs/PHASE0_REVIEW.md).

What exists today:

- **Config:** settings with a paper-only guard; secrets are held server-side as `SecretStr`.
- **Calendar and IDs:** an NYSE calendar that handles holidays, early closes and DST; an injectable clock; deterministic trade-intent and order IDs.
- **Logging:** structured JSON logs with secret redaction.
- **Database:** Postgres with Alembic. Tables: `events` (an append-only audit log enforced by a trigger), `bot_state`, `commands` and `config_snapshots`.
- **`api` (FastAPI):** endpoints `/health`, `/api/status`, `/api/config`, `/api/commands` and `/api/events`.
- **`engine`:** holds a Postgres advisory-lock leader lease, writes a heartbeat, applies operator commands, and publishes a calendar-aware daily schedule.
- **Dashboard shell:** React, Vite, Tailwind and shadcn/ui, with a persistent PAPER TRADING banner, data-source badges and bot controls.

## Quick start (Windows, PowerShell)

Requirements: Docker Desktop, Python 3.12, Node 24, and `uv` (`python -m pip install uv`).

```powershell
copy .env.example .env          # then set POSTGRES_PASSWORD (and later, API keys)
docker compose up -d --build --wait
```

The root `.env` is the single source of truth for secrets. Docker Compose loads it through
`env_file`, and the backend loads the same file when it runs on the host, by absolute path, so
it works from any working directory. Do not copy it anywhere else. Real environment variables
take precedence over it.

| What | URL |
|---|---|
| Dashboard | http://127.0.0.1:8080 |
| API | http://127.0.0.1:8000/api/status |
| Postgres (from host) | `127.0.0.1:5433` |

## Development

```powershell
cd backend; python -m uv run pytest -q          # unit + integration (needs compose postgres)
cd frontend; npm run dev                         # Vite dev server on :5173, proxies /api
powershell -ExecutionPolicy Bypass -File scripts\check.ps1   # everything, including e2e
```

Use `127.0.0.1`, not `localhost`, for the database on Windows. `localhost` resolves to IPv6
first and stalls about 5 seconds on every connection.

## Market data (Milestone 2)

Details, rules and verification results are in [docs/MARKET_DATA.md](docs/MARKET_DATA.md).
Everything below needs `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY` in the root `.env`.

```powershell
cd backend
python -m uv run python -m app.universe.build                           # build + freeze "m2-dev"
python -m uv run python -m app.market_data.backfill --universe m2-dev   # 2y of 5-min SIP bars
python -m uv run pytest -m alpaca                                       # real-API checks
# or in Docker:
docker compose run --rm tools python -m app.universe.build
docker compose run --rm tools python -m app.market_data.backfill --universe m2-dev
```

- **Universe:** the M2 Development Universe has up to 200 US-listed liquid equities (ADRs
  can be members). The rules are: price $5–$100, ADV of at least 1M shares, ranked by dollar
  volume. ETFs (via the exchange listing directory), ETNs, funds, warrants, rights, units and
  preferred shares are excluded. It is frozen with its rules and hash. It is
  **survivorship-biased** (built from today's asset list) and is labelled DEVELOPMENT
  everywhere.
- **Integrity:** raw bars are never edited or imputed. A reviewed boundary registry excludes
  pre-identity history (FIG before 2025-07-31, GRML before 2025-06-09). It also stops windows
  from spanning corporate-action discontinuities (CTVA on 2026-10-01). Backtests read through
  `EligibleBarReader`.
- **Storage:** bars are kept in Parquet under `data/` (git-ignored). Historical quotes are not
  stored; M3 fetches them on demand around signals.
- **Freshness:** the engine probes Alpaca's real-time IEX latest bars. The Overview page shows
  provider, feed, as-of, received time and fresh/stale/unavailable for each probe symbol and
  for the stored history.
- **Basic plan:** the free plan can't return SIP data from the latest 15 minutes, so such
  requests fail with an explicit error instead of quietly returning a different feed.

## Backtesting (Milestone 3)

ORB v1 (variant A, no AI gates) on the frozen `m2-dev` universe. Strategy:
[docs/TRADING_STRATEGY.md](docs/TRADING_STRATEGY.md). Method, costs and biases:
[docs/BACKTESTING.md](docs/BACKTESTING.md).

```powershell
cd backend
python -m uv run python -m app.backtest.run dev           # development period 2024-10-16..2026-04-15
python -m uv run python -m app.backtest.run walkforward   # rolling 6m/2m, predeclared 8-config grid
```

- **Holdout locked:** 2026-04-16 → 2026-10-15 is reserved for the M8 integrated evaluation.
  The data layer refuses to read it.
- **Results:** in dollars and R, net of modelled costs, under optimistic, baseline and
  conservative cost scenarios. The SEC/FINRA fees are those in force on each trade date.
- **Provenance:** every run stores the universe hash, boundary registry hash, config hash,
  git SHA and a code hash. The Analytics page shows them.

## Research gate (Milestone 4)

Claude (Opus 5.5) acts as a pre-market research filter, Strategy B, on top of the unchanged ORB
baseline. It sees only a frozen, masked, point-in-time bundle: news, SEC filing metadata and
market context. It has no tools, cites bundle item ids, and never writes numbers. Every failure
blocks the trade. See [docs/RESEARCH.md](docs/RESEARCH.md).

- **Contaminated:** historical Claude results are always labelled `contaminated`. They are
  development evidence only, because the model may know what happened.
- **Clean evidence:** prospective shadow logging (`python -m app.research.run shadow`) with the
  frozen gate.
- **Keys:** `ANTHROPIC_API_KEY` and `SEC_USER_AGENT` go in the root `.env`.
- **Budgets:** every paid command takes `--budget-usd` and aborts rather than overspending.

## Repository layout

```
backend/   FastAPI api + engine (one image, two processes), Alembic migrations, pytest
frontend/  React dashboard, Playwright e2e
docs/      Phase 0 review, architecture, ADRs
scripts/   check.ps1 (full verification)
```
