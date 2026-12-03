/**
 * NUM-1252 — capture the /meet/integrations "Calendar auto-join" tab against the
 * prod build. Backend mocked via page.route() (same pattern as num1156). Build
 * with NEXT_PUBLIC_API_URL="" so API paths resolve same-origin.
 * Usage: next start -p 4152, then node scripts/num1252-calendar-integrations-screenshots.mjs
 */
import { chromium } from "@playwright/test";

const BASE = "http://localhost:4152";
const OUT = "/tmp/num1252-shots";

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

// Three plausible upcoming events across the scope dimensions the rule exposes.
const EVENTS = {
  events: [
    { id: "e-1", title: "Zaandata <> Numi — pilot kickoff", start: "2026-07-29T09:00:00Z", end: "2026-07-29T09:30:00Z", is_external: true, is_owned: true, has_meet_link: true, join: true },
    { id: "e-2", title: "Weekly sales sync", start: "2026-07-29T13:00:00Z", end: "2026-07-29T13:45:00Z", is_external: false, is_owned: false, has_meet_link: true, join: false },
    { id: "e-3", title: "Discovery — Ruben (acme)", start: "2026-07-30T10:00:00Z", end: "2026-07-30T10:30:00Z", is_external: true, is_owned: false, has_meet_link: true, join: true },
  ],
};

async function seedSession(page) {
  await page.route("**/auth/v2/refresh", (r) =>
    json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
  );
  await page.route("**/auth/v2/me", (r) => json(r, MEET_USER));
  await page.route("**/meetings-config", (r) => json(r, { mcp_base_url: "https://api.numigtm.com" }));
  await page.route(/\/meeting-api-tokens$/, (r) => json(r, []));
  await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
  await page.goto(BASE + "/");
  await page.evaluate(() => localStorage.setItem("cc_refresh_token", "refresh.stub"));
}

const browser = await chromium.launch();

// --- State A: disconnected (the connect surface + sovereignty + interstitial) ---
{
  const page = await browser.newPage({ viewport: { width: 1440, height: 1400 } });
  await seedSession(page);
  await page.route("**/calendar/status", (r) =>
    json(r, { connected: false, provider: null, email: null, connected_at: null }),
  );
  await page.goto(BASE + "/meet/integrations");
  await page.waitForSelector("aside");
  await page.waitForSelector("text=Connect Google Calendar");
  await page.waitForSelector("text=never leaves the EU");
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${OUT}/calendar-disconnected.png`, fullPage: true });
  console.log("captured disconnected");
  await page.close();
}

// --- State B: connected + live rules + upcoming events with per-event toggles ---
{
  const page = await browser.newPage({ viewport: { width: 1440, height: 1600 } });
  await seedSession(page);
  await page.route("**/calendar/status", (r) =>
    json(r, { connected: true, provider: "google", email: "ron@numi-e2e.test", connected_at: "2026-07-28T12:00:00Z" }),
  );
  await page.route("**/calendar/rules", (r) => {
    if (r.request().method() === "PUT") return json(r, { enabled: true, scope: "only_external" });
    return json(r, { enabled: true, scope: "only_external" });
  });
  await page.route("**/calendar/events", (r) => json(r, EVENTS));
  await page.goto(BASE + "/meet/integrations");
  await page.waitForSelector("text=Google Calendar connected");
  await page.waitForSelector("text=Zaandata <> Numi — pilot kickoff");
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${OUT}/calendar-connected.png`, fullPage: true });
  console.log("captured connected");

  // Prove the tab switch keeps the NUM-1156 API/MCP surface intact.
  await page.getByRole("button", { name: /API & MCP/ }).click();
  await page.waitForSelector("text=Connect to Claude Desktop");
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${OUT}/api-mcp-tab.png`, fullPage: true });
  console.log("captured api-mcp tab");
  await page.close();
}

await browser.close();
