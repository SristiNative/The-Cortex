import { expect, test } from "@playwright/test";

/**
 * Same flow as the R-a lockout repro: register lock@example.invalid, six wrong
 * passwords (each an invalid-credentials error), then the correct password shows
 * the lockout message. After the server-advertised lock window, sign-in works.
 * The API must already be on :8000; `npm run test:e2e` starts the Vite proxy.
 */
const LOCK_EMAIL = "lock@example.invalid";
const LOCK_PASSWORD = "Lockout-Valid-1";
const WRONG_PASSWORD = "wrong-password";

test.use({ video: "on", trace: "on" });

test("locked account shows the lockout message then signs in after expiry", async ({
  page,
  request,
}) => {
  test.setTimeout(180_000);

  const registered = await request.post("/api/v1/auth/register", {
    data: {
      company_name: "Lockout Journey",
      jurisdiction: "EU",
      industry: "Technology",
      email: LOCK_EMAIL,
      password: LOCK_PASSWORD,
      full_name: "Lockout User",
    },
  });
  expect(registered.status()).toBe(200);

  let retryAfterSeconds: number | null = null;
  page.on("response", (response) => {
    if (!response.url().includes("/api/v1/auth/token") || response.status() !== 403) return;
    const header = response.headers()["retry-after"];
    if (header) retryAfterSeconds = Number(header);
  });

  await page.goto("/login");
  await page.evaluate(() => localStorage.clear());
  await page.goto("/login");

  const alert = page.getByRole("alert");
  const submit = page.getByRole("button", { name: "Sign In" });
  for (let attempt = 0; attempt < 6; attempt += 1) {
    await page.getByLabel("Email").fill(LOCK_EMAIL);
    await page.getByLabel("Password", { exact: true }).fill(WRONG_PASSWORD);
    await submit.click();
    await expect(alert).toBeVisible();
    await expect(alert).toContainText(/invalid email or password/i);
    await expect(submit).toBeEnabled();
  }

  await page.getByLabel("Password", { exact: true }).fill(LOCK_PASSWORD);
  await submit.click();
  await expect(alert).toContainText(/temporarily locked/i, { timeout: 30_000 });
  expect(retryAfterSeconds).not.toBeNull();
  expect(retryAfterSeconds).toBeGreaterThan(0);

  await page.waitForTimeout(((retryAfterSeconds ?? 1) + 1) * 1000);
  await submit.click();
  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });
  await expect(page.getByRole("heading", { name: "Learner diagnostic" })).toBeVisible();
});
