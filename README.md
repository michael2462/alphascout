# AlphaScout AI

An experimental platform for **paper trading only**. It tests, with measurements, whether
Claude research and Kronos forecasting improve a deterministic intraday Opening Range Breakout
strategy on US equities.

> **PAPER TRADING ONLY.** The backend accepts exactly one broker endpoint,
> `https://paper-api.alpaca.markets`, and refuses to start with anything else. There is no live
> trading mode or toggle.

## Status

**Milestone 1 (core setup) is implemented.** Nothing trades yet. Market data, research,
predictions and the broker are not implemented, and the UI says so rather than showing
placeholder values. The full review, architecture and roadmap are in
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

## Repository layout

```
backend/   FastAPI api + engine (one image, two processes), Alembic migrations, pytest
frontend/  React dashboard, Playwright e2e
docs/      Phase 0 review, architecture, ADRs
scripts/   check.ps1 (full verification)
```
