import { ShieldAlert } from "lucide-react"

// Persistent and non-dismissable by design (spec section 3): every screen states PAPER TRADING.
export function PaperBanner() {
  return (
    <div
      role="status"
      data-testid="paper-banner"
      className="flex items-center justify-center gap-2 border-b border-amber-500/40 bg-amber-500/15 px-4 py-1.5 text-xs font-semibold tracking-[0.2em] text-amber-300"
    >
      <ShieldAlert className="size-3.5" aria-hidden />
      PAPER TRADING · SIMULATED ORDERS ONLY · NO REAL MONEY
    </div>
  )
}
