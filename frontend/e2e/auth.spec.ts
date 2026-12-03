/**
 * E2E smoke: login → (switch workspace if multiple) → logout
 *
 * Required env vars:
 *   E2E_EMAIL     — valid test account email
 *   E2E_PASSWORD  — test account password
 *
 * Optional:
 *   E2E_WORKSPACE_SWITCH_NAME  — target workspace name to switch to
 *                               (only tested when user has ≥2 workspaces)
 */

import { test, expect } from "@playwright/test";

const EMAIL = process.env.E2E_EMAIL ?? "test@example.com";
const PASSWORD = process.env.E2E_PASSWORD ?? "test-password";
const WORKSPACE_SWITCH_NAME = process.env.E2E_WORKSPACE_SWITCH_NAME ?? "";

test.describe("Auth flow", () => {
  // Legacy flow specs against /register, /reset-password, /verify-email — these
  // hit a real backend OR assert against pre-NUM-399 copy and self-skip when
  // E2E creds aren't supplied. NUM-624 mocked-backend coverage lives in
  // num399-flow.spec.ts.
  test.skip(
    !process.env.E2E_EMAIL || !process.env.E2E_PASSWORD,
    "set E2E_EMAIL + E2E_PASSWORD to run the live-backend auth flow",
  );

  test("login → (optional: switch workspace) → logout", async ({ page }) => {
    // ----------------------------------------------------------------
    // 1. Navigate to login
    // ----------------------------------------------------------------
    await page.goto("/login");
    await expect(page).toHaveURL(/\/login/);

    // ----------------------------------------------------------------
    // 2. Fill credentials and submit
    // ----------------------------------------------------------------
    await page.getByLabel(/email/i).fill(EMAIL);
    await page.getByLabel(/password/i).fill(PASSWORD);
    await page.getByRole("button", { name: /sign in/i }).click();

    // Should land on dashboard or calls after login
    await expect(page).toHaveURL(/\/(dashboard|calls)/);
    // Sidebar should be visible
    await expect(page.getByRole("navigation")).toBeVisible();

    // ----------------------------------------------------------------
    // 3. Switch workspace (only if env var provided)
    // ----------------------------------------------------------------
    if (WORKSPACE_SWITCH_NAME) {
      // The workspace switcher button shows the current workspace name
      const switcher = page.locator("aside").getByRole("button").filter({
        hasNot: page.locator("[aria-label]"),
      }).first();

      await switcher.click();

      // Click the target workspace
      await page.getByRole("button", { name: WORKSPACE_SWITCH_NAME }).click();

      // Header should update without full reload — sidebar still visible
      await expect(page.getByRole("navigation")).toBeVisible();

      // Workspace name in the sidebar should now reflect the switched workspace
      await expect(page.locator("aside")).toContainText(WORKSPACE_SWITCH_NAME);
    }

    // ----------------------------------------------------------------
    // 4. Logout
    // ----------------------------------------------------------------
    await page.getByRole("button", { name: /sign out/i }).click();
    await expect(page).toHaveURL(/\/login/);

    // ----------------------------------------------------------------
    // 5. Verify auth state is cleared (hard refresh to /dashboard → /login)
    // ----------------------------------------------------------------
    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login/);
  });

  test("register page renders", async ({ page }) => {
    await page.goto("/register");
    await expect(page.getByRole("heading", { name: /create/i })).toBeVisible();
    await expect(page.getByLabel(/email/i)).toBeVisible();
    await expect(page.getByLabel(/workspace/i)).toBeVisible();
    await expect(page.getByLabel(/password/i)).toBeVisible();
  });

  test("reset password request page renders", async ({ page }) => {
    await page.goto("/reset-password");
    await expect(page.getByRole("heading", { name: /reset/i })).toBeVisible();
    await expect(page.getByLabel(/email/i)).toBeVisible();
  });

  test("verify-email with missing token shows error", async ({ page }) => {
    await page.goto("/verify-email");
    await expect(page.getByRole("heading", { name: /failed|error/i })).toBeVisible({ timeout: 5000 });
  });
});
