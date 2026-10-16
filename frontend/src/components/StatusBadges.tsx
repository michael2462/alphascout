import type { ComponentState, DataSource, FreshnessStatus } from "@/api/client"
import { cn } from "@/lib/utils"

const DATA_SOURCE_STYLE: Record<DataSource, string> = {
  live: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  delayed: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  historical: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  mock: "border-fuchsia-500/50 bg-fuchsia-500/15 text-fuchsia-300",
  unavailable: "border-zinc-500/40 bg-zinc-500/10 text-zinc-400",
}

// Every market-data surface carries one of these so live, delayed, historical and mock
// values can never be confused (spec section 50).
export function DataSourceBadge({ source }: { source: DataSource }) {
  return (
    <span
      data-testid="data-source-badge"
      data-source={source}
      className={cn(
        "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-wider uppercase",
        DATA_SOURCE_STYLE[source],
      )}
    >
      {source}
    </span>
  )
}

type Tone = "good" | "warn" | "bad" | "neutral"

const TONE_STYLE: Record<Tone, string> = {
  good: "bg-emerald-400",
  warn: "bg-amber-400",
  bad: "bg-red-500",
  neutral: "bg-zinc-500",
}

export function StatusDot({ tone }: { tone: Tone }) {
  return <span aria-hidden className={cn("inline-block size-2 rounded-full", TONE_STYLE[tone])} />
}

export function componentTone(state: ComponentState): Tone {
  if (state === "ok") return "good"
  if (state === "degraded") return "warn"
  if (state === "unavailable") return "bad"
  return "neutral"
}

export function engineTone(state: string): Tone {
  if (state === "online") return "good"
  if (state === "stale") return "warn"
  if (state === "offline") return "bad"
  return "neutral"
}

const FRESHNESS_STYLE: Record<FreshnessStatus, string> = {
  fresh: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  stale: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  unavailable: "border-zinc-500/40 bg-zinc-500/10 text-zinc-400",
}

// Freshness is computed by the backend from the newest completed bar; the UI never infers it.
export function FreshnessBadge({ status }: { status: FreshnessStatus }) {
  return (
    <span
      data-testid="freshness-badge"
      data-status={status}
      className={cn(
        "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-wider uppercase",
        FRESHNESS_STYLE[status],
      )}
    >
      {status}
    </span>
  )
}
