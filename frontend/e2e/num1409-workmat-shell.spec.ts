/**
 * NUM-1409 — screenshot proof for the app-shell "workmat".
 *
 * Captures the (meet) product shell after the rounded inset content surface +
 * collapsible sidebar refactor: the outer shell carries the darker "desk"
 * (bg-surface) and <main> floats as a rounded white card. Also exercises the
 * reversible, persisted sidebar collapse.
 *
 * Run against a prod server (next start) on a non-reserved port:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3409 \
 *     npx playwright test e2e/num1409-workmat-shell.spec.ts
 */

import { test, type Page, type Route } from "@playwright/test";

const OUT = process.env.SHOT_DIR ?? "/tmp/num1409-shots";
const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const MEETING_USER = {
  user_id: "u-meet-1",
  name: "Ruben Morayta",
  email: "ruben@zaandata.test",
  locale: "en",
  workspace_id: "ws-meet-1",
  role: "owner",
  session_id: "sess-1",
  workspaces: [{ id: "ws-meet-1", name: "Zaandata", role: "owner" }],
  consentAttested: true,
  consentRequiredCopyVersion: "v1",
  productMode: "meeting",
};

const MEETINGS = [
  {
    meeting_id: "m-1",
    title: "Zaandata x ACME — discovery",
    status: "done",
    language: "nl",
    created_at: "2026-07-08T10:00:00Z",
    has_summary: true,
  },
  {
    meeting_id: "m-2",
    title: "Board sync (sovereignty)",
    status: "transcribing",
    language: "en",
    created_at: "2026-07-09T09:00:00Z",
    has_summary: false,
  },
];

async function bootMeetingSession(page: Page) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  await page.addInitScript((rt) => {
    localStorage.setItem("cc_refresh_token", rt as string);
    // Suppress the first-run welcome modal (useMeetOnboarding) so it doesn't
    // overlay the shell chrome we're capturing.
    localStorage.setItem(
      "numi_meet_onboarding_v1:u-meet-1",
      JSON.stringify({ welcomeSeen: true, checklistDismissed: true }),
    );
  }, REFRESH_TOKEN);

  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, {
      access_token: ACCESS_TOKEN,
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
    }),
  );
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, MEETING_USER));
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, MEETINGS);
  });
}

test("workmat shell — expanded + collapsed sidebar", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await bootMeetingSession(page);

  // 1. Expanded: rounded white workmat floating on the darker desk.
  await page.goto("/meetings");
  await page.getByRole("heading", { name: "Meetings" }).waitFor();
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/01-workmat-expanded.png` });

  // 2. Collapse the sidebar to the icon rail (persisted to localStorage).
  await page.getByRole("button", { name: /collapse sidebar/i }).click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/02-workmat-collapsed.png` });

  // 3. Reload — collapse survives (localStorage persistence).
  await page.reload();
  await page.getByRole("heading", { name: "Meetings" }).waitFor();
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/03-workmat-collapsed-persisted.png` });

  // 4. Expand again to prove reversibility.
  await page.getByRole("button", { name: /expand sidebar/i }).click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/04-workmat-expanded-again.png` });
});
