import { Route, Routes } from "react-router-dom"

import { Layout, NAV } from "@/components/Layout"
import { AnalyticsPage } from "@/pages/Analytics"
import { NotImplemented } from "@/pages/NotImplemented"
import { Overview } from "@/pages/Overview"
import { ResearchPage } from "@/pages/Research"
import { SettingsPage } from "@/pages/Settings"

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Overview />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/analytics" element={<AnalyticsPage />} />
        <Route path="/research" element={<ResearchPage />} />
        {NAV.filter((n) => n.milestone !== null).map((n) => (
          <Route
            key={n.to}
            path={n.to}
            element={<NotImplemented title={n.label} milestone={n.milestone ?? ""} />}
          />
        ))}
        <Route path="*" element={<NotImplemented title="Not found" milestone="—" />} />
      </Route>
    </Routes>
  )
}
