/**
 * NUM-1167 — dedicated meeting-native onboarding step.
 *
 * The proper end-state that replaces the interim NUM-1166 skip: meeting-mode
 * signups reach a purpose-built "ready to capture" step (welcome/value framing +
 * the three honest capture paths, Teams/Meet EU-only + record + upload) instead
 * of the sales invite-reps step, with an OPTIONAL teammate invite. Consent/AVV
 * are still attested (steps 1–3, covered by num1166 spec); this spec focuses on
 * the new step-4 surface.
 *
 * Backend fully mocked via page.route() (same pattern as num1166). Locale forced
 * to `en` to match the English catalog.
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

/** Meeting-mode onboarding mocks. `onInvites` observes the invite payload so we
 *  can assert the optional teammate invite is actually sent. */
async function mockMeetingOnboarding(
  page: Page,
  onInvites?: (body: unknown) => void,
) {
  await page.route("**/onboarding/workspace", (route) =>
    fulfillJson(route, 201, {
      access_token: "access.stub",
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
      workspace: { id: "ws-1", name: "Acme", slug: "acme" },
      product_mode: "meeting",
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
  await page.route("**/onboarding/invites", (route) => {
    if (onInvites) {
      try {
        onInvites(JSON.parse(route.request().postData() || "{}"));
      } catch {
        onInvites({});
      }
    }
    return fulfillJson(route, 201, { invites: [] });
  });
  await page.route("**/onboarding/complete", (route) =>
    fulfillJson(route, 200, { onboarded_at: "2026-07-21T00:00:00Z" }),
  );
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
      productMode: "meeting",
    }),
  );
  await page.route("**/meetings", (route) => {
    const req = route.request();
    if (req.resourceType() === "document") return route.fallback();
    if (req.method() !== "GET") return route.fallback();
    return fulfillJson(route, 200, []);
  });
}

async function walkToStep4(page: Page) {
  await page.goto("/onboarding");
  await page.getByLabel(/workspace name/i).fill("Acme");
  await page.getByRole("button", { name: /continue/i }).click();
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: /continue/i }).click();
  await expect(
    page.getByRole("heading", { name: /data processing agreement/i }),
  ).toBeVisible();
  await page.getByTestId("avv-scroller").evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await page.getByRole("checkbox").check();
  await page
    .getByRole("button", { name: /agree on behalf of my organization/i })
    .click();
  await expect(
    page.getByRole("heading", { name: /your meeting assistant is ready/i }),
  ).toBeVisible({ timeout: 10_000 });
}

test.describe("NUM-1167 — meeting-ready onboarding step", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  test("shows the meeting-native capture paths and no sales questions", async ({
    page,
  }) => {
    await mockMeetingOnboarding(page);
    await seedOnboardingToken(page);
    await walkToStep4(page);

    // The three honest capture paths, with the EU-only badge on the bot invite.
    await expect(page.getByText(/invite numi to a live meeting/i)).toBeVisible();
    await expect(page.getByText(/eu-only/i)).toBeVisible();
    await expect(page.getByText(/record a browser tab/i)).toBeVisible();
    await expect(page.getByText(/upload a recording/i)).toBeVisible();
    // Sovereign-EU reassurance copy is present.
    await expect(
      page.getByText(/sovereign eu infrastructure/i).first(),
    ).toBeVisible();
    // No sales call-source / rubric questions on this screen.
    await expect(
      page.getByRole("heading", { name: /connect your call source/i }),
    ).toHaveCount(0);
  });

  test("finishes with no teammate invites (optional) and lands in /meetings", async ({
    page,
  }) => {
    await mockMeetingOnboarding(page);
    await seedOnboardingToken(page);
    await walkToStep4(page);

    // Teammate invites are collapsed by default — finishing without expanding.
    await page.getByRole("button", { name: /^continue$/i }).click();
    await expect(
      page.getByRole("heading", { name: /workspace is ready/i }),
    ).toBeVisible({ timeout: 10_000 });
    await page.getByRole("button", { name: /go to meetings/i }).click();
    await page.waitForURL(/\/meetings(\?|$|\/)/);
  });

  test("optional teammate invite is sent when added", async ({ page }) => {
    let invitePayload: unknown = null;
    await mockMeetingOnboarding(page, (body) => {
      invitePayload = body;
    });
    await seedOnboardingToken(page);
    await walkToStep4(page);

    await page
      .getByRole("button", { name: /invite teammates/i })
      .click();
    await page
      .getByPlaceholder("rep@example.com")
      .first()
      .fill("colleague@numi-e2e.test");
    await page.getByRole("button", { name: /^continue$/i }).click();

    await expect(
      page.getByRole("heading", { name: /workspace is ready/i }),
    ).toBeVisible({ timeout: 10_000 });
    expect(invitePayload).toMatchObject({
      invites: [{ email: "colleague@numi-e2e.test", role: "rep" }],
    });
  });
});
