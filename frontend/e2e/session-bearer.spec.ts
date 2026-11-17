import { expect, test } from "@playwright/test";

/**
 * S-02: the browser must not put the access token in the query string.
 * SSE uses fetchEventSource with Authorization: Bearer (see assessmentStream).
 * The Playwright job (S-08) collects every spec under frontend/e2e.
 */
test("diagnostic request sends Bearer and never ?token=", async ({ page }) => {
  const email = `e2e-session-${Date.now()}@example.invalid`;
  const apiCalls: { url: string; authorization: string }[] = [];

  page.on("request", (request) => {
    if (!request.url().includes("/api/v1/")) return;
    apiCalls.push({
      url: request.url(),
      authorization: request.headers()["authorization"] ?? "",
    });
  });

  await page.goto("/register");
  await page.getByLabel("Company Name").fill("Astra Session E2E");
  await page.getByLabel("Full Name").fill("Session Learner");
  await page.getByLabel("Work Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill("E2E-Learner-2026!");
  await page.getByLabel("Confirm Password").fill("E2E-Learner-2026!");
  await page.getByRole("button", { name: "Create Account →" }).click();

  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });
  await page.getByLabel("Current role").fill("Analyst");
  await page.getByLabel("Learning goal").fill("Evidence a control decision");
  await page.getByRole("button", { name: "Continue →" }).click();

  await expect
    .poll(() => apiCalls.some((call) => call.url.includes("/api/v1/diagnostic/attempts")))
    .toBe(true);

  for (const call of apiCalls) {
    const url = new URL(call.url);
    expect(url.searchParams.has("token"), call.url).toBe(false);
  }

  const diagnostic = apiCalls.find((call) => call.url.includes("/api/v1/diagnostic/attempts"));
  expect(diagnostic?.authorization).toMatch(/^Bearer\s+\S+/);
});
