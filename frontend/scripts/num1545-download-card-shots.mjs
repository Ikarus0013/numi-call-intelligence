/**
 * NUM-1545 — capture the meet-sidebar "Download the Mac app" card against the
 * prod build (expanded + collapsed, EN/DE/NL) and assert the UA gates:
 * visible on macOS browsers, hidden on non-mac UAs and inside the desktop app
 * (UA tagged NumiDesktop/<version>).
 *
 * Usage:
 *   NEXT_PUBLIC_API_URL="" NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED=true npm run build
 *   PORT=3200 npm start &
 *   node scripts/num1545-download-card-shots.mjs
 */
import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";

const BASE = "http://localhost:3200";
const OUT = "/tmp/num1545-shots";
mkdirSync(OUT, { recursive: true });

const MAC_UA =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";
const WIN_UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";
const DESKTOP_UA = `${MAC_UA} NumiDesktop/0.2.3`;

const ME = {
  user_id: "u-1",
  name: "Ron Junior van Cann",
  email: "ron@numi-e2e.test",
  workspace_id: "ws-1",
  role: "manager",
  session_id: "s-1",
  workspaces: [{ id: "ws-1", name: "TESTING", role: "manager" }],
  consentAttested: true,
  productMode: "meeting",
};

async function json(route, body, status = 200) {
  const type = route.request().resourceType();
  if (type !== "fetch" && type !== "xhr") return route.fallback();
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const CARD = 'a[href*="Numi-latest.dmg"]';

async function openMeetings(browser, { ua, locale }) {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 900 },
    userAgent: ua,
  });
  await page.route("**/auth/v2/refresh", (r) =>
    json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
  );
  await page.route("**/auth/v2/me", (r) => json(r, ME));
  await page.route(/\/meetings(\?.*)?$/, (r) => json(r, []));
  await page.route("**/meetings/invite", (r) => json(r, []));

  await page.context().addCookies([{ name: "NEXT_LOCALE", value: locale, url: BASE }]);
  await page.goto(BASE + "/");
  await page.evaluate(() => {
    localStorage.setItem("cc_refresh_token", "refresh.stub");
    localStorage.setItem(
      "numi_meet_onboarding_v1:u-1",
      JSON.stringify({
        welcomeSeen: true,
        viewedSummary: true,
        triedAction: true,
        checklistDismissed: true,
      }),
    );
  });
  await page.goto(BASE + "/meetings");
  await page.waitForSelector("aside");
  await page.waitForTimeout(1200);
  return page;
}

const browser = await chromium.launch();
let failures = 0;

// --- macOS browser: card visible; shoot expanded + collapsed in each locale.
for (const locale of ["en", "de", "nl"]) {
  const page = await openMeetings(browser, { ua: MAC_UA, locale });
  const cards = await page.locator(CARD).count();
  if (cards !== 1) {
    failures++;
    console.error(`FAIL mac/${locale} expanded: expected 1 card, got ${cards}`);
  }
  await page.locator("aside").screenshot({ path: `${OUT}/${locale}-expanded-sidebar.png` });
  if (locale === "en") {
    await page.screenshot({ path: `${OUT}/${locale}-expanded-full.png` });
  }

  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await page.waitForTimeout(400);
  const railCards = await page.locator(CARD).count();
  if (railCards !== 1) {
    failures++;
    console.error(`FAIL mac/${locale} collapsed: expected 1 rail icon, got ${railCards}`);
  }
  await page.locator("aside").screenshot({ path: `${OUT}/${locale}-collapsed-sidebar.png` });
  await page.close();
}

// --- Gates: non-mac UA and in-desktop UA must both hide the card.
for (const [label, ua] of [
  ["windows", WIN_UA],
  ["numidesktop", DESKTOP_UA],
]) {
  const page = await openMeetings(browser, { ua, locale: "en" });
  const cards = await page.locator(CARD).count();
  if (cards !== 0) {
    failures++;
    console.error(`FAIL ${label}: expected 0 cards, got ${cards}`);
  }
  await page.locator("aside").screenshot({ path: `${OUT}/gate-${label}-sidebar.png` });
  await page.close();
}

await browser.close();
if (failures > 0) {
  console.error(`${failures} assertion(s) failed`);
  process.exit(1);
}
console.log("all UA-gate assertions passed; shots in", OUT);
