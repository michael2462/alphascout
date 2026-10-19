import { expect, test } from "@playwright/test"

const ROUTES = [
  "/",
  "/research",
  "/predictions",
  "/trading",
  "/analytics",
  "/experiments",
  "/journal",
  "/settings",
]

test("PAPER TRADING banner is visible on every route", async ({ page }) => {
  for (const route of ROUTES) {
    await page.goto(route)
    const banner = page.getByTestId("paper-banner")
    await expect(banner, route).toBeVisible()
    await expect(banner).toContainText("PAPER TRADING")
  }
})

test("unbuilt screens say so instead of showing data", async ({ page }) => {
  await page.goto("/predictions")
  await expect(page.getByTestId("not-implemented")).toContainText("Not implemented yet")
})

test("overview shows honest unavailable states and no fabricated values", async ({ page }) => {
  await page.goto("/")
  await expect(page.getByTestId("engine-status")).toContainText("Online")
  await expect(page.getByTestId("component-broker")).toHaveAttribute(
    "data-status",
    /not_configured|not_implemented/,
  )
  // Market data is either plainly unavailable or reports the live probe and stored history.
  await expect(page.getByTestId("component-market-data")).toContainText(
    /Market data unavailable|Live IEX feed/,
  )
  await expect(page.getByTestId("component-predictions")).toContainText("Kronos unavailable")
  await expect(page.getByTestId("portfolio-card")).toContainText("Portfolio data unavailable")
  await expect(page.getByTestId("portfolio-card").getByTestId("data-source-badge")).toHaveAttribute(
    "data-source",
    "unavailable",
  )
  // Nothing on the overview is ever labelled mock.
  for (const badge of await page.getByTestId("data-source-badge").all()) {
    await expect(badge).toHaveAttribute("data-source", /^(live|historical|unavailable)$/)
  }
  // No dollar amounts exist anywhere until a broker is connected.
  expect(await page.locator("main").innerText()).not.toMatch(/\$\s?\d/)
})

test("stop-new-trades command round-trips through the engine", async ({ page }) => {
  await page.goto("/")
  const controls = page.getByTestId("bot-controls")
  await expect(page.getByTestId("bot-entries")).toHaveText("Allowed")

  await controls.getByRole("button", { name: "Stop new trades" }).click()
  await expect(controls).toContainText("Blocks new entries")
  await controls.getByRole("button", { name: "Confirm" }).click()

  // Applied by the engine process (heartbeat 5s), not by the API.
  await expect(page.getByTestId("last-command")).toContainText("applied", { timeout: 15_000 })
  await expect(page.getByTestId("bot-entries")).toHaveText("Blocked", { timeout: 10_000 })

  // Restore state for subsequent runs.
  await controls.getByRole("button", { name: "Allow new trades" }).click()
  await controls.getByRole("button", { name: "Confirm" }).click()
  await expect(page.getByTestId("bot-entries")).toHaveText("Allowed", { timeout: 15_000 })
})

test("settings shows server config and honest market-data coverage", async ({ page }) => {
  await page.goto("/settings")
  const config = page.getByTestId("config-card")
  await expect(config).toContainText("PAPER")
  await expect(config).toContainText("https://paper-api.alpaca.markets")
  // Coverage either lists stored historical bars or states plainly that none exist.
  const coverage = page.getByTestId("coverage-card")
  await expect(coverage).toBeVisible()
  const badge = coverage.getByTestId("data-source-badge")
  await expect(badge).toHaveAttribute("data-source", /^(historical|unavailable)$/)
  await expect(page.getByTestId("ingestions-card")).toBeVisible()
})

test("freshness card shows provider, feed, as-of, received and status per probe", async ({ page }) => {
  await page.goto("/")
  const card = page.getByTestId("freshness-card")
  await expect(card).toBeVisible()
  const rows = card.getByTestId("freshness-live")
  await expect(rows.first()).toBeVisible()
  for (const row of await rows.all()) {
    await expect(row).toContainText("alpaca · IEX")
    const badge = row.getByTestId("freshness-badge")
    const status = await badge.getAttribute("data-status")
    expect(status).toMatch(/^(fresh|stale|unavailable)$/)
    if (status === "unavailable") {
      await expect(row.getByTestId("freshness-as-of")).toHaveText("—")
    } else {
      // An observation always carries both timestamps (ET).
      await expect(row.getByTestId("freshness-as-of")).toContainText("ET")
      await expect(row.getByTestId("freshness-received")).toContainText("ET")
    }
    // "live" may only appear next to a fresh observation.
    if (status !== "fresh") {
      await expect(row.locator('[data-source="live"]')).toHaveCount(0)
    }
  }
})

