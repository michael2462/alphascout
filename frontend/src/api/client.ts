// Typed client for the AlphaScout backend. The frontend never receives secrets: the backend
// exposes only non-secret status and config. All values shown in the UI come from here.

export type DataSource = "live" | "delayed" | "historical" | "mock" | "unavailable"
export type ComponentState =
  | "ok"
  | "not_configured"
  | "not_implemented"
  | "unavailable"
  | "degraded"

export interface Component {
  status: ComponentState
  detail: string
  data_source: DataSource | null
}

export interface Status {
  mode: "PAPER"
  server_time: string
  database: "ok" | "unavailable"
  market: {
    phase: "closed_day" | "pre_market" | "open" | "post_market"
    session_date: string | null
    open_et: string | null
    close_et: string | null
    is_early_close: boolean | null
    next_session: string
  }
  engine: {
    status: "online" | "stale" | "offline" | "unknown"
    instance_id: string | null
    heartbeat_at: string | null
    heartbeat_age_s: number | null
    next_job: string | null
    next_job_at: string | null
  }
  bot: {
    paused: boolean | null
    new_entries_blocked: boolean | null
    reason: string | null
    updated_at: string | null
  }
  broker: Component
  market_data: Component
  research: Component
  predictions: Component
}

export type CommandType = "pause" | "resume" | "stop_new_trades" | "allow_new_trades"

export interface CommandResult {
  id: number
  type: CommandType
  status: "pending" | "applied" | "rejected"
  created_at: string
  processed_at: string | null
  result: string | null
}

export interface AuditEvent {
  id: number
  ts: string
  type: string
  severity: "debug" | "info" | "warning" | "error" | "critical"
  source: string
  message: string | null
  symbol: string | null
}

export interface PublicConfig {
  trading_mode: "paper"
  alpaca_base_url: string
  broker_configured: boolean
  market_data_configured: boolean
  alpaca_data_plan: string
  market_data_probe_symbols: string[]
  research_configured: boolean
  research_model: string
  initial_capital: string
  log_level: string
}

export interface CoverageRow {
  provider: string
  feed: string
  timeframe_minutes: number
  adjustment: string
  symbol: string
  first_start: string
  last_start: string
  rows: number
  received_at: string
}

export interface Ingestion {
  id: number
  created_at: string
  completed_at: string | null
  status: "running" | "succeeded" | "failed"
  provider: string
  feed: string
  timeframe_minutes: number
  adjustment: string
  symbols: string[]
  range_start: string
  range_end: string
  bars_written: number
  bars_rejected: number
  expected_bars: number
  missing_bars: number
  error: string | null
  universe_hash: string | null
}

export interface MarketData {
  configured: boolean
  plan: string
  live_feed: "iex_probe" | "not_configured"
  coverage: CoverageRow[]
  ingestions: Ingestion[]
}

export type FreshnessStatus = "fresh" | "stale" | "unavailable"

export interface FreshnessEntry {
  kind: "live" | "stored"
  provider: string
  feed: string
  symbol: string | null
  symbols: number
  timeframe_minutes: number
  as_of: string | null
  received_at: string | null
  checked_at: string | null
  age_s: number | null
  status: FreshnessStatus
  data_source: DataSource
  error: string | null
}

export interface Freshness {
  server_time: string
  max_age_s: Record<string, number>
  live: FreshnessEntry[]
  stored: FreshnessEntry[]
}

export interface UniverseSummary {
  name: string
  kind: "development"
  label: string
  generated_at: string
  as_of_session: string
  symbol_count: number
  symbols_hash: string
  content_hash: string
  warning: string
  rules: Record<string, unknown>
  funnel: Record<string, number>
  excluded_counts: Record<string, number>
}

export interface UniverseMember {
  rank: number
  symbol: string
  name: string
  exchange: string
  last_close: number
  adv_shares: number
  adv_dollars: number
}

export interface UniverseDetail extends UniverseSummary {
  members: UniverseMember[]
  excluded: Record<string, string[]>
  inputs: Record<string, unknown>
}

export interface SeriesBoundary {
  symbol: string
  kind: "identity_start" | "corporate_action_discontinuity"
  effective_session: string
  reason: string
  evidence: string
  source: string
  recorded_on: string
}

export interface Boundaries {
  registry_hash: string
  boundaries: SeriesBoundary[]
}

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

// A hung connection must surface as "unreachable", not as an endless loading state.
const REQUEST_TIMEOUT_MS = 5000

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  })
  if (!res.ok) throw new ApiError(res.status, `${res.status} ${res.statusText}`)
  return (await res.json()) as T
}

export const api = {
  status: () => request<Status>("/api/status"),
  config: () => request<PublicConfig>("/api/config"),
  marketData: () => request<MarketData>("/api/market-data"),
  freshness: () => request<Freshness>("/api/market-data/freshness"),
  boundaries: () => request<Boundaries>("/api/market-data/boundaries"),
  universes: () => request<UniverseSummary[]>("/api/universes"),
  universe: (name: string) => request<UniverseDetail>(`/api/universes/${encodeURIComponent(name)}`),
  events: (limit = 15) => request<AuditEvent[]>(`/api/events?limit=${limit}`),
  command: (id: number) => request<CommandResult>(`/api/commands/${id}`),
  sendCommand: (type: CommandType, reason?: string) =>
    request<CommandResult>("/api/commands", {
      method: "POST",
      body: JSON.stringify({ type, reason }),
    }),
}
