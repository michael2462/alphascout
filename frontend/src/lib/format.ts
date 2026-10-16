const etTime = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
})

const etDateTime = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  weekday: "short",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
})

export function fmtEtTime(iso: string | null): string {
  return iso ? `${etTime.format(new Date(iso))} ET` : "—"
}

export function fmtEtDateTime(iso: string | null): string {
  return iso ? `${etDateTime.format(new Date(iso))} ET` : "—"
}

export function humanize(snake: string): string {
  return snake.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase())
}

const etDate = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" })

export function fmtEtDate(iso: string | null): string {
  return iso ? etDate.format(new Date(iso)) : "—"
}

// Compact age for freshness displays: 45s, 3m 20s, 2h 5m, 3d 4h.
export function fmtAge(seconds: number | null): string {
  if (seconds === null) return "—"
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`
}
