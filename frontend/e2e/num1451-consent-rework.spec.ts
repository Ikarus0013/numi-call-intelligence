/**
 * NUM-1451 — screenshot proof for the REVISED silent-capture consent ruling.
 *
 * Two claims, verified against a prod server (next start) via page.route mocks:
 *
 *  (a) Starting a recording shows NO per-meeting consent popup. The old
 *      blocking CaptureConsentGate ("Before you record" + the mandated
 *      attestation copy) is gone; clicking Start goes straight to capture, and
 *      the disclosure aid is optional + collapsed (off by default).
 *
 *  (b) The one-time recorder-responsibility acceptance now lives in the
 *      onboarding consent step (Step 2), never re-shown per meeting.
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3311 \
 *     npx playwright test e2e/num1451-consent-rework.spec.ts
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const OUT = process.env.SHOT_DIR ?? "/tmp/num1451-shots";
const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";

// Copy the withdrawn gate surfaced verbatim — its absence is the proof.
const OLD_GATE_HEADING = "Before you record";
const OLD_ATTESTATION_COPY =
  "I confirm every participant has been informed that this meeting is being recorded and has agreed.";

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
];

async function bootMeetingSession(page: Page) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  await page.addInitScript((rt) => {
    localStorage.setItem("cc_refresh_token", rt as string);
    // Suppress the meet-onboarding welcome modal + checklist overlay so they
    // don't intercept the record button (keyed by user id, see useMeetOnboarding).
    localStorage.setItem(
      "numi_meet_onboarding_v1:u-meet-1",
      JSON.stringify({ welcomeSeen: true, checklistDismissed: true }),
    );
  }, REFRESH_TOKEN);

  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, {
      access_token: ACCESS_TOKEN,
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
    }),
  );
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, MEETING_USER));
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, MEETINGS);
  });
}

test("(a) recording start shows no consent popup; disclosure aid is optional", async ({
  page,
}) => {
  await bootMeetingSession(page);
  await page.goto("/meetings");
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();

  // Open the record modal.
  await page.getByRole("button", { name: "Record meeting" }).first().click();
  await expect(
    page.getByText(/Records the meeting tab's audio plus your microphone/i),
  ).toBeVisible();

  // The withdrawn blocking gate must be absent.
  await expect(page.getByText(OLD_GATE_HEADING)).toHaveCount(0);
  await expect(page.getByText(OLD_ATTESTATION_COPY)).toHaveCount(0);

  // Start is reachable directly; disclosure aid is present but collapsed (off).
  await expect(
    page.getByRole("button", { name: "Start recording" }),
  ).toBeVisible();
  const discloseToggle = page.getByRole("button", {
    name: /Announce the recording first/i,
  });
  await expect(discloseToggle).toBeVisible();
  await expect(
    page.getByText(/Heads up: I'll be recording this meeting with Numi/i),
  ).toHaveCount(0);

  await page.screenshot({
    path: `${OUT}/01-record-idle-no-gate.png`,
    fullPage: true,
  });

  // Opening the optional aid reveals the snippet — never forced.
  await discloseToggle.click();
  await expect(
    page.getByText(/Heads up: I'll be recording this meeting with Numi/i),
  ).toBeVisible();
  await page.screenshot({
    path: `${OUT}/02-disclosure-optional-open.png`,
    fullPage: true,
  });

  // Clicking Start must not summon any gate (capture begins; getDisplayMedia
  // simply rejects in headless, which is fine — the point is nothing blocks it).
  await page.getByRole("button", { name: "Start recording" }).click();
  await page.waitForTimeout(500);
  await expect(page.getByText(OLD_GATE_HEADING)).toHaveCount(0);
  await expect(page.getByText(OLD_ATTESTATION_COPY)).toHaveCount(0);
});

test("(b) onboarding consent step carries the one-time recorder clause", async ({
  page,
}) => {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
  // Seed an onboarding token so the wizard renders instead of redirecting.
  await page.addInitScript(() => {
    sessionStorage.setItem("onboarding_token", "stub-onboarding-token");
  });

  await page.goto("/onboarding");

  // Step 1 — workspace name → continue (advances to consent; no API call).
  await page.getByLabel(/workspace name/i).fill("Acme");
  await page.getByRole("button", { name: /continue/i }).click();

  // Step 2 — consent. The recorder-responsibility clause must be present.
  await expect(page.getByText(/Recording responsibility:/i)).toBeVisible();
  await expect(
    page.getByText(/I am the recorder, that I am responsible for informing/i),
  ).toBeVisible();

  // Scroll the consent box to the bottom so the recorder clause is in-frame.
  await page
    .locator("div.overflow-y-auto")
    .filter({ hasText: "I confirm that I have read" })
    .evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
  await page.screenshot({
    path: `${OUT}/03-onboarding-recorder-clause.png`,
    fullPage: true,
  });
});
