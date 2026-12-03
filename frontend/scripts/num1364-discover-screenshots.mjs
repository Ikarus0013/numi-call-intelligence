/**
 * NUM-1364 — capture the /meet/integrations "Discover" tab against the prod
 * build. Backend mocked via page.route() (same pattern as num1156/num1252).
 * Build with NEXT_PUBLIC_API_URL="" so API paths resolve same-origin.
 * Usage: next start -p 4164, then node scripts/num1364-discover-screenshots.mjs
 */
import { chromium } from "@playwright/test";

const BASE = "http://localhost:4164";
const OUT = "/tmp/num1364-shots";

const MEET_USER = {
  user_id: "u-1",
  name: "Ron Junior van Cann",
  email: "ron@numi-e2e.test",
  workspace_id: "ws-1",
  role: "manager",
  session_id: "s-1",
  workspaces: [{ id: "ws-1", name: "Zaandata", role: "manager" }],
};

async function json(route, body, status = 200) {
  const type = route.request().resourceType();
  if (type !== "fetch" && type !== "xhr") return route.fallback();
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

// Workspace demand snapshot: one tool requested by me, two by teammates only.
const REQUESTS = {
  requests: [
    { tool_key: "slack", count: 3, requested_by_me: true },
    { tool_key: "hubspot", count: 2, requested_by_me: false },
    { tool_key: "notion", count: 1, requested_by_me: false },
  ],
  other_count: 1,
};

async function seedSession(page) {
  await page.route("**/auth/v2/refresh", (r) =>
    json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
  );
  await page.route("**/auth/v2/me", (r) => json(r, MEET_USER));
  await page.route("**/calendar/status", (r) =>
    json(r, { connected: false, provider: null, email: null, connected_at: null }),
  );
  await page.route("**/integrations/requests", (r) => json(r, REQUESTS));
  await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
  await page.goto(BASE + "/");
  await page.evaluate(() => localStorage.setItem("cc_refresh_token", "refresh.stub"));
}

const browser = await chromium.launch();

{
  const page = await browser.newPage({ viewport: { width: 1440, height: 1500 } });
  await seedSession(page);
  await page.goto(BASE + "/meet/integrations");
  await page.waitForSelector("aside");
  await page.click('button:has-text("Discover")');
  await page.waitForSelector("text=Tool we missed?");
  await page.waitForSelector("text=Requested");
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${OUT}/discover-grid.png`, fullPage: true });
  console.log("captured discover-grid");
  await page.close();
}

await browser.close();
