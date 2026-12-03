/**
 * NUM-816 — E2E coverage for onboarding step 5 integration-interest capture.
 *
 * Backend fully mocked. Asserts:
 *   - chip grid multi-select POSTs /onboarding/integration-interest with the
 *     FROZEN slugs in grid order (+ other free text), shows roadmap thank-you
 *     copy, and NEVER opens a new tab (the old dead-OAuth-tab bug)
 *   - aircall chip still persists pending_call_source via /onboarding/call-source
 *   - a failing interest POST does not block step completion (fire-and-forget)
 *   - Skip with zero selections completes the step without any interest POST
 *
 * Locale forced to `en` to match the message catalog used by assertions.
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const ONBOARDING_TOKEN = "onboarding-jwt.stub.value";
const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access.stub";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function seedLocaleCookie(page: Page) {
  await page.context().addCookies([
    {
      name: "NEXT_LOCALE",
      value: "en",
      url: "http://localhost:3000",
    },
  ]);
}

async function seedOnboardingToken(page: Page) {
  await page.goto("/");
  await page.evaluate(
    (tok) => sessionStorage.setItem("onboarding_token", tok),
    ONBOARDING_TOKEN,
  );
}

async function mockWizardUpToCallSource(page: Page) {
  await page.route("**/onboarding/workspace", async (route) => {
    await fulfillJson(route, 201, {
      access_token: ACCESS_TOKEN,
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
      workspace: { id: "ws-1", name: "Acme Sales", slug: "acme-sales" },
    });
  });
  await page.route("**/onboarding/avv", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await fulfillJson(route, 200, {
      version: "avv.v1.test",
      body_de: "Auftragsverarbeitungsvereinbarung. Testtext.\n".repeat(50),
      body_en: "Data Processing Agreement. Test text.\n".repeat(50),
    });
  });
  await page.route("**/onboarding/avv/sign", async (route) => {
    await fulfillJson(route, 200, { signed_at: new Date().toISOString() });
  });
  await page.route("**/onboarding/invites", async (route) => {
    await fulfillJson(route, 201, { invites: [] });
  });
}

/** Walk steps 1-4 so the wizard sits on the call-source step. */
async function walkToCallSourceStep(page: Page) {
  await page.goto("/onboarding");

  await page.getByLabel(/workspace name/i).fill("Acme Sales");
  await page.getByRole("button", { name: /continue/i }).click();

  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: /continue/i }).click();

  const avvScroller = page.locator("div.overflow-y-auto").first();
  await avvScroller.evaluate(
    (el) => ((el as HTMLDivElement).scrollTop = el.scrollHeight),
  );
  await page.getByRole("checkbox").check();
  await page
    .getByRole("button", { name: /i agree on behalf of my organization/i })
    .click();

  await page.getByRole("button", { name: /skip for now/i }).click();

  await expect(
    page.getByRole("heading", { name: /connect your call source/i }),
  ).toBeVisible();
}

test.describe("NUM-816 — Step 5 integration-interest capture", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
    await seedOnboardingToken(page);
    await mockWizardUpToCallSource(page);
  });

  test("chips + Other POST frozen slugs, show roadmap copy, open no tab", async ({
    page,
    context,
  }) => {
    let interestPayload: { tools?: string[]; other_text?: string | null } | null =
      null;
    let callSourcePayload: { source_type?: string } | null = null;

    await page.route("**/onboarding/integration-interest", async (route) => {
      interestPayload = JSON.parse(route.request().postData() ?? "{}");
      await fulfillJson(route, 200, { recorded: interestPayload?.tools ?? [] });
    });
    await page.route("**/onboarding/call-source", async (route) => {
      callSourcePayload = JSON.parse(route.request().postData() ?? "{}");
      await fulfillJson(route, 200, {});
    });

    const popups: unknown[] = [];
    context.on("page", (p) => popups.push(p));

    await walkToCallSourceStep(page);

    // Multi-select: clicked out of grid order on purpose — payload must come
    // back in grid order (frozen analytics keys).
    await page.getByRole("button", { name: "Aircall", exact: true }).click();
    await page.getByRole("button", { name: "Zoom", exact: true }).click();
    await page.getByRole("button", { name: "Other", exact: true }).click();
    await page.getByPlaceholder(/which tool do you use/i).fill("Talkdesk");

    await page.getByRole("button", { name: /^continue$/i }).click();

    // Roadmap confirmation copy — must say roadmap, not live.
    await expect(
      page.getByText(/these integrations are on our roadmap/i),
    ).toBeVisible();
    await expect(page.getByText(/zoom, aircall and talkdesk/i)).toBeVisible();

    await expect.poll(() => interestPayload).not.toBeNull();
    expect(interestPayload).toMatchObject({
      tools: ["zoom", "aircall", "other"],
      other_text: "Talkdesk",
    });
    // Aircall chip keeps feeding pending_call_source for the future OAuth
    // resume flow.
    await expect.poll(() => callSourcePayload).not.toBeNull();
    expect(callSourcePayload).toMatchObject({ source_type: "aircall" });

    // The old bug: aircall/hubspot opened a dead /integrations/{source}/start
    // tab. No popup may open anywhere on this step.
    expect(popups).toHaveLength(0);

    // Continue from the thank-you screen lands on the rubric step.
    await page.getByRole("button", { name: /^continue$/i }).click();
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 5_000 });
  });

  test("failing interest POST never blocks step completion", async ({
    page,
  }) => {
    await page.route("**/onboarding/integration-interest", async (route) => {
      await route.abort("failed");
    });
    await page.route("**/onboarding/call-source", async (route) => {
      await fulfillJson(route, 200, {});
    });

    await walkToCallSourceStep(page);

    await page.getByRole("button", { name: "Pipedrive", exact: true }).click();
    await page.getByRole("button", { name: /^continue$/i }).click();

    await expect(
      page.getByText(/these integrations are on our roadmap/i),
    ).toBeVisible();
    await page.getByRole("button", { name: /^continue$/i }).click();
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 5_000 });
  });

  test("skip with zero selections completes without an interest POST", async ({
    page,
  }) => {
    let interestHits = 0;
    await page.route("**/onboarding/integration-interest", async (route) => {
      interestHits += 1;
      await fulfillJson(route, 200, { recorded: [] });
    });
    await page.route("**/onboarding/call-source", async (route) => {
      await fulfillJson(route, 200, {});
    });

    await walkToCallSourceStep(page);

    await page.getByRole("button", { name: /i'll do this later/i }).click();
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 5_000 });
    expect(interestHits).toBe(0);
  });
});
