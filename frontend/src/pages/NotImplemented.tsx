// Screens are built only when their backend exists (spec section 58: never fake functionality).
export function NotImplemented({ title, milestone }: { title: string; milestone: string }) {
  return (
    <div className="space-y-2">
      <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
      <p data-testid="not-implemented" className="text-sm text-muted-foreground">
        Not implemented yet. This screen is delivered in milestone {milestone}; until then there is
        no data to show.
      </p>
    </div>
  )
}
