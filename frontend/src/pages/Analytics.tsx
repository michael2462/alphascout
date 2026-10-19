import { useQuery } from "@tanstack/react-query"
import { useState } from "react"

import { api, type BacktestDetail, type BacktestSummary, type TradeMetrics } from "@/api/client"
import { StatusDot } from "@/components/StatusBadges"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtEtDateTime } from "@/lib/format"

const SCENARIOS = ["optimistic", "baseline", "conservative"] as const

// Backtest results exactly as persisted: every number is net of modelled costs, shown in R and
// dollars, with the provenance hashes that identify the run.
export function AnalyticsPage() {
  const runs = useQuery({ queryKey: ["backtests"], queryFn: api.backtests, refetchInterval: 15_000 })
  const holdout = useQuery({ queryKey: ["holdout"], queryFn: api.holdout })
  const [picked, setPicked] = useState<number | null>(null)
  const selected = picked ?? runs.data?.find((r) => r.status === "succeeded")?.id ?? null

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-lg font-semibold tracking-tight">Analytics · ORB baseline (variant A)</h1>
        {holdout.data && (
          <span data-testid="holdout-status" className="font-mono text-xs text-amber-300">
            holdout {holdout.data.start} → {holdout.data.end}: {holdout.data.status}
          </span>
        )}
      </header>
      {runs.isError ? (
        <p className="text-sm text-muted-foreground">Backtests unavailable: backend not reachable.</p>
      ) : !runs.data ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : runs.data.length === 0 ? (
        <p data-testid="backtests-empty" className="text-sm text-muted-foreground">
          No backtest has been run yet. Run <code className="font-mono text-xs">python -m app.backtest.run dev</code>.
        </p>
      ) : (
        <>
          <RunsCard runs={runs.data} selected={selected} onPick={setPicked} />
          {selected !== null && <RunDetail id={selected} />}
        </>
      )}
    </div>
  )
}

function short(h: string | null, n = 10): string {
  return h ? h.slice(0, n) : "—"
}

