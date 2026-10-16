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
  await expect(page.getByTestId("component-market-data")).toContainText(
    "Market data unavailable",
  )
  await expect(page.getByTestId("component-predictions")).toContainText("Kronos unavailable")
  await expect(page.getByTestId("portfolio-card")).toContainText("Portfolio data unavailable")
  for (const badge of await page.getByTestId("data-source-badge").all()) {
    await expect(badge).toHaveAttribute("data-source", "unavailable")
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