test("settings labels the universe as a survivorship-biased development universe", async ({ page }) => {
  await page.goto("/settings")
  const card = page.getByTestId("universe-card")
  await expect(card).toBeVisible()
  const universes = card.getByTestId("universe")
  if ((await universes.count()) === 0) {
    await expect(card.getByTestId("universe-empty")).toContainText("No universe has been frozen")
    return
  }
  for (const u of await universes.all()) {
    await expect(u.getByTestId("universe-kind")).toHaveText("development")
    await expect(u.getByTestId("universe-warning")).toContainText("survivorship-biased")
    await expect(u.getByTestId("universe-hash")).toHaveText(/^[0-9a-f]{64}$/)
    await expect(u.getByTestId("universe-scope")).toContainText("US-listed liquid equities")
  }
})

test("settings lists the data integrity boundaries with their source", async ({ page }) => {
  await page.goto("/settings")
  const card = page.getByTestId("boundaries-card")
  await expect(card).toContainText("Missing bars are never filled")
  for (const [sym, kind, from] of [
    ["FIG", "identity start", "2025-07-31"],
    ["GRML", "identity start", "2025-06-09"],
    ["CTVA", "discontinuity", "2026-10-01"],
  ]) {
    const row = card.locator(`[data-testid="boundary"][data-symbol="${sym}"]`)
    await expect(row).toContainText(kind)
    await expect(row).toContainText(`from ${from}`)
    await expect(row).toContainText("source: M2 Alpaca validation 2026-10-16")
  }
})

test("analytics shows backtests with provenance, $ and R, and a locked holdout", async ({ page }) => {
  await page.goto("/analytics")
  await expect(page.getByTestId("holdout-status")).toContainText("2026-04-16")
  await expect(page.getByTestId("holdout-status")).toContainText("not evaluated")
  if ((await page.getByTestId("run-row").count()) === 0) {
    await expect(page.getByTestId("backtests-empty")).toBeVisible()
    return
  }
  await expect(page.getByTestId("run-warning")).toContainText("development evidence only")
  await expect(page.getByTestId("prov-boundary-registry")).toHaveText(/^[0-9a-f]{64}$/)
  await expect(page.getByTestId("prov-config")).toHaveText(/^[0-9a-f]{64}$/)
  await expect(page.getByTestId("prov-git")).toContainText(/[0-9a-f]{40}/)
  for (const s of ["optimistic", "baseline", "conservative"]) {
    const row = page.getByTestId(`scenario-${s}-ledger`)
    await expect(row).toContainText("R")
    await expect(row).toContainText("$")
  }
  if ((await page.getByTestId("portfolio-funnel").count()) > 0) {
    // Evaluation order: capacity is applied before any entry check runs.
    await expect(page.getByTestId("portfolio-funnel-entry_checks_evaluated")).toBeVisible()
    await expect(page.getByTestId("portfolio-funnel-executed")).toBeVisible()
    await expect(page.getByTestId("funnel-card")).not.toContainText("passed entry checks")
  }
})

test("research shows the gate configuration, spend and contamination labelling", async ({ page }) => {
  await page.goto("/research")
  await expect(page.getByTestId("research-contamination-note")).toContainText("contaminated")
  await expect(page.getByTestId("research-model")).toContainText("claude-opus-5-5")
  await expect(page.getByTestId("research-model")).toContainText("effort medium")
  await expect(page.getByTestId("research-gates")).toBeVisible()
  if ((await page.getByTestId("research-gate-row").count()) > 0) {
    await page.getByTestId("research-gate-row").first().click()
    await expect(page.getByTestId("research-gate-detail")).toBeVisible()
    await expect(page.getByTestId("bundle-item-P1")).toBeVisible()
  } else {
    await expect(page.getByTestId("research-gates-empty")).toBeVisible()
  }
})
