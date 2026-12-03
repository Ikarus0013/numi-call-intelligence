/**
 * NUM-565 — Public /activate/[token] page.
 *
 * Backend is fully mocked via page.route(). The activate page is public so
 * no AuthContext seeding is required. Locale is forced to `en` so assertions
 * match the English catalog (default request locale is `de`).
 *
 * Covers the four token states required by NUM-565's Done-when bar:
 *   - valid token → preview shows form, activate stores session + redirects
 *   - expired token → "ask your manager" state
 *   - revoked token → "ask your manager" state
 *   - already-consumed token → "ask your manager" state
 *
 * Plus: race where the token is invalidated between preview and activate,
 *       account-already-exists conflict, and rate-limit error surfacing.
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const TOKEN = "preview-tok.sig8";
const VALID_EMAIL = "newrep@numi-e2e.test";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function seedLocaleCookie(page: Page) {
  await page.context().addCookies([
    {
      name: "NEXT_LOCALE",
      value: "en",
      url: "http://localhost:3000",
    },
  ]);
}

/**
 * Backend collapses invalid/expired/revoked/consumed previews into a single
 * 400. We parametrise the test so it's clear all four are covered.
 */
const INVALID_PREVIEW_CASES = [
  { name: "expired", detail: "Invalid or expired invite." },
  { name: "revoked", detail: "Invalid or expired invite." },
  { name: "consumed", detail: "Invalid or expired invite." },
] as const;

