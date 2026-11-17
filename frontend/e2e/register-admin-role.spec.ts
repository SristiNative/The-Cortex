import { test, expect } from "@playwright/test";

test("new org admin sees admin navigation right after registration", async ({ page }) => {
  const email = `e2e-admin-${Date.now()}@example.invalid`;
  const password = "E2E-Admin-Role-2026!";

  await page.goto("/register");
  await page.getByLabel("Company Name").fill("Astra E2E Admin Org");
  await page.getByLabel("Full Name").fill("E2E Admin");
  await page.getByLabel("Work Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm Password").fill(password);
  await page.getByRole("button", { name: "Create Account →" }).click();

  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });
  await page.getByRole("button", { name: "Skip diagnostic" }).click();
  await page.getByLabel("Why are you skipping?").fill("Curriculum already known.");
  await page.getByRole("button", { name: "Confirm audited skip" }).click();

  await expect(page).toHaveURL(/\/practices/, { timeout: 30_000 });
  const sidebar = page.locator("#primary-sidebar");
  await expect(sidebar.getByText("Admin", { exact: true })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "Team" })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "Instructor" })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "Settings" })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: "Scenario studio" })).toBeVisible();
});
