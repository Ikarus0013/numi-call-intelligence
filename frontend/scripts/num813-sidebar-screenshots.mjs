/**
 * NUM-813 — capture live sidebar screenshots against the prod build.
 * Backend fully mocked via page.route() (same pattern as e2e specs).
 * Usage: node scripts/num813-sidebar-screenshots.mjs  (server on :3000)
 */
import { chromium } from "@playwright/test";

const BASE = "http://localhost:3100";
const OUT = "/tmp/num813-shots";

const MANAGER = {
  user_id: "u-1",
  name: "Ron Junior van Cann",
  email: "ron@numi-e2e.test",
  workspace_id: "ws-1",
  role: "manager",
  session_id: "s-1",
  workspaces: [{ id: "ws-1", name: "Olympus", role: "manager" }],
};

// API base is same-origin (NEXT_PUBLIC_API_URL=""), so /dashboard and /calls
// are both a page document and an API path — only fulfill fetch/XHR requests.
async function json(route, body, status = 200) {
  const type = route.request().resourceType();
  if (type !== "fetch" && type !== "xhr") return route.fallback();
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function seedSession(page, me, quota) {
  await page.route("**/auth/v2/refresh", (r) =>
    json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
  );
  await page.route("**/auth/v2/me", (r) => json(r, me));
  await page.route("**/quota", (r) => json(r, quota));
  await page.route("**/dashboard", (r) =>
    json(r, { total_calls_this_week: 14, avg_score: 71, top_issue_tag: "Discovery", active_rep_count: 2 }),
  );
  await page.route("**/reps", (r) =>
    json(r, [
      { rep_id: "r-1", name: "Anna Müller", calls_this_week: 9, avg_score: 74, top_weakness: "Next steps" },
      { rep_id: "r-2", name: "Ben Kraft", calls_this_week: 5, avg_score: 67, top_weakness: "Talk ratio" },
    ]),
  );
  await page.route(/\/calls(\?.*)?$/, (r) => json(r, []));
  await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
  await page.goto(BASE + "/");
  await page.evaluate(() => localStorage.setItem("cc_refresh_token", "refresh.stub"));
}

const inDays = (n) => new Date(Date.now() + n * 86_400_000).toISOString();

const browser = await chromium.launch();

async function shot(name, me, quota, path, opts = {}) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await seedSession(page, me, quota);
  await page.goto(BASE + path);
  await page.waitForSelector("aside");
  // Let the quota card + page data settle
  await page.waitForTimeout(1200);
  if (opts.fullPage) {
    await page.screenshot({ path: `${OUT}/${name}-full.png` });
  }
  await page.locator("aside").screenshot({ path: `${OUT}/${name}-sidebar.png` });
  await page.close();
  console.log("captured", name);
}

// 1. Manager on /dashboard — normal state (1/3 calls, bronze bar) + full page
await shot(
  "manager-normal",
  MANAGER,
  { calls_processed: 1, calls_limit: 3, first_call_at: inDays(-1), trial_ends_at: inDays(6) },
  "/dashboard",
  { fullPage: true },
);

// 2. Manager — amber warning state (2/3 calls), matches Ron's current live state
await shot(
  "manager-warning",
  MANAGER,
  { calls_processed: 2, calls_limit: 3, first_call_at: inDays(-1), trial_ends_at: inDays(6) },
  "/dashboard",
);

// 3. Rep on /calls — no usage card, Settings still pinned bottom
await shot(
  "rep",
  { ...MANAGER, name: "Anna Müller", role: "rep" },
  { calls_processed: 1, calls_limit: 3, first_call_at: inDays(-1), trial_ends_at: inDays(6) },
  "/calls",
);

await browser.close();
