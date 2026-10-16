import { defineConfig, devices } from "@playwright/test"

// Runs against the full docker compose stack (frontend :8080 -> api -> postgres <- engine),
// so the command round-trip test exercises the real engine process.
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  retries: 0,
  reporter: [["list"]],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://127.0.0.1:8080",
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
})
