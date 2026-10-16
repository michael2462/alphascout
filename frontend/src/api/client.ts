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
  events: (limit = 15) => request<AuditEvent[]>(`/api/events?limit=${limit}`),
  command: (id: number) => request<CommandResult>(`/api/commands/${id}`),
  sendCommand: (type: CommandType, reason?: string) =>
    request<CommandResult>("/api/commands", {
      method: "POST",
      body: JSON.stringify({ type, reason }),
    }),
}
