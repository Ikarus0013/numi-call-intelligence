/**
 * NUM-1166 — meeting-mode signups skip the sales-only onboarding steps and
 * land in /meetings, not the sales dashboard.
 *
 * Backend fully mocked via page.route() (same pattern as num399-flow): these
 * specs assert the FE branching wired on top of NUM-1164's product_mode.
 *
 * Meeting mode: /auth/v2/me reports productMode "meeting", so after the invite
 * step the wizard must NOT show the call-source (step 5) / rubric (step 6)
 * steps, and the done screen routes to /meetings.
 *
 * Sales mode: productMode "sales" preserves the existing 6-step flow — the
 * call-source step still appears (regression guard for the branch).
 *
 * Locale is forced to `en` to match the English message catalog.
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const REFRESH_TOKEN = "refresh-jwt.stub.value";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function seedLocaleCookie(page: Page) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: "http://localhost:3000" },
  ]);
}

async function seedOnboardingToken(page: Page) {
  await page.goto("/");
  await page.evaluate(
    (tok) => sessionStorage.setItem("onboarding_token", tok),
    "onboarding-jwt.stub.value",
  );
}

/** Mock every onboarding backend call happy-path, with /auth/v2/me carrying
 *  the requested productMode. */
async function mockOnboarding(page: Page, productMode: "sales" | "meeting") {
  await page.route("**/onboarding/workspace", (route) =>
    fulfillJson(route, 201, {
      access_token: "access.stub",
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
      workspace: { id: "ws-1", name: "Acme", slug: "acme" },
      // NUM-1166: the wizard reads product_mode from this response to branch.
      product_mode: productMode,
    }),
  );
  await page.route("**/onboarding/avv", (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return fulfillJson(route, 200, {
      version: "avv.v1.test",
      body_de: "Auftragsverarbeitungsvereinbarung (Mock-Text).\n".repeat(60),
      body_en: "Data Processing Agreement (mock text).\n".repeat(60),
    });
  });
  await page.route("**/onboarding/avv/sign", (route) =>
    fulfillJson(route, 200, { signed_at: "2026-07-21T00:00:00Z" }),
  );
  await page.route("**/onboarding/invites", (route) =>
    fulfillJson(route, 201, { invites: [] }),
  );
  await page.route("**/onboarding/call-source", (route) =>
    fulfillJson(route, 200, {}),
  );
  await page.route("**/onboarding/complete", (route) =>
    fulfillJson(route, 200, { onboarded_at: "2026-07-21T00:00:00Z" }),
  );
  await page.route("**/coaching/rubric-templates", (route) =>
    fulfillJson(route, 200, [
      { id: "generic_discovery", motion: "generic_discovery", name: "Generic", description: "x", item_count: 1, items: [] },
    ]),
  );
  await page.route("**/coaching/settings", (route) =>
    fulfillJson(route, 200, { default_rubric_template_id: "generic_discovery" }),
  );
  // Product-mode source of truth. Fetched by the wizard after workspace
  // creation and again by bootstrapSession on the done screen.
  await page.route("**/auth/v2/me", (route) =>
    fulfillJson(route, 200, {
      user_id: "u-1",
      name: "Founder",
      email: "founder@numi-e2e.test",
      locale: "en",
      workspace_id: "ws-1",
      role: "owner",
      session_id: "sess-1",
      workspaces: [{ id: "ws-1", name: "Acme", role: "owner" }],
      productMode,
    }),
  );
  // The (meet) landing fetches GET /meetings as an XHR; let the document
  // navigation through to Next.
  await page.route("**/meetings", (route) => {
    const req = route.request();
    if (req.resourceType() === "document") return route.fallback();
    if (req.method() !== "GET") return route.fallback();
    return fulfillJson(route, 200, []);
  });
}

/** Drive steps 1–3 (workspace name → consent → AVV), stopping at step 4. Step 4
 *  diverges by product mode (NUM-1167 meeting-ready vs sales invite-reps), so
 *  callers handle it. */
async function walkToStep4(page: Page) {
  await page.goto("/onboarding");

  // Step 1 — workspace name
  await page.getByLabel(/workspace name/i).fill("Acme");
  await page.getByRole("button", { name: /continue/i }).click();

  // Step 2 — consent → submits /onboarding/workspace
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: /continue/i }).click();

  // Step 3 — AVV: scroll to end, agree
  await expect(
    page.getByRole("heading", { name: /data processing agreement/i }),
  ).toBeVisible();
  const avvScroller = page.getByTestId("avv-scroller");
  await avvScroller.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await page.getByRole("checkbox").check();
  await page
    .getByRole("button", { name: /agree on behalf of my organization/i })
    .click();
}

/** Sales-mode step 4: invite reps + send (advances to call-source step 5). */
async function submitSalesInvites(page: Page) {
  await expect(
    page.getByRole("heading", { name: /invite your reps/i }),
  ).toBeVisible();
  await page
    .getByPlaceholder("rep@example.com")
    .first()
    .fill("rep@numi-e2e.test");
  await page.getByRole("button", { name: /send invites/i }).click();
}

test.describe("NUM-1166 — meeting-mode onboarding", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  test("meeting signup gets the meeting-ready step, skips call-source/rubric, lands in /meetings", async ({
    page,
  }) => {
    await mockOnboarding(page, "meeting");
    await seedOnboardingToken(page);
    await walkToStep4(page);

    // NUM-1167: step 4 is the meeting-native "ready to capture" screen, NOT the
    // sales invite-reps step.
    await expect(
      page.getByRole("heading", { name: /your meeting assistant is ready/i }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByRole("heading", { name: /invite your reps/i }),
    ).toHaveCount(0);
    await page.getByRole("button", { name: /^continue$/i }).click();

    // No call-source (step 5) or rubric (step 6) — straight to done.
    await expect(
      page.getByRole("heading", { name: /workspace is ready/i }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
      page.getByRole("heading", { name: /connect your call source/i }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toHaveCount(0);

    // Done screen routes to /meetings, not the sales dashboard.
    const goBtn = page.getByRole("button", { name: /go to meetings/i });
    await expect(goBtn).toBeVisible();
    await goBtn.click();
    await page.waitForURL(/\/meetings(\?|$|\/)/);
  });

  test("sales signup still shows the call-source step (regression)", async ({
    page,
  }) => {
    await mockOnboarding(page, "sales");
    await seedOnboardingToken(page);
    await walkToStep4(page);
    await submitSalesInvites(page);

    // Sales flow is unchanged: the call-source step appears after invites.
    await expect(
      page.getByRole("heading", { name: /connect your call source/i }),
    ).toBeVisible({ timeout: 10_000 });
  });
});
