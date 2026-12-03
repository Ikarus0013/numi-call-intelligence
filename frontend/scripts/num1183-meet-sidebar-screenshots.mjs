/**
 * NUM-1183 — capture the (meet) shell sidebar against the prod build.
 * Backend fully mocked via page.route() (same pattern as e2e specs).
 *
 * Usage:
 *   NEXT_PUBLIC_API_URL="" NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED=true npm run build
 *   PORT=3200 npm start &
 *   node scripts/num1183-meet-sidebar-screenshots.mjs [suffix]
 *
 * `suffix` lands in the output filenames (e.g. "before" / "after").
 */
import { chromium } from "@playwright/test";

const BASE = "http://localhost:3200";
const OUT = "/tmp/num1183-shots";
const SUFFIX = process.argv[2] ?? "shot";

// A meeting-mode user in a workspace literally named TESTING — the state in
// Ron's screenshot on NUM-1057.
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

const MEETINGS = [
  {
    meeting_id: "m-1",
    title: "Zaandata — sovereignty deep-dive",
    status: "done",
    language: "nl",
    created_at: new Date(Date.now() - 3_600_000).toISOString(),
    has_summary: true,
    is_sample: false,
  },
  {
    meeting_id: "m-2",
    title: "Weekly pipeline review",
    status: "done",
    language: "en",
    created_at: new Date(Date.now() - 86_400_000).toISOString(),
    has_summary: true,
    is_sample: false,
  },
];

// API base is same-origin (NEXT_PUBLIC_API_URL=""), so page paths double as
// API paths — only fulfill fetch/XHR requests.
async function json(route, body, status = 200) {
  const type = route.request().resourceType();
  if (type !== "fetch" && type !== "xhr") return route.fallback();
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });

await page.route("**/auth/v2/refresh", (r) =>
  json(r, { access_token: "access.stub", refresh_token: "refresh.stub" }),
);
await page.route("**/auth/v2/me", (r) => json(r, ME));
await page.route(/\/meetings(\?.*)?$/, (r) => json(r, MEETINGS));
await page.route("**/meetings/invite", (r) => json(r, []));

await page.context().addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
await page.goto(BASE + "/");
await page.evaluate(() => {
  localStorage.setItem("cc_refresh_token", "refresh.stub");
  // Suppress the meeting-onboarding welcome/checklist so the list view renders.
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

await page.screenshot({ path: `${OUT}/meet-${SUFFIX}-full.png` });
await page.locator("aside").screenshot({ path: `${OUT}/meet-${SUFFIX}-sidebar.png` });
console.log("captured", SUFFIX);

await browser.close();
