/**
 * NUM-1414 — screenshot proof for the Whispr-style meet sidebar reorg.
 * Boots a mocked meeting-mode (owner) session and captures the reorganized
 * sidebar expanded + collapsed, plus the new "Get a month free" stub page.
 *
 *   PLAYWRIGHT_BASE_URL=http://localhost:3277 SHOT_DIR=/tmp/num1414-shots \
 *     npx playwright test e2e/num1414-sidebar-reorg.shots.ts
 */
import { test, expect, type Page, type Route } from "@playwright/test";

const OUT = process.env.SHOT_DIR ?? "/tmp/num1414-shots";
const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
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
  { meeting_id: "m-1", title: "Zaandata x ACME - discovery", status: "done", language: "nl", created_at: "2026-07-08T10:00:00Z", has_summary: true },
  { meeting_id: "m-2", title: "Board sync (sovereignty)", status: "transcribing", language: "en", created_at: "2026-07-09T09:00:00Z", has_summary: false },
];

async function boot(page: Page) {
  await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: "http://localhost:3277" }]);
  await page.addInitScript((rt) => localStorage.setItem("cc_refresh_token", rt as string), REFRESH_TOKEN);
  // Suppress the first-run welcome modal + getting-started checklist so the
  // sidebar reorg is the focus of the shots.
  await page.addInitScript(() => {
    localStorage.setItem(
      "numi_meet_onboarding_v1:u-meet-1",
      JSON.stringify({ welcomeSeen: true, checklistDismissed: true }),
    );
  });
  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, { access_token: ACCESS_TOKEN, refresh_token: REFRESH_TOKEN, token_type: "bearer" }),
  );
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, MEETING_USER));
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, MEETINGS);
  });
}

test("meet sidebar reorg — expanded, collapsed, perks", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await boot(page);

  await page.goto("/meetings");
  await page.getByRole("heading", { name: "Meetings" }).first().waitFor();
  // Dismiss the first-run "Welcome" onboarding modal if present.
  const overlay = page.locator("div.fixed.inset-0.z-50");
  await page.waitForTimeout(500);
  if (await overlay.count()) {
    await page.keyboard.press("Escape");
    await overlay.first().waitFor({ state: "hidden" }).catch(() => {});
  }
  // Proof of the reorg: no EU Compliancy nav link; Settings + Get a month free
  // live in the bottom cluster.
  await expect(page.getByRole("link", { name: /EU Compliancy/i })).toHaveCount(0);
  await expect(page.getByRole("link", { name: /Get a month free/i })).toBeVisible();
  await expect(page.getByRole("link", { name: /^Settings$/i })).toBeVisible();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/01-expanded.png`, fullPage: true });

  // Collapse to the icon rail.
  await page.getByRole("button", { name: /Collapse sidebar/i }).click({ force: true });
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/02-collapsed.png`, fullPage: true });

  // Re-expand, then open the perks stub.
  await page.getByRole("button", { name: /Expand sidebar/i }).click({ force: true });
  await page.waitForTimeout(300);
  await page.goto("/meet/perks");
  await expect(page.getByRole("heading", { name: "Get a month free" })).toBeVisible();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/03-perks.png`, fullPage: true });
});
