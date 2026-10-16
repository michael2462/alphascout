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
