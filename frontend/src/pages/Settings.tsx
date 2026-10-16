import { useQuery } from "@tanstack/react-query"
import { useState } from "react"

import {
  api,
  type Boundaries,
  type Ingestion,
  type MarketData,
  type PublicConfig,
  type UniverseSummary,
} from "@/api/client"
import { DataSourceBadge, StatusDot } from "@/components/StatusBadges"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtEtDate, fmtEtDateTime, fmtEtTime, humanize } from "@/lib/format"

// Postgres JSONB does not keep key order, so the funnel is displayed in pipeline order.
const FUNNEL_ORDER = ["assets", "after_metadata", "after_liquidity", "selected"]

// Read-only in M2: shows server-side configuration (never secrets), the frozen universe and
// stored market data.
export function SettingsPage() {
  const config = useQuery({ queryKey: ["config"], queryFn: api.config })
  const md = useQuery({ queryKey: ["market-data"], queryFn: api.marketData, refetchInterval: 10_000 })
  const universes = useQuery({ queryKey: ["universes"], queryFn: api.universes })
  const boundaries = useQuery({ queryKey: ["boundaries"], queryFn: api.boundaries })

  return (
    <div className="space-y-6">
      <h1 className="text-lg font-semibold tracking-tight">Settings</h1>
      <div className="grid gap-4 lg:grid-cols-3">
        {config.data ? <ConfigCard c={config.data} /> : <Placeholder q={config} title="Configuration" />}
        <div className="lg:col-span-2">
          {md.data ? <CoverageCard md={md.data} /> : <Placeholder q={md} title="Market data" />}
        </div>
      </div>
      {universes.data ? (
        <UniversesCard rows={universes.data} />
      ) : (
        <Placeholder q={universes} title="Universe" />
      )}
      {boundaries.data ? (
        <BoundariesCard b={boundaries.data} />
      ) : (
        <Placeholder q={boundaries} title="Data integrity boundaries" />
      )}
      {md.data && <IngestionsCard rows={md.data.ingestions} />}
    </div>
  )
}

function Placeholder({ q, title }: { q: { isError: boolean }; title: string }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">{title}</CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        {q.isError ? "Unavailable: backend not reachable." : "Loading…"}
      </CardContent>
    </Card>
  )
}

