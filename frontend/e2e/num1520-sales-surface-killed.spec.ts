/**
 * NUM-1520 — SALES_SURFACE_ENABLED kill switch, frontend redirect contract.
 *
 * Backend fully mocked via page.route(). /auth/v2/me now carries
 * salesSurfaceEnabled (mirror of the backend flag). Asserts:
 *
 *  1. A backfilled (meeting-mode) user logging in via silent refresh lands
 *     on /meetings, and direct navs to /dashboard and /calls redirect there.
 *  2. A sales-mode workspace with the kill switch OFF is also forced to
 *     /meetings — the sales routes have no backing API.
 *  3. Reversibility: a sales-mode workspace with the kill switch ON still
 *     gets the sales shell (no redirect away from /dashboard).
 *
 * Run against a prod server (next start) on a non-reserved port:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3277 \
 *     npx playwright test e2e/num1520-sales-surface-killed.spec.ts
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

function userFixture(opts: {
  productMode: "sales" | "meeting";
  salesSurfaceEnabled: boolean;
}) {
  return {
    user_id: "u-1",
    name: "Backfilled Owner",
    email: "owner@numi-e2e.test",
    locale: "en",
    workspace_id: "ws-1",
    role: "owner",
    session_id: "sess-1",
    workspaces: [{ id: "ws-1", name: "Acme", role: "owner" }],
    consentAttested: true,
    consentRequiredCopyVersion: "v1",
    productMode: opts.productMode,
    salesSurfaceEnabled: opts.salesSurfaceEnabled,
  };
}

async function bootSession(
  page: Page,
  opts: { productMode: "sales" | "meeting"; salesSurfaceEnabled: boolean },
) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  await page.addInitScript((rt) => {
    localStorage.setItem("cc_refresh_token", rt as string);
  }, REFRESH_TOKEN);

  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, {
      access_token: ACCESS_TOKEN,
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
    }),
  );
  await page.route("**/auth/v2/me", (r) =>
    fulfillJson(r, 200, userFixture(opts)),
  );
  // Same-origin API: only fulfill the XHR GET /meetings, let the document
  // navigation through to Next.
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, []);
  });
  // Sales-shell data endpoints (used by the reversibility test only).
  // NOTE: patterns like "**/dashboard**" also match the page's own static
  // chunk (/_next/static/chunks/app/(app)/dashboard/page-*.js) — fulfilling
  // that with JSON corrupts hydration and the layout redirect never runs, so
  // every mock must let /_next/ assets and document navs fall through.
  const mockApi = async (pattern: string, body: unknown) =>
    page.route(pattern, (r) => {
      const req = r.request();
      if (req.url().includes("/_next/")) return r.fallback();
      if (req.resourceType() === "document") return r.fallback();
      return fulfillJson(r, 200, body);
    });
  await mockApi("**/dashboard**", {});
  await mockApi("**/quota**", { gated: false });
  await mockApi("**/reps**", []);
}

test("backfilled meeting user: login lands on /meetings", async ({ page }) => {
  await bootSession(page, { productMode: "meeting", salesSurfaceEnabled: false });
  await page.goto("/login");
  await page.waitForURL(/\/meetings(\?|$|\/)/);
});

test("backfilled meeting user: direct /dashboard nav redirects to /meetings", async ({
  page,
}) => {
  await bootSession(page, { productMode: "meeting", salesSurfaceEnabled: false });
  await page.goto("/dashboard");
  await page.waitForURL(/\/meetings(\?|$|\/)/);
});

test("backfilled meeting user: direct /calls nav redirects to /meetings", async ({
  page,
}) => {
  await bootSession(page, { productMode: "meeting", salesSurfaceEnabled: false });
  await page.goto("/calls");
  await page.waitForURL(/\/meetings(\?|$|\/)/);
});

test("sales workspace with kill switch OFF is forced to /meetings", async ({
  page,
}) => {
  await bootSession(page, { productMode: "sales", salesSurfaceEnabled: false });
  await page.goto("/dashboard");
  await page.waitForURL(/\/meetings(\?|$|\/)/);
});

test("reversibility: sales workspace with kill switch ON keeps the sales shell", async ({
  page,
}) => {
  await bootSession(page, { productMode: "sales", salesSurfaceEnabled: true });
  await page.goto("/dashboard");
  // Stays on /dashboard — no redirect to /meetings.
  await expect(page).toHaveURL(/\/dashboard(\?|$|\/)/);
  await page.waitForTimeout(800);
  await expect(page).toHaveURL(/\/dashboard(\?|$|\/)/);
});
