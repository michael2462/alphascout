import {
  Activity,
  BarChart3,
  BookOpen,
  FlaskConical,
  LayoutDashboard,
  LineChart,
  Search,
  Settings,
} from "lucide-react"
import { NavLink, Outlet } from "react-router-dom"

import { PaperBanner } from "@/components/PaperBanner"
import { cn } from "@/lib/utils"

export const NAV = [
  { to: "/", label: "Overview", icon: LayoutDashboard, milestone: null },
  { to: "/research", label: "Research", icon: Search, milestone: null },
  { to: "/predictions", label: "Predictions", icon: LineChart, milestone: "M5" },
  { to: "/trading", label: "Live Trading", icon: Activity, milestone: "M7" },
  { to: "/analytics", label: "Analytics", icon: BarChart3, milestone: null },
  { to: "/experiments", label: "Experiments", icon: FlaskConical, milestone: "M8" },
  { to: "/journal", label: "Trade Journal", icon: BookOpen, milestone: "M7" },
  { to: "/settings", label: "Settings", icon: Settings, milestone: null },
] as const

export function Layout() {
  return (
    <div className="flex min-h-svh flex-col">
      <PaperBanner />
      <div className="flex flex-1">
        <aside className="hidden w-56 shrink-0 border-r border-border/60 bg-card/30 md:block">
          <div className="px-5 py-5">
            <div className="text-sm font-semibold tracking-tight">AlphaScout AI</div>
            <div className="text-[11px] text-muted-foreground">Experimental research platform</div>
          </div>
          <nav className="flex flex-col gap-0.5 px-2" aria-label="Main">
            {NAV.map(({ to, label, icon: Icon, milestone }) => (
              <NavLink
                key={to}
                to={to}
                end={to === "/"}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-2.5 rounded-md px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground",
                    isActive && "bg-muted text-foreground",
                  )
                }
              >
                <Icon className="size-4" aria-hidden />
                <span className="flex-1">{label}</span>
                {milestone && (
                  <span className="font-mono text-[10px] text-muted-foreground/60">{milestone}</span>
                )}
              </NavLink>
            ))}
          </nav>
        </aside>
        <main className="min-w-0 flex-1 px-6 py-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
