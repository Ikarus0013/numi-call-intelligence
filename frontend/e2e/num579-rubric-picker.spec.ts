/**
 * NUM-579 — E2E coverage for the onboarding coaching-rubric picker.
 *
 * Backend is mocked end-to-end (no real DB). Drives the full 6-step wizard
 * up to and through the new step 6, then asserts:
 *   - GET /coaching/rubric-templates was fetched (no hardcoded list)
 *   - GET /coaching/settings prefilled the radio
 *   - clicking a different template + Continue PATCHes /coaching/settings
 *     with the chosen id, then POSTs /onboarding/complete, then lands "done"
 *
 * Locale forced to `en` to match the message catalog used by assertions.
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const ONBOARDING_TOKEN = "onboarding-jwt.stub.value";
const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access.stub";

const TEMPLATES = [
  {
    id: "saas_outbound",
    motion: "saas_outbound",
    name: "SaaS outbound",
    description:
      "You are scoring an outbound sales call where a SaaS rep is calling a target buyer for the first time. Reward concise relevance and prospect-centric questions.",
    item_count: 7,
    items: [],
  },
  {
    id: "agency_discovery",
    motion: "agency_discovery",
    name: "Agency discovery",
    description:
      "You are scoring a first discovery call between a services/agency rep and a prospective client. Reward depth over breadth.",
    item_count: 7,
    items: [],
  },
  {
    id: "recruiting_outbound",
    motion: "recruiting_outbound",
    name: "Recruiting outbound",
    description:
      "You are scoring an outbound call from a recruiter to a passive candidate. Earn permission, personalize relevance, secure a next conversation.",
    item_count: 9,
    items: [],
  },
  {
    id: "generic_discovery",
    motion: "generic_discovery",
    name: "Generic discovery",
    description:
      "You are scoring a sales/discovery call where the motion is not yet known. Score on universal sales fundamentals.",
    item_count: 6,
    items: [],
  },
];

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
      body_de: "Auftragsverarbeitungsvereinbarung – Testtext.\n".repeat(50),
      body_en: "Data Processing Agreement – test text.\n".repeat(50),
    });
  });
  await page.route("**/onboarding/avv/sign", async (route) => {
    await fulfillJson(route, 200, { signed_at: new Date().toISOString() });
  });
  await page.route("**/onboarding/invites", async (route) => {
    await fulfillJson(route, 201, { invites: [] });
  });
  await page.route("**/onboarding/call-source", async (route) => {
    await fulfillJson(route, 200, {});
  });
}

test.describe("NUM-579 — Coaching rubric picker", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  test("loads templates + current setting, PATCHes pick, completes wizard", async ({
    page,
  }) => {
    await seedOnboardingToken(page);
    await mockWizardUpToCallSource(page);

    let templatesHits = 0;
    let settingsGetHits = 0;
    let patchPayload: { default_rubric_template_id?: string } | null = null;
    let completeHits = 0;

    await page.route("**/coaching/rubric-templates", async (route) => {
      templatesHits += 1;
      expect(route.request().method()).toBe("GET");
      expect(route.request().headers().authorization).toBe(
        `Bearer ${ACCESS_TOKEN}`,
      );
      await fulfillJson(route, 200, TEMPLATES);
    });

    await page.route("**/coaching/settings", async (route) => {
      const method = route.request().method();
      if (method === "GET") {
        settingsGetHits += 1;
        await fulfillJson(route, 200, {
          default_rubric_template_id: "generic_discovery",
        });
        return;
      }
      if (method === "PATCH") {
        patchPayload = JSON.parse(route.request().postData() ?? "{}");
        await fulfillJson(route, 200, {
          default_rubric_template_id:
            patchPayload?.default_rubric_template_id ?? "generic_discovery",
        });
        return;
      }
      await route.fallback();
    });

    await page.route("**/onboarding/complete", async (route) => {
      completeHits += 1;
      await fulfillJson(route, 200, {
        onboarded_at: new Date().toISOString(),
      });
    });

    await page.goto("/onboarding");

    // Step 1
    await page.getByLabel(/workspace name/i).fill("Acme Sales");
    await page.getByRole("button", { name: /continue/i }).click();

    // Step 2
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: /continue/i }).click();

    // Step 3 — AVV
    const avvScroller = page.locator("div.overflow-y-auto").first();
    await avvScroller.evaluate(
      (el) => ((el as HTMLDivElement).scrollTop = el.scrollHeight),
    );
    await page.getByRole("checkbox").check();
    await page
      .getByRole("button", { name: /i agree on behalf of my organization/i })
      .click();

    // Step 4 — invites: skip
    await expect(
      page.getByRole("heading", { name: /invite your reps/i }),
    ).toBeVisible();
    await page.getByRole("button", { name: /skip for now/i }).click();

    // Step 5 — call source
    await expect(
      page.getByRole("heading", { name: /connect your call source/i }),
    ).toBeVisible();
    await page.getByRole("button", { name: /manual upload/i }).click();

    // Step 6 — rubric picker
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 5_000 });
    await expect.poll(() => templatesHits).toBeGreaterThan(0);
    await expect.poll(() => settingsGetHits).toBeGreaterThan(0);

    // Progress bar should read 6 / 6
    await expect(page.getByText(/^6 \/ 6$/)).toBeVisible();

    // Generic is pre-selected
    await expect(
      page.getByRole("radio", { name: /generic discovery/i }),
    ).toHaveAttribute("aria-checked", "true");

    // Pick SaaS outbound + continue
    await page.getByRole("radio", { name: /saas outbound/i }).click();
    await expect(
      page.getByRole("radio", { name: /saas outbound/i }),
    ).toHaveAttribute("aria-checked", "true");

    await page.getByRole("button", { name: /^continue$/i }).click();

    await expect(
      page.getByRole("heading", { name: /workspace is ready/i }),
    ).toBeVisible({ timeout: 5_000 });

    expect(patchPayload).toMatchObject({
      default_rubric_template_id: "saas_outbound",
    });
    expect(completeHits).toBe(1);
  });

  test("network failure on PATCH surfaces retryable error", async ({
    page,
  }) => {
    await seedOnboardingToken(page);
    await mockWizardUpToCallSource(page);

    await page.route("**/coaching/rubric-templates", async (route) => {
      await fulfillJson(route, 200, TEMPLATES);
    });
    await page.route("**/coaching/settings", async (route) => {
      const method = route.request().method();
      if (method === "GET") {
        await fulfillJson(route, 200, {
          default_rubric_template_id: "generic_discovery",
        });
        return;
      }
      if (method === "PATCH") {
        await route.abort("failed");
        return;
      }
      await route.fallback();
    });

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
    await page.getByRole("button", { name: /manual upload/i }).click();

    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 5_000 });

    await page.getByRole("button", { name: /^continue$/i }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: /network error/i }),
    ).toBeVisible({ timeout: 5_000 });
    await expect(page.getByRole("button", { name: /retry/i })).toBeVisible();
  });
});