function RunsCard({ runs, selected, onPick }: { runs: BacktestSummary[]; selected: number | null; onPick: (id: number) => void }) {
  const tone = { succeeded: "good", failed: "bad", running: "warn" } as const
  return (
    <Card data-testid="runs-card">
      <CardHeader>
        <CardTitle className="text-sm">Backtest runs</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-medium">Run</th>
              <th className="pr-3 font-medium">Kind</th>
              <th className="pr-3 font-medium">Range</th>
              <th className="pr-3 text-right font-medium">Trades</th>
              <th className="pr-3 text-right font-medium">E[R] (baseline)</th>
              <th className="pr-3 text-right font-medium">Net $ (ledger)</th>
              <th className="pr-3 font-medium">git</th>
              <th className="font-medium">results</th>
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {runs.map((r) => (
              <tr
                key={r.id}
                data-testid="run-row"
                onClick={() => onPick(r.id)}
                className={`cursor-pointer border-t border-border/50 hover:bg-muted/40 ${r.id === selected ? "bg-muted/60" : ""}`}
              >
                <td className="py-1 pr-3">
                  <span className="inline-flex items-center gap-2"><StatusDot tone={tone[r.status]} />#{r.id}</span>
                </td>
                <td className="pr-3 font-sans">
                  {r.kind === "walkforward" ? "walk-forward (OOS)" : r.kind === "gated" ? "Strategy B (OOS sample)" : "development"}
                  {r.contaminated && <span className="ml-1 text-amber-300" data-testid="run-contaminated">contaminated</span>}
                </td>
                <td className="pr-3">{r.range_start} → {r.range_end}</td>
                <td className="pr-3 text-right">{r.headline.ledger.trades ?? "—"}</td>
                <td className="pr-3 text-right">{fmtR(r.headline.ledger.expectancy_r)}</td>
                <td className="pr-3 text-right">{fmtUsd(r.headline.ledger.net_pnl_usd)}</td>
                <td className="pr-3">{short(r.git_sha, 8)}{r.git_dirty && <span className="text-amber-300"> dirty</span>}</td>
                <td>{short(r.results_hash)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  )
}

function fmtR(x: number | undefined | null): string {
  return x === undefined || x === null ? "—" : `${x >= 0 ? "+" : ""}${x.toFixed(3)}R`
}

function fmtUsd(x: number | undefined | null): string {
  return x === undefined || x === null ? "—" : `${x < 0 ? "−" : ""}$${Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function fmtPct(x: number | undefined | null): string {
  return x === undefined || x === null ? "—" : `${(x * 100).toFixed(1)}%`
}

function RunDetail({ id }: { id: number }) {
  const q = useQuery({ queryKey: ["backtest", id], queryFn: () => api.backtest(id) })
  if (!q.data) return <p className="text-sm text-muted-foreground">{q.isError ? "Run unavailable." : "Loading run…"}</p>
  const r = q.data
  const blocks = (r.kind === "walkforward" ? r.metrics.out_of_sample : r.metrics.scenarios) as
    | Record<string, { ledger: TradeMetrics; portfolio: TradeMetrics }>
    | undefined
  return (
    <div className="space-y-4" data-testid="run-detail">
      <div role="note" data-testid="run-warning" className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
        {r.warning}
      </div>
      <Provenance r={r} />
      {r.kind === "gated" ? (
        <GatedCard r={r} />
      ) : (
        <>
          {blocks && <ScenarioCard blocks={blocks} oos={r.kind === "walkforward"} />}
          <FunnelCard r={r} />
          {r.kind === "walkforward" && <FoldsCard r={r} />}
          <EquityCard id={r.id} />
        </>
      )}
    </div>
  )
}

function Provenance({ r }: { r: BacktestDetail }) {
  const rows: [string, string][] = [
    ["Run", `#${r.id} ${r.name} (${r.status})`],
    ["Completed", fmtEtDateTime(r.completed_at)],
    ["Universe", `${r.universe_name} · ${r.universe_hash}`],
    ["Boundary registry", r.registry_hash],
    ["Config", r.config_hash],
    ["Git", `${r.git_sha}${r.git_dirty ? " (dirty tree)" : ""}`],
    ["Code hash", r.code_hash],
    ["Results hash", r.results_hash ?? "—"],
  ]
  return (
    <Card data-testid="provenance-card">
      <CardHeader>
        <CardTitle className="text-sm">Provenance</CardTitle>
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
          {rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="font-mono break-all" data-testid={`prov-${k.toLowerCase().replaceAll(" ", "-")}`}>{v}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}

function ScenarioCard({ blocks, oos }: { blocks: Record<string, { ledger: TradeMetrics; portfolio: TradeMetrics }>; oos: boolean }) {
  const cols: [string, (m: TradeMetrics) => string][] = [
    ["Trades", (m) => String(m.trades ?? 0)],
    ["Win rate", (m) => fmtPct(m.win_rate)],
    ["E[R]", (m) => fmtR(m.expectancy_r)],
    ["95% CI", (m) => (m.expectancy_r_ci95 ? `${fmtR(m.expectancy_r_ci95[0])} … ${fmtR(m.expectancy_r_ci95[1])}` : "—")],
    ["Total R", (m) => fmtR(m.total_r)],
    ["Net $", (m) => fmtUsd(m.net_pnl_usd)],
    ["Costs $", (m) => fmtUsd(m.costs_usd?.total)],
    ["Cost/trade", (m) => fmtR(m.avg_cost_r)],
    ["Max DD", (m) => `${fmtUsd(m.max_drawdown_usd)} / ${fmtR(m.max_drawdown_r)}`],
  ]
  return (
    <Card data-testid="scenario-card">
      <CardHeader>
        <CardTitle className="text-sm">
          {oos ? "Walk-forward out-of-sample" : "Development period"} · cost sensitivity (net of costs)
        </CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-medium">Scenario</th>
              <th className="pr-3 font-medium">Book</th>
              {cols.map(([h]) => <th key={h} className="pr-3 text-right font-medium">{h}</th>)}
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {SCENARIOS.filter((s) => s in blocks).flatMap((s) =>
              (["ledger", "portfolio"] as const).map((book) => (
                <tr key={`${s}-${book}`} data-testid={`scenario-${s}-${book}`} className="border-t border-border/50">
                  <td className="py-1 pr-3 font-sans">{s}</td>
                  <td className="pr-3 font-sans text-muted-foreground">{book === "ledger" ? "signal ledger" : "$3k portfolio"}</td>
                  {cols.map(([h, f]) => <td key={h} className="pr-3 text-right">{f(blocks[s][book])}</td>)}
                </tr>
              )),
            )}
          </tbody>
        </table>
        <p className="mt-2 text-[11px] text-muted-foreground">
          Signal ledger: every symbol-day's first valid entry at a fixed $3,000 sizing basis. Portfolio: one cash
          account (T+1 settlement, 2 positions, 1% daily loss limit). R = net P&amp;L ÷ planned risk.
        </p>
      </CardContent>
    </Card>
  )
}

interface FoldMetrics {
  fold: number
  train: [string, string]
  test: [string, string]
  selected_config: string | null
  train_selected: TradeMetrics | null
  test_results?: Record<string, { ledger: TradeMetrics; portfolio: TradeMetrics }>
}

function FoldsCard({ r }: { r: BacktestDetail }) {
  const folds = (r.metrics.folds ?? []) as FoldMetrics[]
  return (
    <Card data-testid="folds-card">
      <CardHeader>
        <CardTitle className="text-sm">Walk-forward folds (selection on train only, baseline costs)</CardTitle>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-medium">Fold</th>
              <th className="pr-3 font-medium">Train</th>
              <th className="pr-3 font-medium">Test</th>
              <th className="pr-3 font-medium">Selected</th>
              <th className="pr-3 text-right font-medium">Train E[R]</th>
              <th className="pr-3 text-right font-medium">Test E[R]</th>
              <th className="text-right font-medium">Test net $</th>
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {folds.map((f) => (
              <tr key={f.fold} className="border-t border-border/50">
                <td className="py-1 pr-3">{f.fold}</td>
                <td className="pr-3">{f.train[0]} → {f.train[1]}</td>
                <td className="pr-3">{f.test[0]} → {f.test[1]}</td>
                <td className="pr-3">{short(f.selected_config, 8)}</td>
                <td className="pr-3 text-right">{fmtR(f.train_selected?.expectancy_r)}</td>
                <td className="pr-3 text-right">{fmtR(f.test_results?.baseline?.ledger.expectancy_r)}</td>
                <td className="text-right">{fmtUsd(f.test_results?.baseline?.ledger.net_pnl_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </CardContent>
    </Card>
  )
}

function EquityCard({ id }: { id: number }) {
  const [scenario, setScenario] = useState<(typeof SCENARIOS)[number]>("baseline")
  const q = useQuery({ queryKey: ["equity", id, scenario], queryFn: () => api.equity(id, scenario) })
  return (
    <Card data-testid="equity-card">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-sm">$3k portfolio equity</CardTitle>
        <div className="flex gap-1 text-[11px]">
          {SCENARIOS.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => setScenario(s)}
              className={`rounded border px-1.5 py-0.5 ${s === scenario ? "border-sky-500/60 text-sky-300" : "border-border text-muted-foreground"}`}
            >
              {s}
            </button>
          ))}
        </div>
      </CardHeader>
      <CardContent>
        {q.data && q.data.length > 1 ? <EquityChart points={q.data} /> : (
          <p className="text-xs text-muted-foreground">{q.isError ? "Equity unavailable." : "Loading…"}</p>
        )}
      </CardContent>
    </Card>
  )
}

function EquityChart({ points }: { points: { session: string; equity: number }[] }) {
  const w = 900
  const h = 220
  const pad = 36
  const ys = points.map((p) => p.equity)
  const lo = Math.min(...ys)
  const hi = Math.max(...ys)
  const span = hi - lo || 1
  const x = (i: number) => pad + (i / (points.length - 1)) * (w - 2 * pad)
  const y = (v: number) => h - pad - ((v - lo) / span) * (h - 2 * pad)
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.equity).toFixed(1)}`).join(" ")
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="h-56 w-full" role="img" aria-label="Portfolio equity curve">
      <line x1={pad} x2={w - pad} y1={y(points[0].equity)} y2={y(points[0].equity)} className="stroke-zinc-600" strokeDasharray="3 3" />
      <path d={d} fill="none" className="stroke-sky-400" strokeWidth={1.5} />
      <text x={pad} y={14} className="fill-zinc-400 text-[11px]">{fmtUsd(hi)}</text>
      <text x={pad} y={h - 6} className="fill-zinc-400 text-[11px]">{fmtUsd(lo)} · {points[0].session} → {points[points.length - 1].session}</text>
    </svg>
  )
}

type Stages = { stage: string; count: number }[]

function StageTable({ title, stages, id }: { title: string; stages: Stages; id: string }) {
  return (
    <table className="w-full text-left text-xs" data-testid={id}>
      <thead>
        <tr className="text-muted-foreground">
          <th className="pb-1 font-normal">{title}</th>
          <th />
        </tr>
      </thead>
      <tbody className="font-mono tabular-nums">
        {stages.map((s) => (
          <tr key={s.stage} className="border-t border-border/50" data-testid={`${id}-${s.stage}`}>
            <td className="py-1 pr-3 font-sans">{s.stage.replaceAll("_", " ")}</td>
            <td className="text-right">{s.count.toLocaleString("en-US")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function FunnelCard({ r }: { r: BacktestDetail }) {
  const f = r.metrics.funnel as { ledger: { stages: Stages } } | undefined
  const q = r.metrics.quotes as
    | { entry_rejections_missing_or_stale_quote: Record<string, number>; exits_using_fallback_spread: Record<string, { ledger: number; portfolio: number }> }
    | undefined
  const p = r.data_provenance as Record<string, number | string | null>
  if (!f) return null
  const base = r.portfolio_funnel?.baseline
  return (
    <Card data-testid="funnel-card">
      <CardHeader>
        <CardTitle className="text-sm">Signal funnel and quote usage</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-6 lg:grid-cols-3">
        <StageTable title="Ledger (every first signal, no portfolio limits)" stages={f.ledger.stages} id="funnel" />
        {base && (
          <StageTable title="$3,000 portfolio, baseline (evaluation order)" stages={base} id="portfolio-funnel" />
        )}
        <dl className="grid grid-cols-[auto_1fr] content-start gap-x-4 gap-y-1 text-xs">
          <dt className="text-muted-foreground">API requests (this run)</dt>
          <dd className="font-mono">{String(p.quote_requests ?? "—")}</dd>
          <dt className="text-muted-foreground">Cache hits</dt>
          <dd className="font-mono">{String(p.quote_cache_hits ?? "—")}</dd>
          <dt className="text-muted-foreground">Fetch time</dt>
          <dd className="font-mono">{p.quote_fetch_seconds !== undefined ? `${p.quote_fetch_seconds} s` : "—"}</dd>
          <dt className="text-muted-foreground">Entry rejections (quote)</dt>
          <dd className="font-mono">
            {q ? Object.entries(q.entry_rejections_missing_or_stale_quote).map(([k, v]) => `${k} ${v}`).join(" · ") : "—"}
          </dd>
          <dt className="text-muted-foreground">Exits on fallback spread</dt>
          <dd className="font-mono">
            {q ? Object.entries(q.exits_using_fallback_spread).map(([k, v]) => `${k} ${v.ledger}/${v.portfolio}`).join(" · ") : "—"}
          </dd>
        </dl>
      </CardContent>
    </Card>
  )
}

const ARMS: [string, string][] = [
  ["A", "A · ORB baseline"],
  ["B", "B · ORB + Claude gate"],
  ["B_passthrough", "B · no-evidence as pass"],
  ["N", "N · news/filings present"],
  ["Flat", "Flat · stand aside"],
]

interface SuccessGate {
  verdict: "pass" | "fail" | "insufficient_evidence"
  reason?: string
  retention: number
  trades_a: number
  trades_b: number
  checks?: Record<string, boolean>
  b_minus_a?: { point: number; ci95: [number | null, number | null] }
  vs_random?: { p_value: number }
}

// Strategy A vs B on the same sampled out-of-sample signals. Always contaminated.
function GatedCard({ r }: { r: BacktestDetail }) {
  const ledger = (r.metrics.ledger as Record<string, Record<string, TradeMetrics & { retention?: number }>> | undefined)?.baseline
  const gate = r.metrics.success_gate as SuccessGate | undefined
  if (!ledger) return null
  const tone = gate?.verdict === "pass" ? "text-emerald-300" : gate?.verdict === "fail" ? "text-red-300" : "text-zinc-300"
  return (
    <Card data-testid="gated-card">
      <CardHeader>
        <CardTitle className="text-sm">
          Strategy A vs B · baseline costs · ledger{" "}
          <span className="ml-2 text-xs font-normal text-amber-300">contaminated: development evidence only</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead className="text-muted-foreground">
            <tr>
              <th className="py-1 pr-3 font-medium">Arm</th>
              <th className="pr-3 text-right font-medium">Trades</th>
              <th className="pr-3 text-right font-medium">Retention</th>
              <th className="pr-3 text-right font-medium">E[R]</th>
              <th className="pr-3 text-right font-medium">Win</th>
              <th className="pr-3 text-right font-medium">PF</th>
              <th className="pr-3 text-right font-medium">Max DD</th>
              <th className="pr-3 text-right font-medium">Costs (R)</th>
              <th className="text-right font-medium">Net $</th>
            </tr>
          </thead>
          <tbody className="font-mono tabular-nums">
            {ARMS.filter(([k]) => ledger[k]).map(([k, label]) => {
              const m = ledger[k]
              return (
                <tr key={k} className="border-t border-border/50" data-testid={`arm-${k}`}>
                  <td className="py-1 pr-3 font-sans">{label}</td>
                  <td className="pr-3 text-right">{m.trades}</td>
                  <td className="pr-3 text-right">{fmtPct(m.retention)}</td>
                  <td className="pr-3 text-right">{fmtR(m.expectancy_r)}</td>
                  <td className="pr-3 text-right">{fmtPct(m.win_rate)}</td>
                  <td className="pr-3 text-right">{m.profit_factor?.toFixed(2) ?? "—"}</td>
                  <td className="pr-3 text-right">{m.max_drawdown_r !== undefined ? `${m.max_drawdown_r.toFixed(1)}R` : "—"}</td>
                  <td className="pr-3 text-right">{m.avg_cost_r !== undefined ? `${m.avg_cost_r.toFixed(3)}R` : "—"}</td>
                  <td className="text-right">{fmtUsd(m.net_pnl_usd)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        {gate && (
          <p className="text-xs" data-testid="success-gate">
            Success gate: <span className={`font-semibold ${tone}`}>{gate.verdict.replaceAll("_", " ")}</span>
            {gate.b_minus_a && (
              <span className="text-muted-foreground">
                {" "}· B − A {fmtR(gate.b_minus_a.point)} (95% CI {fmtR(gate.b_minus_a.ci95[0])} … {fmtR(gate.b_minus_a.ci95[1])})
              </span>
            )}
            {gate.vs_random && <span className="text-muted-foreground"> · vs random gate p = {gate.vs_random.p_value}</span>}
            {gate.reason && <span className="text-muted-foreground"> · {gate.reason}</span>}
          </p>
        )}
      </CardContent>
    </Card>
  )
}
