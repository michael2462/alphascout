import { useQuery } from "@tanstack/react-query"

import { api, type FreshnessEntry } from "@/api/client"
import { DataSourceBadge, FreshnessBadge } from "@/components/StatusBadges"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { fmtAge, fmtEtDate, fmtEtTime } from "@/lib/format"

// Market-data freshness exactly as the backend computes it: provider, feed, as-of (end of the
// newest completed bar), received time and fresh / stale / unavailable. Nothing is inferred here.
export function FreshnessCard({ pollMs }: { pollMs: number }) {
  const q = useQuery({ queryKey: ["freshness"], queryFn: api.freshness, refetchInterval: pollMs })

  return (
    <Card data-testid="freshness-card">
      <CardHeader className="flex flex-row items-center justify-between">
        <CardTitle className="text-sm">Market data freshness</CardTitle>
        {q.data && (
          <span className="font-mono text-[11px] text-muted-foreground">
            fresh = bar ended ≤ {fmtAge(q.data.max_age_s["1"] ?? null)} ago (1m bars)
          </span>
        )}
      </CardHeader>
      <CardContent>
        {q.isError ? (
          <p className="text-sm text-muted-foreground">Freshness unavailable: backend not reachable.</p>
        ) : !q.data ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Series</th>
                  <th className="pr-3 font-medium">Provider · feed</th>
                  <th className="pr-3 font-medium">Status</th>
                  <th className="pr-3 font-medium">As of</th>
                  <th className="pr-3 font-medium">Received</th>
                  <th className="pr-3 text-right font-medium">Age</th>
                  <th className="font-medium">Note</th>
                </tr>
              </thead>
              <tbody>
                {[...q.data.live, ...q.data.stored].map((e) => (
                  <Row key={`${e.kind}-${e.provider}-${e.feed}-${e.timeframe_minutes}-${e.symbol}`} e={e} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

function Row({ e }: { e: FreshnessEntry }) {
  const series = e.symbol ?? `${e.symbols} symbols`
  return (
    <tr
      data-testid={`freshness-${e.kind}`}
      data-symbol={e.symbol ?? ""}
      className="border-t border-border/50 align-top"
    >
      <td className="py-1 pr-3 font-medium">
        {series}
        <div className="text-[10px] font-normal text-muted-foreground">
          {e.kind === "live" ? "live probe" : "stored history"} · {e.timeframe_minutes}m
        </div>
      </td>
      <td className="pr-3 font-mono">
        {e.provider} · {e.feed.toUpperCase()}
      </td>
      <td className="pr-3">
        <div className="flex flex-wrap items-center gap-1">
          <FreshnessBadge status={e.status} />
          {e.data_source !== "unavailable" && <DataSourceBadge source={e.data_source} />}
        </div>
      </td>
      <td className="pr-3 font-mono tabular-nums" data-testid="freshness-as-of">
        {e.as_of ? <Stamp iso={e.as_of} /> : "—"}
      </td>
      <td className="pr-3 font-mono tabular-nums" data-testid="freshness-received">
        {e.received_at ? <Stamp iso={e.received_at} /> : "—"}
      </td>
      <td className="pr-3 text-right font-mono tabular-nums">{fmtAge(e.age_s)}</td>
      <td className="max-w-72 text-muted-foreground">{e.error ?? ""}</td>
    </tr>
  )
}

function Stamp({ iso }: { iso: string }) {
  return (
    <>
      {fmtEtTime(iso)}
      <div className="text-[10px] text-muted-foreground">{fmtEtDate(iso)}</div>
    </>
  )
}