test.describe("NUM-565 — Activate page", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  test("valid token: preview shows form, activate stores session + redirects to /dashboard", async ({
    page,
  }) => {
    await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
      fulfillJson(route, 200, { email: VALID_EMAIL, role: "rep" }),
    );

    let activateBody: { token?: string; password?: string; name?: string } = {};
    await page.route("**/api/invites/activate", async (route) => {
      activateBody = JSON.parse(route.request().postData() ?? "{}");
      await fulfillJson(route, 200, {
        access_token: "access.activate.stub",
        refresh_token: "refresh.activate.stub",
        role: "rep",
        rep_id: "u-new",
        name: "Anna Newrep",
        token_type: "bearer",
      });
    });

    // bootstrapSession will fetch /auth/v2/me with the new access token.
    await page.route("**/auth/v2/me", (route) =>
      fulfillJson(route, 200, {
        user_id: "u-new",
        name: "Anna Newrep",
        email: VALID_EMAIL,
        workspace_id: "ws-1",
        role: "rep",
        session_id: "s-new",
        workspaces: [{ id: "ws-1", name: "Acme Sales", role: "member" }],
      }),
    );

    // /dashboard isn't part of this slice, so stub it as a blank 200 so the
    // post-activation navigation resolves and we can assert the URL change.
    await page.route("**/dashboard", (route) =>
      route.fulfill({
        status: 200,
        contentType: "text/html",
        body: "<html><body>dashboard-stub</body></html>",
      }),
    );

    await page.goto(`/activate/${TOKEN}`);

    await expect(
      page.getByRole("heading", { name: /set your password/i }),
    ).toBeVisible();
    await expect(page.getByText(VALID_EMAIL)).toBeVisible();

    await page.getByLabel(/your name/i).fill("Anna Newrep");
    // Strong enough to clear zxcvbn score >= 3.
    await page.getByLabel(/^password$/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByLabel(/confirm password/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByRole("button", { name: /activate account/i }).click();

    await page.waitForURL(/\/dashboard/);

    expect(activateBody.token).toBe(TOKEN);
    expect(activateBody.name).toBe("Anna Newrep");
    expect(activateBody.password).toBe("Tr0ub4dor&3Tr0ub4dor&3");

    // Refresh token landed in localStorage just like the login flow.
    const stored = await page.evaluate(() =>
      localStorage.getItem("cc_refresh_token"),
    );
    expect(stored).toBe("refresh.activate.stub");
  });

  for (const { name, detail } of INVALID_PREVIEW_CASES) {
    test(`${name} token: renders the "ask your manager" state`, async ({
      page,
    }) => {
      await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
        fulfillJson(route, 400, { detail }),
      );

      await page.goto(`/activate/${TOKEN}`);

      await expect(
        page.getByRole("heading", { name: /invite no longer valid/i }),
      ).toBeVisible();
      await expect(page.getByText(/ask your manager to resend/i)).toBeVisible();
      // No password form rendered.
      await expect(page.getByLabel(/^password$/i)).toHaveCount(0);
    });
  }

  test("token invalidated between preview and activate falls back to invalid state", async ({
    page,
  }) => {
    await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
      fulfillJson(route, 200, { email: VALID_EMAIL, role: "rep" }),
    );
    await page.route("**/api/invites/activate", (route) =>
      fulfillJson(route, 400, { detail: "Invalid or expired invite." }),
    );

    await page.goto(`/activate/${TOKEN}`);
    await expect(
      page.getByRole("heading", { name: /set your password/i }),
    ).toBeVisible();

    await page.getByLabel(/your name/i).fill("Anna Newrep");
    await page.getByLabel(/^password$/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByLabel(/confirm password/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByRole("button", { name: /activate account/i }).click();

    await expect(
      page.getByRole("heading", { name: /invite no longer valid/i }),
    ).toBeVisible();
  });

  test("409 account exists shows sign-in link and keeps the form mounted", async ({
    page,
  }) => {
    await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
      fulfillJson(route, 200, { email: VALID_EMAIL, role: "rep" }),
    );
    await page.route("**/api/invites/activate", (route) =>
      fulfillJson(route, 409, {
        detail: "An account with this email already exists.",
      }),
    );

    await page.goto(`/activate/${TOKEN}`);
    await page.getByLabel(/your name/i).fill("Anna Newrep");
    await page.getByLabel(/^password$/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByLabel(/confirm password/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByRole("button", { name: /activate account/i }).click();

    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: /account with this email already exists/i }),
    ).toBeVisible();
    // Sign-in link in the same alert region.
    await expect(
      page.getByRole("alert").getByRole("link", { name: /sign in/i }),
    ).toBeVisible();
    // Form is still mounted so the user could pivot to /login or try again.
    await expect(
      page.getByRole("button", { name: /activate account/i }),
    ).toBeVisible();
  });

  test("password mismatch is caught client-side before POSTing", async ({
    page,
  }) => {
    await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
      fulfillJson(route, 200, { email: VALID_EMAIL, role: "rep" }),
    );

    let activateCalled = false;
    await page.route("**/api/invites/activate", (route) => {
      activateCalled = true;
      return fulfillJson(route, 500, { detail: "should not be reached" });
    });

    await page.goto(`/activate/${TOKEN}`);
    await page.getByLabel(/your name/i).fill("Anna Newrep");
    await page.getByLabel(/^password$/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByLabel(/confirm password/i).fill("different-value");
    await page.getByRole("button", { name: /activate account/i }).click();

    await expect(page.getByText(/passwords do not match/i)).toBeVisible();
    expect(activateCalled).toBe(false);
  });

  test("429 rate-limit surfaces a friendly error", async ({ page }) => {
    await page.route(`**/api/invites/preview/${TOKEN}`, (route) =>
      fulfillJson(route, 200, { email: VALID_EMAIL, role: "rep" }),
    );
    await page.route("**/api/invites/activate", (route) =>
      fulfillJson(route, 429, {
        detail: "Too many requests — please try again later.",
      }),
    );

    await page.goto(`/activate/${TOKEN}`);
    await page.getByLabel(/your name/i).fill("Anna Newrep");
    await page.getByLabel(/^password$/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByLabel(/confirm password/i).fill("Tr0ub4dor&3Tr0ub4dor&3");
    await page.getByRole("button", { name: /activate account/i }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: /too many requests/i }),
    ).toBeVisible();
  });
});
