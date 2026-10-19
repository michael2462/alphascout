import { useQuery } from "@tanstack/react-query"
import { useState } from "react"

import { api, type BundleItem, type Gate, type ResearchGateDetail, type ResearchGateRow } from "@/api/client"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { humanize } from "@/lib/format"

const GATE_TONE: Record<Gate, string> = {
  pass: "text-emerald-300",
  reject: "text-red-300",
  insufficient_data: "text-zinc-400",
}

// Claude research gate (Strategy B): verdicts exactly as stored, with the frozen bundle Claude
// saw and its cited answer. Historical verdicts are contaminated development evidence.
export function ResearchPage() {
  const status = useQuery({ queryKey: ["research-status"], queryFn: api.researchStatus, refetchInterval: 30_000 })
  const [mode, setMode] = useState<"" | "historical" | "prospective">("")
  const gates = useQuery({ queryKey: ["research-gates", mode], queryFn: () => api.researchGates(mode || undefined) })
  const [picked, setPicked] = useState<{ symbol: string; session: string } | null>(null)

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-lg font-semibold tracking-tight">Research · Claude gate (Strategy B)</h1>
        <span className="font-mono text-xs text-amber-300" data-testid="research-contamination-note">
          historical verdicts: contaminated development evidence · prospective shadow: clean
        </span>
      </header>
      {status.isError ? (
        <p className="text-sm text-muted-foreground">Research status unavailable: backend not reachable.</p>
      ) : status.data ? (
        <Card data-testid="research-status">
          <CardHeader>
            <CardTitle className="text-sm">Configuration and spend</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-[auto_1fr]">
            <span className="text-muted-foreground">Model</span>
            <span className="font-mono" data-testid="research-model">
              {status.data.model} · effort {status.data.effort}
            </span>
            <span className="text-muted-foreground">Claude API</span>
            <span>{status.data.research_configured ? "configured" : "not configured (ANTHROPIC_API_KEY)"}</span>
            <span className="text-muted-foreground">SEC EDGAR</span>
            <span>{status.data.filings_configured ? "configured" : "not configured (SEC_USER_AGENT)"}</span>
            <span className="text-muted-foreground">Gate config</span>
            <span className="font-mono break-all">{status.data.config_hash}</span>
            <span className="text-muted-foreground">Prompt / schema</span>
            <span className="font-mono break-all">
              {status.data.prompt_sha256.slice(0, 16)} / {status.data.schema_sha256.slice(0, 16)} · {status.data.bundle_spec}
            </span>
            <span className="text-muted-foreground">Spend</span>
            <span className="font-mono" data-testid="research-spend">
              {Object.keys(status.data.spend_by_scope).length === 0
                ? "no paid calls yet"
                : Object.entries(status.data.spend_by_scope).map(([k, v]) => `${k} $${Number(v).toFixed(2)}`).join(" · ")}
            </span>
            <span className="text-muted-foreground">Latest shadow session</span>
            <span className="font-mono">{status.data.latest_prospective_session ?? "none yet"}</span>
          </CardContent>
        </Card>
      ) : (
        <p className="text-sm text-muted-foreground">Loading…</p>
      )}

      <Card data-testid="research-gates">
        <CardHeader className="flex flex-row items-center justify-between gap-2">
          <CardTitle className="text-sm">Gates</CardTitle>
          <select
            aria-label="Mode"
            className="rounded border border-border bg-background px-2 py-1 text-xs"
            value={mode}
            onChange={(e) => setMode(e.target.value as typeof mode)}
          >
            <option value="">all modes</option>
            <option value="historical">historical (contaminated)</option>
            <option value="prospective">prospective shadow</option>
          </select>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          {!gates.data ? (
            <p className="text-xs text-muted-foreground">{gates.isError ? "Gates unavailable." : "Loading…"}</p>
          ) : gates.data.length === 0 ? (
            <p className="text-xs text-muted-foreground" data-testid="research-gates-empty">
              No research gate has been computed yet.
            </p>
          ) : (
            <GateTable rows={gates.data} onPick={setPicked} />
          )}
        </CardContent>
      </Card>
      {picked && <GateDetail symbol={picked.symbol} session={picked.session} />}
    </div>
  )
}

