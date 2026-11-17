import { defineConfig, devices } from "@playwright/test";

/**
 * E2E expects the FastAPI app on :8000 (see login flow + Vite proxy).
 * Start API: `uvicorn api.main:app --reload --port 8000` from repo root with deps + DATABASE_URL as needed.
 */
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  reporter: [["list"]],
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000",
    trace: "on-first-retry",
    // This Playwright has no --video CLI flag. The harness and CI set
    // PLAYWRIGHT_VIDEO=on so traces (via --trace) and video land in the
    // evidence / artifact directory. Local runs stay video-off.
    video: process.env.PLAYWRIGHT_VIDEO === "on" ? "on" : "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: process.env.PLAYWRIGHT_SKIP_WEBSERVER
    ? undefined
    : {
        command: "npm run dev",
        url: "http://localhost:3000",
        reuseExistingServer: !process.env.CI,
        timeout: 120_000,
      },
});
