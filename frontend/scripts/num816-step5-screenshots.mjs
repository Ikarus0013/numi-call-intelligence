/**
 * NUM-816 — capture onboarding step-5 screenshots for design review.
 *
 * Prereqs: prod build with NEXT_PUBLIC_API_URL="" running, e.g.
 *   NEXT_PUBLIC_API_URL="" npm run build && npx next start -p 3050
 * Run:
 *   node scripts/num816-step5-screenshots.mjs http://localhost:3050 /path/to/outdir
 */

import { chromium } from "@playwright/test";
import { mkdirSync } from "node:fs";

const BASE = process.argv[2] ?? "http://localhost:3050";
const OUT = process.argv[3] ?? "/tmp/num816-shots";
mkdirSync(OUT, { recursive: true });

const fulfillJson = (route, status, body) =>
  route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });

async function mockWizard(page) {
  await page.route("**/onboarding/workspace", (r) =>
    fulfillJson(r, 201, {
      access_token: "access.stub",
      refresh_token: "refresh.stub",
      token_type: "bearer",
      workspace: { id: "ws-1", name: "Acme Sales", slug: "acme-sales" },
    }),
  );
  await page.route("**/onboarding/avv", (r) =>
    r.request().method() === "GET"
      ? fulfillJson(r, 200, {
          version: "avv.v1.test",
          body_de: "AVV Testtext.\n".repeat(40),
          body_en: "DPA test text.\n".repeat(40),
        })
      : r.fallback(),
  );
  await page.route("**/onboarding/avv/sign", (r) =>
    fulfillJson(r, 200, { signed_at: new Date().toISOString() }),
  );
  await page.route("**/onboarding/invites", (r) =>
    fulfillJson(r, 201, { invites: [] }),
  );
  await page.route("**/onboarding/call-source", (r) => fulfillJson(r, 200, {}));
  await page.route("**/onboarding/integration-interest", (r) =>
    fulfillJson(r, 200, { recorded: [] }),
  );
}

async function walkToStep5(page, labels) {
  await page.goto(`${BASE}/`);
  await page.evaluate(() =>
    sessionStorage.setItem("onboarding_token", "stub.token"),
  );
  await page.goto(`${BASE}/onboarding`);
  await page.locator("input#ws-name").fill("Acme Sales");
  await page.getByRole("button", { name: labels.continueExact, exact: true }).click();
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: labels.continueExact, exact: true }).click();
  const scroller = page.locator("div.overflow-y-auto").first();
  await scroller.evaluate((el) => (el.scrollTop = el.scrollHeight));
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: labels.avv }).click();
  await page.getByRole("button", { name: labels.skipButton }).click();
}

async function shoot(locale, labels) {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({
    viewport: { width: 720, height: 1100 },
    deviceScaleFactor: 2,
  });
  await ctx.addCookies([
    { name: "NEXT_LOCALE", value: locale, url: "http://localhost:3000" },
  ]);
  const page = await ctx.newPage();
  await mockWizard(page);
  await walkToStep5(page, labels);

  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/step5-${locale}-empty.png`, fullPage: true });

  for (const chip of ["Zoom", "Aircall", "HubSpot", labels.other]) {
    await page.getByRole("button", { name: chip, exact: true }).click();
  }
  await page.getByPlaceholder(labels.otherPlaceholder).fill("Talkdesk");
  await page.waitForTimeout(200);
  await page.screenshot({ path: `${OUT}/step5-${locale}-selected.png`, fullPage: true });

  await page.getByRole("button", { name: labels.continueExact, exact: true }).click();
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${OUT}/step5-${locale}-thanks.png`, fullPage: true });

  await browser.close();
}

await shoot("en", {
  continue: "Continue",
  continueExact: "Continue",
  avv: /i agree on behalf of my organization/i,
  other: "Other",
  otherPlaceholder: /which tool do you use/i,
  skipButton: /skip for now/i,
});
await shoot("de", {
  continue: "Weiter",
  continueExact: "Weiter",
  avv: /im namen meiner organisation zustimmen/i,
  other: "Andere",
  otherPlaceholder: /welches tool nutzt du/i,
  skipButton: /jetzt überspringen/i,
});
console.log(`done → ${OUT}`);
