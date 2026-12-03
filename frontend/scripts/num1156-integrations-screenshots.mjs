/**
 * NUM-1156 — capture the workspace Integrations tab against the prod build.
 * Backend fully mocked via page.route() (same pattern as num813). The build
 * must be produced with NEXT_PUBLIC_API_URL="" so API paths are same-origin.
 * Usage: next start -p 4137, then node scripts/num1156-integrations-screenshots.mjs
 */
import { chromium } from "@playwright/test";

const BASE = "http://localhost:4137";
const OUT = "/tmp/num1156-shots";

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

const TOKEN_LIST = [
  { id: "t-1", name: "Claude / QA", token_prefix: "numi_ro_1111", created_at: null, last_used_at: null },
];
const MINTED = {
  token: "numi_ro_00000000000000000000000000000000",
  mcp_base_url: "https://api.numigtm.com",
  info: { id: "t-2", name: "Integrations tab", token_prefix: "numi_ro_0000", created_at: null, last_used_at: null },
};

async function seedSession(page) {
  await page.route("**/auth/v2/refresh", (r) =>
    json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
  );
  await page.route("**/auth/v2/me", (r) => json(r, MEET_USER));
  await page.route("**/meetings-config", (r) => json(r, { mcp_base_url: "https://api.numigtm.com" }));
  // GET list; POST mint. Route matcher covers both; branch on method.
  await page.route(/\/meeting-api-tokens$/, (r) => {
    if (r.request().method() === "POST") return json(r, MINTED, 201);
    return json(r, TOKEN_LIST);
  });
  await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
  await page.goto(BASE + "/");
  await page.evaluate(() => localStorage.setItem("cc_refresh_token", "refresh.stub"));
}

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 1600 } });
await seedSession(page);

await page.goto(BASE + "/meet/integrations");
await page.waitForSelector("aside");
await page.waitForSelector("text=Connect to Claude Desktop");
await page.waitForTimeout(600);
await page.screenshot({ path: `${OUT}/integrations-before-mint.png`, fullPage: true });
console.log("captured before-mint");

// Mint a token → minted row appears + Claude config pre-fills.
await page.getByRole("button", { name: /Generate read-only token/ }).click();
await page.waitForSelector("text=shown once");
await page.waitForTimeout(400);
await page.screenshot({ path: `${OUT}/integrations-after-mint.png`, fullPage: true });
console.log("captured after-mint");

// Sidebar close-up proving the new nav item.
await page.locator("aside").screenshot({ path: `${OUT}/sidebar.png` });
console.log("captured sidebar");

await browser.close();