function GateTable({ rows, onPick }: { rows: ResearchGateRow[]; onPick: (k: { symbol: string; session: string }) => void }) {
  return (
    <table className="w-full text-left text-xs">
      <thead className="text-muted-foreground">
        <tr>
          <th className="py-1 pr-3 font-normal">Session</th>
          <th className="pr-3 font-normal">Symbol</th>
          <th className="pr-3 font-normal">Gate</th>
          <th className="pr-3 font-normal">Reason</th>
          <th className="pr-3 font-normal">Catalyst</th>
          <th className="pr-3 font-normal">Mode</th>
          <th className="pr-3 text-right font-normal">Cost</th>
          <th className="text-right font-normal">Latency</th>
        </tr>
      </thead>
      <tbody className="font-mono">
        {rows.map((r) => (
          <tr
            key={`${r.symbol}-${r.session}-${r.mode}`}
            className="cursor-pointer border-t border-border/50 hover:bg-muted/30"
            data-testid="research-gate-row"
            onClick={() => onPick({ symbol: r.symbol, session: r.session })}
          >
            <td className="py-1 pr-3">{r.session}</td>
            <td className="pr-3">{r.symbol}</td>
            <td className={`pr-3 ${GATE_TONE[r.gate]}`}>{r.gate}</td>
            <td className="pr-3">{r.reason}</td>
            <td className="pr-3">{r.catalyst ?? "—"}</td>
            <td className="pr-3">{r.mode === "historical" ? "historical · contaminated" : "prospective"}</td>
            <td className="pr-3 text-right">{r.cost_usd ? `$${Number(r.cost_usd).toFixed(4)}` : "—"}</td>
            <td className="text-right">{r.latency_ms ? `${(r.latency_ms / 1000).toFixed(1)} s` : "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function GateDetail({ symbol, session }: { symbol: string; session: string }) {
  const q = useQuery({ queryKey: ["research-gate", symbol, session], queryFn: () => api.researchGate(symbol, session) })
  const [focus, setFocus] = useState<string | null>(null)
  if (!q.data) return <p className="text-sm text-muted-foreground">{q.isError ? "Gate unavailable." : "Loading gate…"}</p>
  const d: ResearchGateDetail = q.data
  const items: BundleItem[] = d.bundle.items ?? []
  return (
    <div className="grid gap-4 lg:grid-cols-2" data-testid="research-gate-detail">
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">
            {d.symbol} · {d.session} · <span className={GATE_TONE[d.gate]}>{d.gate}</span>{" "}
            <span className="text-xs font-normal text-muted-foreground">({d.reason})</span>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          {d.contaminated && (
            <p className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-200">
              Historical verdict: the model may know what happened next. Development evidence only.
            </p>
          )}
          {d.validation_errors.length > 0 && (
            <p className="rounded border border-red-500/40 bg-red-500/10 p-2 text-red-200" data-testid="validation-errors">
              Failed closed: {d.validation_errors.join("; ")}
            </p>
          )}
          {d.answer?.summary && <p>{String(d.answer.summary)}</p>}
          <ul className="space-y-2">
            {(d.answer?.claims ?? []).map((c, i) => (
              <li key={i} className="rounded border border-border/50 p-2">
                <span className="text-muted-foreground">{humanize(c.stance)}: </span>
                {c.statement}{" "}
                {c.evidence_ids.map((id) => (
                  <button
                    key={id}
                    type="button"
                    className="ml-1 rounded bg-muted px-1 font-mono text-[10px] hover:bg-sky-500/30"
                    onClick={() => setFocus(id)}
                  >
                    {id}
                  </button>
                ))}
              </li>
            ))}
          </ul>
          {d.call && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 font-mono text-[11px]">
              {["model_served", "stop_reason", "input_tokens", "cache_read_tokens", "output_tokens", "cost_usd", "latency_ms", "request_id"].map((k) => (
                <div key={k} className="contents">
                  <dt className="text-muted-foreground">{k}</dt>
                  <dd>{String(d.call?.[k] ?? "—")}</dd>
                </div>
              ))}
            </dl>
          )}
          <p className="font-mono text-[10px] text-muted-foreground break-all">bundle {d.bundle_hash}</p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Bundle Claude saw (masked, point-in-time)</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-xs">
          {items.map((it) => (
            <div
              key={it.id}
              data-testid={`bundle-item-${it.id}`}
              className={`rounded border p-2 ${focus === it.id ? "border-sky-400 bg-sky-500/10" : "border-border/50"}`}
            >
              <div className="font-mono text-[10px] text-muted-foreground">
                {it.id} · {it.kind}
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3">
                {Object.entries(it.fields).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="text-muted-foreground">{k}</dt>
                    <dd className="break-words">{v === null ? "missing" : String(v)}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  )
}
