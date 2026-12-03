// NUM-1544: capture login + signup auth screens (reskin) across locales.
// Usage: PORT=3210 node scripts/num1544-auth-shots.mjs <outDir>
import { chromium } from "@playwright/test";

const BASE = process.env.SHOT_BASE_URL || "http://localhost:3210";
const OUT = process.argv[2] || ".";
const LOCALES = ["en", "de", "nl"];
const PAGES = [
  { name: "login", path: "/login" },
  { name: "signup", path: "/signup" },
];

const browser = await chromium.launch();
const ctx = await browser.newContext({
  viewport: { width: 1440, height: 960 },
  deviceScaleFactor: 2,
});

// Force logged-out: fail the silent-refresh so the form renders (no backend here).
await ctx.route("**/auth/v2/**", (route) =>
  route.fulfill({ status: 401, contentType: "application/json", body: "{}" }),
);
// Signup polls this; answer fast so the form settles.
await ctx.route("**/auth/signup/status", (route) =>
  route.fulfill({ status: 200, contentType: "application/json", body: '{"mode":"open"}' }),
);
// PostHog beacons keep the network live forever — drop them.
await ctx.route(/posthog|i\.posthog|eu\.posthog/, (route) => route.abort());

for (const locale of LOCALES) {
  await ctx.addCookies([
    { name: "NEXT_LOCALE", value: locale, url: BASE },
  ]);
  for (const p of PAGES) {
    const page = await ctx.newPage();
    await page.goto(`${BASE}${p.path}`, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(1200);
    const file = `${OUT}/num1544-${p.name}-${locale}.png`;
    await page.screenshot({ path: file, fullPage: false });
    console.log("shot:", file);
    await page.close();
  }
}

await browser.close();
console.log("done");
