/**
 * NUM-1477 — /login must honor an existing session.
 *
 * AuthContext's mount-time silent refresh (POST /auth/v2/refresh, then
 * /auth/v2/me) repopulates `currentUser` in the background — this is exactly how
 * the desktop Google flow signs in: it writes cc_refresh_token and reloads the
 * app origin. Before this fix the login page never checked that session, so a
 * signed-in user landed back on the sign-in form and every successful desktop
 * sign-in visually looked like a failure (Ron's 08-13 report).
 *
 * Seeds cc_refresh_token + stubs /auth/v2/refresh and /auth/v2/me, then hits the
 * `/` entry path (which lands on /login) and asserts the user is routed to their
 * home path. The logged-out path still shows the form.
 */

import { test, expect, type Page, type Route } from "@playwright/test";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function userFixture(productMode: "sales" | "meeting") {
  return {
    user_id: "u-1",
    name: "Founder",
    email: "founder@numi-e2e.test",
    locale: "en",
    workspace_id: "ws-1",
    role: "owner",
    session_id: "sess-1",
    workspaces: [{ id: "ws-1", name: "Acme", role: "owner" }],
    consentAttested: true,
    consentRequiredCopyVersion: "v1",
    productMode,
  };
}

/** Stub a valid, refreshable session for `productMode`. */
async function mockSession(page: Page, productMode: "sales" | "meeting") {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  // The refresh token is read from localStorage before AuthProvider mounts, so
  // seed it via an init script (runs before any app JS on every navigation).
  await page.addInitScript(() => {
    localStorage.setItem("cc_refresh_token", "stub.refresh.seed");
  });
  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, {
      access_token: "stub.access",
      refresh_token: "stub.refresh.rotated",
    }),
  );
  await page.route("**/auth/v2/me", (r) =>
    fulfillJson(r, 200, userFixture(productMode)),
  );
  // (meet) landing fetches GET /meetings as XHR; let the document nav through.
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, []);
  });
  await page.route("**/dashboard/**", (r) => fulfillJson(r, 200, {}));
}

test("a signed-in visit to / lands on the user's home path, not the login form", async ({
  page,
}) => {
  await mockSession(page, "meeting");
  // `/` server-redirects to /login; the guard must then route the live session
  // on to /meetings rather than showing the form.
  await page.goto("/");
  await page.waitForURL(/\/meetings(\?|$|\/)/);
  await expect(page).not.toHaveURL(/\/login/);
  // The sign-in form must never have been left on screen.
  await expect(page.getByLabel(/password/i)).toHaveCount(0);
});

test("a sales session visiting /login is routed to /dashboard", async ({
  page,
}) => {
  await mockSession(page, "sales");
  await page.goto("/login");
  await page.waitForURL(/\/dashboard(\?|$|\/)/);
});

test("a logged-out visit to /login still shows the sign-in form", async ({
  page,
}) => {
  // Pin the locale so label copy is English (default is DE) — same as the
  // signed-in cases above.
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  // No seeded token: the silent refresh finds nothing and the form renders.
  let refreshCalled = false;
  await page.route("**/auth/v2/refresh", (r) => {
    refreshCalled = true;
    return fulfillJson(r, 401, { detail: "no token" });
  });
  await page.goto("/login");
  await expect(page.getByLabel(/email/i)).toBeVisible();
  await expect(page.getByLabel(/password/i)).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
  expect(refreshCalled).toBe(false);
});
