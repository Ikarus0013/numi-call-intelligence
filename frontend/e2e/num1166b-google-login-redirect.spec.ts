/**
 * NUM-1166 follow-up — Google-login post-auth redirect must branch on
 * productMode. The callback page hardcoded /dashboard, so a meeting-mode
 * account signing in with Google landed in the sales app (Ron's report).
 *
 * Drives the real /auth/google/callback page with a token pair in the query
 * (as the backend redirect supplies for existing-workspace users) and a mocked
 * /auth/v2/me, asserting meeting → /meetings and sales → /dashboard.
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

async function mockSession(page: Page, productMode: "sales" | "meeting") {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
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
  // Dashboard data (sales landing) — keep it from erroring the route out.
  await page.route("**/dashboard/**", (r) => fulfillJson(r, 200, {}));
}

test("Google login for a meeting account lands in /meetings", async ({
  page,
}) => {
  await mockSession(page, "meeting");
  await page.goto(
    "/auth/google/callback?access_token=stub.access&refresh_token=stub.refresh",
  );
  await page.waitForURL(/\/meetings(\?|$|\/)/);
});

test("Google login for a sales account still lands in /dashboard", async ({
  page,
}) => {
  await mockSession(page, "sales");
  await page.goto(
    "/auth/google/callback?access_token=stub.access&refresh_token=stub.refresh",
  );
  await page.waitForURL(/\/dashboard(\?|$|\/)/);
});
