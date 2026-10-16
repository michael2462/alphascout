import { useQuery } from "@tanstack/react-query"

import { api, type Component, type Status } from "@/api/client"
import { BotControls } from "@/components/BotControls"
import { FreshnessCard } from "@/components/FreshnessCard"
import {
  DataSourceBadge,
  StatusDot,
  componentTone,
  engineTone,
} from "@/components/StatusBadges"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtEtDateTime, fmtEtTime, humanize } from "@/lib/format"

const POLL_MS = 3000

export function Overview() {
  const status = useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: POLL_MS })
  const events = useQuery({
    queryKey: ["events"],
    queryFn: () => api.events(12),
    refetchInterval: POLL_MS,
    enabled: status.data?.database === "ok",
  })

  if (status.isError) {
    return (
      <Unavailable
        title="Backend unreachable"
        detail="The AlphaScout API is not responding. No data is shown."
      />
    )
  }
  if (!status.data) return <p className="text-sm text-muted-foreground">Loading status…</p>
  const s = status.data

  return (
    <div className="space-y-6">
      <header className="flex items-baseline justify-between gap-4">
        <h1 className="text-lg font-semibold tracking-tight">Overview</h1>
        <span className="font-mono text-xs text-muted-foreground">
          Server time {fmtEtDateTime(s.server_time)}
        </span>
      </header>

      {s.database === "unavailable" && (
        <Unavailable
          title="Database unavailable"
          detail="Engine and bot state are unknown. Trading must be considered halted."
        />
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <PortfolioCard />
        <MarketCard s={s} />
        <EngineCard s={s} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <BotControls bot={s.bot} />
        <ComponentsCard s={s} />
        <EventsCard events={events.data ?? []} loading={events.isLoading} />
      </div>

      <FreshnessCard pollMs={POLL_MS} />
    </div>
  )
}

function PortfolioCard() {
  // No broker connection exists in Milestone 1, so no portfolio values exist to show.
  return (
    <Card data-testid="portfolio-card">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-sm">Paper portfolio</CardTitle>
        <DataSourceBadge source="unavailable" />
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        Portfolio data unavailable — broker not connected. Equity, P&amp;L and positions appear
        once the paper broker adapter is connected (Milestone 6).
      </CardContent>
    </Card>
  )
}

function MarketCard({ s }: { s: Status }) {
  const m = s.market
  return (
    <Card data-testid="market-card">
      <CardHeader>
        <CardTitle className="text-sm">Market session</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-2 gap-y-1.5 text-sm">
          <dt className="text-muted-foreground">Phase</dt>
          <dd data-testid="market-phase">{humanize(m.phase)}</dd>
          <dt className="text-muted-foreground">Regular hours</dt>
          <dd className="font-mono tabular-nums">
            {m.open_et ? `${fmtEtTime(m.open_et)} – ${fmtEtTime(m.close_et)}` : "No session today"}
            {m.is_early_close && <span className="ml-1 text-amber-300">(early close)</span>}
          </dd>
          <dt className="text-muted-foreground">Next session</dt>
          <dd className="font-mono tabular-nums">{m.next_session}</dd>
        </dl>
        <p className="mt-3 text-[11px] text-muted-foreground">From the exchange calendar, not live market data.</p>
      </CardContent>
    </Card>
  )
}

function EngineCard({ s }: { s: Status }) {
  const e = s.engine
  return (
    <Card data-testid="engine-card">
      <CardHeader>
        <CardTitle className="text-sm">Engine</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-2 gap-y-1.5 text-sm">
          <dt className="text-muted-foreground">Status</dt>
          <dd className="flex items-center gap-2" data-testid="engine-status">
            <StatusDot tone={engineTone(e.status)} />
            {humanize(e.status)}
          </dd>
          <dt className="text-muted-foreground">Heartbeat</dt>
          <dd className="font-mono tabular-nums">
            {e.heartbeat_age_s === null ? "—" : `${e.heartbeat_age_s.toFixed(0)}s ago`}
          </dd>
          <dt className="text-muted-foreground">Next process</dt>
          <dd data-testid="next-job">
            {e.next_job ? (
              <>
                {humanize(e.next_job)}
                <div className="font-mono text-xs text-muted-foreground tabular-nums">
                  {fmtEtDateTime(e.next_job_at)}
                </div>
              </>
            ) : (
              "—"
            )}
          </dd>
        </dl>
      </CardContent>
    </Card>
  )
}

function ComponentsCard({ s }: { s: Status }) {
  const rows: [string, Component, string][] = [
    ["Paper broker", s.broker, "broker"],
    ["Market data", s.market_data, "market-data"],
    ["Claude research", s.research, "research"],
    ["Kronos predictions", s.predictions, "predictions"],
  ]
  return (
    <Card data-testid="components-card">
      <CardHeader>
        <CardTitle className="text-sm">Providers</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {rows.map(([label, c, id]) => (
          <div key={id} data-testid={`component-${id}`} data-status={c.status}>
            <div className="flex items-center gap-2 text-sm">
              <StatusDot tone={componentTone(c.status)} />
              <span className="flex-1">{label}</span>
              {c.data_source && <DataSourceBadge source={c.data_source} />}
              <span className="font-mono text-[11px] text-muted-foreground">{c.status}</span>
            </div>
            <p className="pl-4 text-xs text-muted-foreground">{c.detail}</p>
          </div>
        ))}
      </CardContent>
    </Card>
  )
}

function EventsCard({ events, loading }: { events: Awaited<ReturnType<typeof api.events>>; loading: boolean }) {
  const sev: Record<string, string> = {
    critical: "text-red-400",
    error: "text-red-400",
    warning: "text-amber-300",
    info: "text-muted-foreground",
    debug: "text-muted-foreground/60",
  }
  return (
    <Card data-testid="events-card">
      <CardHeader>
        <CardTitle className="text-sm">Audit log</CardTitle>
      </CardHeader>
      <CardContent>
        {loading ? (
          <p className="text-xs text-muted-foreground">Loading…</p>
        ) : events.length === 0 ? (
          <p className="text-xs text-muted-foreground">No events recorded yet.</p>
        ) : (
          <ul className="space-y-1.5 text-xs">
            {events.map((e) => (
              <li key={e.id} className="flex gap-2">
                <span className="shrink-0 font-mono text-muted-foreground tabular-nums">
                  {fmtEtTime(e.ts)}
                </span>
                <span className={sev[e.severity]}>{e.type}</span>
                {e.message && <span className="truncate text-muted-foreground">— {e.message}</span>}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}

function Unavailable({ title, detail }: { title: string; detail: string }) {
  return (
    <div role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 p-4 text-sm">
      <div className="font-medium text-red-300">{title}</div>
      <div className="text-muted-foreground">{detail}</div>
    </div>
  )
}