function ConfigCard({ c }: { c: PublicConfig }) {
  const rows: [string, string][] = [
    ["Trading mode", c.trading_mode.toUpperCase()],
    ["Broker endpoint", c.alpaca_base_url],
    ["Alpaca credentials", c.broker_configured ? "Configured" : "Not set"],
    ["Market data plan", c.alpaca_data_plan],
    ["Freshness probe", `${c.market_data_probe_symbols.join(", ")} (IEX, 1m bars)`],
    ["Claude research", c.research_configured ? `Key set · ${c.research_model}` : "Key not set"],
    ["Experiment capital", `${c.initial_capital} USD (virtual ledger)`],
    ["Log level", c.log_level],
  ]
  return (
    <Card data-testid="config-card">
      <CardHeader>
        <CardTitle className="text-sm">Configuration</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
          {rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="break-all font-mono text-xs leading-5">{v}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-3 text-[11px] text-muted-foreground">
          Secrets live only in the server-side .env and are never sent to the browser.
        </p>
      </CardContent>
    </Card>
  )
}

function CoverageCard({ md }: { md: MarketData }) {
  return (
    <Card data-testid="coverage-card">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-sm">Stored market data</CardTitle>
        <div className="flex items-center gap-2">
          <DataSourceBadge source={md.coverage.length ? "historical" : "unavailable"} />
          <span className="text-[11px] text-muted-foreground">{md.live_feed === "iex_probe" ? "live: IEX freshness probe (see Overview)" : "live feed: not configured"}</span>
        </div>
      </CardHeader>
      <CardContent>
        {md.coverage.length === 0 ? (
          <p data-testid="coverage-empty" className="text-sm text-muted-foreground">
            Market data unavailable — no historical bars stored yet.
            {!md.configured && " Alpaca credentials are not set."}
          </p>
        ) : (
          <div className="max-h-96 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-card text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Symbol</th>
                  <th className="pr-3 font-medium">Feed</th>
                  <th className="pr-3 font-medium">Bar</th>
                  <th className="pr-3 font-medium">Adj.</th>
                  <th className="pr-3 font-medium">First bar</th>
                  <th className="pr-3 font-medium">Last bar</th>
                  <th className="pr-3 text-right font-medium">Bars</th>
                  <th className="font-medium">Received</th>
                </tr>
              </thead>
              <tbody className="font-mono tabular-nums">
                {md.coverage.map((c) => (
                  <tr key={`${c.provider}-${c.feed}-${c.timeframe_minutes}-${c.adjustment}-${c.symbol}`} className="border-t border-border/50">
                    <td className="py-1 pr-3 font-sans font-medium">{c.symbol}</td>
                    <td className="pr-3 uppercase">{c.feed}</td>
                    <td className="pr-3">{c.timeframe_minutes}m</td>
                    <td className="pr-3">{c.adjustment}</td>
                    <td className="pr-3">{fmtEtDate(c.first_start)} {fmtEtTime(c.first_start)}</td>
                    <td className="pr-3">{fmtEtDate(c.last_start)} {fmtEtTime(c.last_start)}</td>
                    <td className="pr-3 text-right">{c.rows.toLocaleString("en-US")}</td>
                    <td>{fmtEtDateTime(c.received_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function IngestionsCard({ rows }: { rows: Ingestion[] }) {
  const tone = { succeeded: "good", failed: "bad", running: "warn" } as const
  return (
    <Card data-testid="ingestions-card">
      <CardHeader>
        <CardTitle className="text-sm">Backfill history</CardTitle>
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">No backfills have been run.</p>
        ) : (
          <ul className="space-y-2 text-xs">
            {rows.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                <StatusDot tone={tone[r.status]} />
                <span className="font-mono">#{r.id}</span>
                <span>{r.status}</span>
                <span className="text-muted-foreground">
                  {r.symbols.length} symbols · {r.feed.toUpperCase()} {r.timeframe_minutes}m ·{" "}
                  {r.range_start.slice(0, 10)} → {r.range_end.slice(0, 10)}
                </span>
                {r.universe_hash && (
                  <span className="font-mono text-muted-foreground" title={r.universe_hash}>
                    universe {r.universe_hash.slice(0, 12)}
                  </span>
                )}
                <span className="font-mono tabular-nums text-muted-foreground">
                  {r.bars_written.toLocaleString("en-US")} bars · {r.missing_bars} missing of{" "}
                  {r.expected_bars.toLocaleString("en-US")} · {r.bars_rejected} rejected
                </span>
                {r.error && <span className="w-full pl-5 text-red-400">{r.error}</span>}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}

function UniversesCard({ rows }: { rows: UniverseSummary[] }) {
  return (
    <Card data-testid="universe-card">
      <CardHeader>
        <CardTitle className="text-sm">Frozen universe</CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        {rows.length === 0 ? (
          <p data-testid="universe-empty" className="text-sm text-muted-foreground">
            No universe has been frozen yet. Build one with{" "}
            <code className="font-mono text-xs">python -m app.universe.build</code>.
          </p>
        ) : (
          rows.map((u) => <UniverseBlock key={u.content_hash} u={u} />)
        )}
      </CardContent>
    </Card>
  )
}

interface RulesView {
  version?: string
  security_scope?: string
  exclude_adr?: boolean
  min_price?: number
  max_price?: number
  min_adv_shares?: number
  lookback_sessions?: number
  max_symbols?: number
}

function UniverseBlock({ u }: { u: UniverseSummary }) {
  const [open, setOpen] = useState(false)
  const detail = useQuery({
    queryKey: ["universe", u.name],
    queryFn: () => api.universe(u.name),
    enabled: open,
  })
  const r = u.rules as RulesView
  // m2-dev (rules m2-dev-v1) predates the security_scope field.
  const scope =
    r.security_scope ??
    (r.exclude_adr
      ? "US-listed liquid equities; ADRs identified by listing name excluded, unlabelled ADRs remain"
      : "US-listed liquid equities, ADRs included")
  const rulesText =
    `${r.version}: close $${r.min_price}-$${r.max_price}, ` +
    `ADV >= ${r.min_adv_shares?.toLocaleString("en-US")} sh over ${r.lookback_sessions} sessions, ` +
    `top ${r.max_symbols} by dollar volume; ETFs excluded via the listing ETF flag`
  return (
    <section data-testid="universe" data-kind={u.kind} className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium">{u.label}</span>
        <span
          data-testid="universe-kind"
          className="rounded border border-amber-500/50 bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-wider text-amber-300 uppercase"
        >
          {u.kind}
        </span>
        <span className="font-mono text-xs text-muted-foreground">{u.name}</span>
      </div>
      <div
        role="note"
        data-testid="universe-warning"
        className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200"
      >
        {u.warning}
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
        <dt className="text-muted-foreground">Symbols</dt>
        <dd className="font-mono">{u.symbol_count}</dd>
        <dt className="text-muted-foreground">As of session</dt>
        <dd className="font-mono">{u.as_of_session}</dd>
        <dt className="text-muted-foreground">Generated</dt>
        <dd className="font-mono">{fmtEtDateTime(u.generated_at)}</dd>
        <dt className="text-muted-foreground">Content hash</dt>
        <dd className="font-mono break-all" data-testid="universe-hash">
          {u.content_hash}
        </dd>
        <dt className="text-muted-foreground">Symbols hash</dt>
        <dd className="font-mono break-all">{u.symbols_hash}</dd>
        <dt className="text-muted-foreground">Scope</dt>
        <dd className="font-mono" data-testid="universe-scope">
          {scope}
        </dd>
        <dt className="text-muted-foreground">Rules</dt>
        <dd className="font-mono">{rulesText}</dd>
        <dt className="text-muted-foreground">Funnel</dt>
        <dd className="font-mono">
          {FUNNEL_ORDER.filter((k) => k in u.funnel)
            .map((k) => `${humanize(k)} ${u.funnel[k].toLocaleString("en-US")}`)
            .join(" -> ")}
        </dd>
        <dt className="text-muted-foreground">Excluded</dt>
        <dd className="font-mono">
          {Object.entries(u.excluded_counts)
            .map(([k, v]) => `${k} ${v.toLocaleString("en-US")}`)
            .join(" · ")}
        </dd>
      </dl>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-xs text-sky-300 underline-offset-2 hover:underline"
      >
        {open ? "Hide members" : `Show all ${u.symbol_count} members`}
      </button>
      {open && (
        <div className="max-h-96 overflow-auto">
          {detail.data ? (
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-card text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">#</th>
                  <th className="pr-3 font-medium">Symbol</th>
                  <th className="pr-3 font-medium">Name</th>
                  <th className="pr-3 font-medium">Exch.</th>
                  <th className="pr-3 text-right font-medium">Close</th>
                  <th className="pr-3 text-right font-medium">ADV (sh)</th>
                  <th className="text-right font-medium">ADV ($)</th>
                </tr>
              </thead>
              <tbody className="font-mono tabular-nums">
                {detail.data.members.map((m) => (
                  <tr key={m.symbol} className="border-t border-border/50">
                    <td className="py-1 pr-3 text-muted-foreground">{m.rank}</td>
                    <td className="pr-3 font-sans font-medium">{m.symbol}</td>
                    <td className="max-w-64 truncate pr-3 font-sans text-muted-foreground">{m.name}</td>
                    <td className="pr-3">{m.exchange}</td>
                    <td className="pr-3 text-right">{m.last_close.toFixed(2)}</td>
                    <td className="pr-3 text-right">{Math.round(m.adv_shares).toLocaleString("en-US")}</td>
                    <td className="text-right">{Math.round(m.adv_dollars).toLocaleString("en-US")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="text-xs text-muted-foreground">{detail.isError ? "Unavailable." : "Loading…"}</p>
          )}
        </div>
      )}
    </section>
  )
}

const BOUNDARY_LABEL = {
  identity_start: "identity start",
  corporate_action_discontinuity: "discontinuity",
} as const

// Raw provider history is never edited; these rules decide which bars computations may use.
function BoundariesCard({ b }: { b: Boundaries }) {
  return (
    <Card data-testid="boundaries-card">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-sm">Data integrity boundaries</CardTitle>
        <span className="font-mono text-[11px] text-muted-foreground" title={b.registry_hash}>
          registry {b.registry_hash.slice(0, 12)}
        </span>
      </CardHeader>
      <CardContent className="space-y-3">
        <p className="text-xs text-muted-foreground">
          Stored bars are kept exactly as received. Bars before an identity start are excluded from
          backtests and experiments; no indicator, strategy or Kronos window may span a
          discontinuity, and warm-up restarts after it. Missing bars are never filled.
        </p>
        <ul className="space-y-3 text-xs">
          {b.boundaries.map((x) => (
            <li key={`${x.symbol}-${x.kind}-${x.effective_session}`} data-testid="boundary" data-symbol={x.symbol}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{x.symbol}</span>
                <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-300 uppercase">
                  {BOUNDARY_LABEL[x.kind]}
                </span>
                <span className="font-mono">from {x.effective_session}</span>
              </div>
              <div className="mt-0.5">{x.reason}</div>
              <div className="text-muted-foreground">{x.evidence}</div>
              <div className="font-mono text-[10px] text-muted-foreground">
                source: {x.source} · recorded {x.recorded_on}
              </div>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  )
}
