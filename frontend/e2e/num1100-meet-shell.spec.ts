/**
 * NUM-1100 — screenshot proof for the dedicated meeting-assistant shell.
 *
 * Backend fully mocked via page.route(): a meeting-mode account (productMode
 * "meeting") boots via silent-refresh, then we capture the (meet) shell
 * surfaces — Meetings list, EU Compliancy, Settings — proving there is NO
 * sales chrome (dashboard/calls/triage/team/…) and NO paywall.
 *
 * Run against a prod server (next start) on a non-reserved port:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3277 \
 *     npx playwright test e2e/num1100-meet-shell.spec.ts
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const OUT = process.env.SHOT_DIR ?? "/tmp/num1100-shots";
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
  // Seed the refresh token so AuthContext's silent-refresh runs on mount.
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
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, MEETING_USER));
  // The meeting API is same-origin ("" NEXT_PUBLIC_API_URL), so GET /meetings
  // collides with the page navigation to /meetings. Only fulfill the XHR/fetch
  // API call; let the document navigation through to Next.
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, MEETINGS);
  });
}

test("meeting-assistant shell — Meetings / EU Compliancy / Settings", async ({
  page,
}) => {
  await bootMeetingSession(page);

  // 1. Meetings list inside the (meet) shell
  await page.goto("/meetings");
  await expect(page).toHaveURL(/\/meetings/);
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  // Meeting-assistant wordmark present; sales chrome absent.
  await expect(page.getByText("Meeting Assistant")).toBeVisible();
  await expect(page.getByRole("link", { name: /dashboard/i })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /triage/i })).toHaveCount(0);
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/01-meetings.png`, fullPage: true });

  // 2. EU Compliancy
  await page.getByRole("link", { name: /EU Compliancy/i }).click();
  await expect(page).toHaveURL(/\/meet\/compliance/);
  await expect(
    page.getByRole("heading", { name: "EU Compliancy" }),
  ).toBeVisible();
  // NUM-1107: the CTO-approved data-flow animation + explainer are embedded.
  const flowVideo = page.locator("video[src*='EuDataFlow-16x9-EN.mp4']");
  await expect(flowVideo).toHaveCount(1);
  await expect(flowVideo).toHaveAttribute("poster", /EuDataFlow-16x9-EN-poster/);
  await expect(
    page.getByText("Your meeting data path is EU-only after upload."),
  ).toBeVisible();
  await expect(page.getByText("Honest note:")).toBeVisible();
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${OUT}/02-compliance.png`, fullPage: true });

  // 3. Settings (reused SettingsView) inside the (meet) shell
  await page.getByRole("link", { name: /^Settings$/i }).click();
  await expect(page).toHaveURL(/\/meet\/settings/);
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/03-settings.png`, fullPage: true });
});
