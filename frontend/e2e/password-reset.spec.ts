import { test, expect } from "@playwright/test";

test("admin issues a reset link and the user signs in with the new password", async ({ page }) => {
  const stamp = Date.now();
  const email = `e2e-reset-${stamp}@example.invalid`;
  const oldPassword = `Old-${stamp}-Pass!`;
  const newPassword = `New-${stamp}-Pass!`;

  await page.goto("/register");
  await page.getByLabel("Company Name").fill("Astra Reset E2E");
  await page.getByLabel("Full Name").fill("Reset Admin");
  await page.getByLabel("Work Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(oldPassword);
  await page.getByLabel("Confirm Password").fill(oldPassword);
  await page.getByRole("button", { name: "Create Account →" }).click();
  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });

  // Registration stores no role, so a fresh sign-in is what shows Settings.
  await page.evaluate(() => window.localStorage.clear());
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(oldPassword);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });

  await page.goto("/settings");
  await page.getByRole("button", { name: "Users" }).click();
  await expect(page.getByText(email)).toBeVisible();
  await page.getByRole("button", { name: `Issue reset link for ${email}` }).click();
  const link = (await page.getByTestId("password-reset-link").innerText()).trim();
  expect(link).toContain("/reset-password#token=");
  expect(link).not.toContain("?token=");
  await expect(page.getByText(/SMTP delivery is deferred/i)).toBeVisible();

  await page.goto(link);
  await expect(page.getByRole("heading", { name: "Set a new password" })).toBeVisible();
  await expect(page).toHaveURL(/\/reset-password$/);
  await page.getByLabel("New password", { exact: true }).fill(newPassword);
  await page.getByLabel("Confirm new password", { exact: true }).fill(newPassword);
  await page.getByRole("button", { name: "Update password" }).click();
  await expect(page.getByText("Password updated. Sign in with your new password.")).toBeVisible();

  await page.evaluate(() => window.localStorage.clear());
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(newPassword);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page).toHaveURL(/\/onboarding/, { timeout: 30_000 });

  await page.evaluate(() => window.localStorage.clear());
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(oldPassword);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});
