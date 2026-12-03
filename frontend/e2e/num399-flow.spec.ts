/**
 * NUM-624 — E2E coverage for NUM-399 self-serve sign-up + onboarding.
 *
 * Backend is fully mocked via page.route() — these specs assert FE flow
 * wiring only. Manual smoke against staging (real Loops / OAuth / DB rows)
 * is tracked in NUM-624's done-when separately.
 *
 * Locale is forced to `en` so assertions can match the English message
 * catalog (default request locale is `de`).
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const ONBOARDING_TOKEN = "onboarding-jwt.stub.value";
const REFRESH_TOKEN = "refresh-jwt.stub.value";

/* --------------------------------------------------------------------------
 * Helpers
 * -------------------------------------------------------------------------- */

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

/**
 * NUM-1444: the signup page resolves the live signup mode on mount so
 * analytics events carry a signup_mode cohort tag. Left unmocked, the
 * request falls through to the Next server's 404 page, which keeps
 * `waitUntil: "networkidle"` navigations from ever settling.
 */
async function mockSignupStatus(page: Page, mode = "open") {
  await page.route("**/auth/signup/status", async (route) => {
    await fulfillJson(route, 200, { mode });
  });
}

/**
 * The signup + invite pages compute password strength synchronously via
 * an eager-imported zxcvbn module (NUM-731). The strength meter is rendered
 * as soon as the password input has any value; tests must still wait for
 * the meter to advance to "Strong" before clicking submit so form
 * validation (pwScore >= 3) passes.
 */
async function waitForPasswordStrong(page: Page) {
  await expect(page.getByRole("meter")).toHaveAttribute(
    "aria-valuenow",
    /3|4/,
    { timeout: 5_000 },
  );
}

async function seedOnboardingToken(page: Page) {
  // Open any same-origin page so we can write sessionStorage before the
  // /onboarding entry-point runs its mount effect.
  await page.goto("/");
  await page.evaluate(
    (tok) => sessionStorage.setItem("onboarding_token", tok),
    ONBOARDING_TOKEN,
  );
}

/**
 * Walk the wizard from step 1 through to "done". Each backend call is
 * mocked happy-path. Returns the route handler IDs in case the caller
 * wants to swap one out for an error variant.
 */
async function mockOnboardingHappyPath(page: Page) {
  await page.route("**/onboarding/workspace", async (route) => {
    await fulfillJson(route, 201, {
      access_token: "access.stub",
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
      workspace: { id: "ws-1", name: "Acme Sales", slug: "acme-sales" },
    });
  });
  // AVV (Auftragsverarbeitungsvereinbarung / Data Processing Agreement) step
  // inserted between consent and invites. Long body so scrolling-to-end
  // (which gates the agreement checkbox) actually requires a scroll.
  await page.route("**/onboarding/avv", async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    await fulfillJson(route, 200, {
      version: "avv.v1.test",
      body_de: "Auftragsverarbeitungsvereinbarung (Mock-Text).\n".repeat(60),
      body_en: "Data Processing Agreement (mock text).\n".repeat(60),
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
  await page.route("**/onboarding/complete", async (route) => {
    await fulfillJson(route, 200, { onboarded_at: new Date().toISOString() });
  });
  // NUM-579: rubric picker step inserted between call source and "done".
  await page.route("**/coaching/rubric-templates", async (route) => {
    await fulfillJson(route, 200, [
      {
        id: "saas_outbound",
        motion: "saas_outbound",
        name: "SaaS outbound",
        description: "Score outbound SaaS calls.",
        item_count: 1,
        items: [],
      },
      {
        id: "generic_discovery",
        motion: "generic_discovery",
        name: "Generic discovery",
        description: "Generic fallback rubric.",
        item_count: 1,
        items: [],
      },
    ]);
  });
  await page.route("**/coaching/settings", async (route) => {
    if (route.request().method() === "GET") {
      await fulfillJson(route, 200, {
        default_rubric_template_id: "generic_discovery",
      });
      return;
    }
    if (route.request().method() === "PATCH") {
      const body = JSON.parse(route.request().postData() ?? "{}");
      await fulfillJson(route, 200, {
        default_rubric_template_id:
          body.default_rubric_template_id ?? "generic_discovery",
      });
      return;
    }
    await route.fallback();
  });
}

/**
 * After bootstrapSession adopts a token pair, AuthContext immediately calls
 * /auth/v2/me to populate currentUser so (app)/layout's guard lets the
 * dashboard render instead of bouncing to /login. (NUM-660 regression guard.)
 */
async function mockAuthMe(
  page: Page,
  overrides: { role?: "manager" | "owner" | "rep" } = {},
) {
  await page.route("**/auth/v2/me", async (route) => {
    await fulfillJson(route, 200, {
      user_id: "user-1",
      name: "Founder",
      email: "founder@numi-e2e.test",
      workspace_id: "ws-1",
      role: overrides.role ?? "owner",
      session_id: "sess-1",
      workspaces: [
        { id: "ws-1", name: "Acme Sales", role: overrides.role ?? "owner" },
      ],
    });
  });
}

/* --------------------------------------------------------------------------
 * Happy paths
 * -------------------------------------------------------------------------- */

test.describe("NUM-399 — Email signup happy path", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
    await mockSignupStatus(page);
  });

  // NUM-731 / NUM-735 Option B: CI now runs against `next build && next start`
  // so the prod CSP (no 'unsafe-eval') is exercised against a production bundle
  // where React Refresh isn't injected. Eager zxcvbn import + waitUntil
  // "networkidle" are retained as durable cleanups.
  test("signup → verify-email → 6-step wizard → dashboard", async ({ page }) => {
    // 1. /signup — submit form, expect check-email screen
    await page.route("**/auth/signup", async (route) => {
      expect(route.request().method()).toBe("POST");
      expect(JSON.parse(route.request().postData() ?? "{}")).toMatchObject({
        email: "founder@numi-e2e.test",
        password: expect.any(String),
      });
      await route.fulfill({ status: 204, body: "" });
    });

    await page.goto("/signup", { waitUntil: "networkidle" });
    await expect(
      page.getByRole("heading", { name: /create your numi account/i }),
    ).toBeVisible();

    await page.getByLabel(/email/i).fill("founder@numi-e2e.test");
    await page
      .getByLabel(/^password$/i)
      .fill("correct-horse-battery-staple-9!");
    await waitForPasswordStrong(page);
    await page.getByRole("button", { name: /create account/i }).click();

    await expect(
      page.getByRole("heading", { name: /we sent you a link/i }),
    ).toBeVisible();

    // 2. /verify-email?token=... — mock returns onboarding_token, FE redirects
    await page.route("**/auth/verify-email", async (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}");
      expect(body.token).toBe("valid-verify-token");
      await fulfillJson(route, 200, { onboarding_token: ONBOARDING_TOKEN });
    });
    await mockOnboardingHappyPath(page);
    await mockAuthMe(page, { role: "owner" });

    await page.goto("/verify-email?token=valid-verify-token", {
      waitUntil: "networkidle",
    });
    await page.waitForURL(/\/onboarding/);
    await page.waitForLoadState("networkidle");

    // 3. Wizard step 1 — workspace name
    await expect(
      page.getByRole("heading", { name: /what's your team called/i }),
    ).toBeVisible();
    await page.getByLabel(/workspace name/i).fill("Acme Sales");
    await page.getByRole("button", { name: /continue/i }).click();

    // 4. Wizard step 2 — consent
    await expect(
      page.getByRole("heading", { name: /privacy notice|datenschutzhinweis/i }),
    ).toBeVisible();
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: /continue/i }).click();

    // 5. Wizard step 3 — AVV / Data Processing Agreement.
    // The agreement checkbox is disabled until the user scrolls the doc viewer
    // to the bottom; mock body is long enough that we must scroll.
    await expect(
      page.getByRole("heading", { name: /data processing agreement/i }),
    ).toBeVisible();
    const avvScroller = page.getByTestId("avv-scroller");
    await expect(avvScroller).toBeVisible();
    await avvScroller.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await page.getByRole("checkbox").check();
    await page
      .getByRole("button", { name: /agree on behalf of my organization/i })
      .click();

    // 6. Wizard step 4 — invites (add one + send)
    await expect(
      page.getByRole("heading", { name: /invite your reps/i }),
    ).toBeVisible();
    await page
      .getByPlaceholder("rep@example.com")
      .first()
      .fill("rep1@numi-e2e.test");
    await page.getByRole("button", { name: /send invites/i }).click();

    // 7. Wizard step 5 — call source
    await expect(
      page.getByRole("heading", { name: /connect your call source/i }),
    ).toBeVisible();
    await page.getByRole("button", { name: /manual upload/i }).click();

    // 8. Wizard step 6 — coaching rubric picker (NUM-579). Default selection
    // comes from mocked /coaching/settings; just click continue.
    await expect(
      page.getByRole("heading", { name: /what should numi coach/i }),
    ).toBeVisible({ timeout: 10_000 });
    await page.getByRole("button", { name: /^continue$/i }).click();

    // 9. Done screen → click "go to dashboard" → redirected
    await expect(
      page.getByRole("heading", { name: /workspace is ready/i }),
    ).toBeVisible({ timeout: 10_000 });
    await page.getByRole("button", { name: /go to dashboard/i }).click();
    // NUM-660: bootstrapSession + mocked /auth/v2/me must land us on
    // /dashboard. A bounce to /login means the session handoff broke.
    await page.waitForURL(/\/dashboard(\?|$|\/)/);
  });
});

test.describe("NUM-399 — Google OAuth signup", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
    await mockSignupStatus(page);
  });

  // NUM-732: un-fixme'd once CI runs the prod build (NUM-735 Option B /
  // NUM-736), which eliminates the dev-mode cold-start latency that was
  // tripping this spec's navigation race.
  test("signup page → 'Continue with Google' fetches start + redirects to auth_url", async ({
    page,
  }) => {
    // Mock /auth/google/start so the FE never reaches the real backend; the
    // returned auth_url is a same-origin relative path so the navigation
    // stays inside Playwright (no CI egress) and route.fulfill intercepts
    // the resulting GET.
    let startHit = false;
    const stubAuthUrl = "/__e2e_google_consent_stub";
    await page.route("**/auth/google/start", async (route) => {
      startHit = true;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ auth_url: stubAuthUrl }),
      });
    });
    await page.route(`**${stubAuthUrl}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "text/html",
        body: "<html><body>OAuth stub</body></html>",
      });
    });

    await page.goto("/signup");
    await expect(
      page.getByRole("heading", { name: /create your numi account/i }),
    ).toBeVisible();

    const googleButton = page.getByRole("button", {
      name: /continue with google/i,
    });
    // The Google button is feature-flagged on at the dev server's
    // NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED — set in playwright.config.ts.
    // If a runner overrides that, skip rather than fail.
    if ((await googleButton.count()) === 0) {
      test.skip(true, "NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED is not true");
    }

    await googleButton.click();
    await page.waitForURL(new RegExp(stubAuthUrl));
    expect(startHit).toBe(true);
  });
});

test.describe("NUM-399 — Invite acceptance", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  // NUM-731 / NUM-735 Option B: see signup spec note above.
  test("email + password path lands rep on /calls", async ({ page }) => {
    const token = "invite-token-rep";
    await page.route(`**/invites/${token}`, async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await fulfillJson(route, 200, {
        workspace_name: "Acme Sales",
        inviter_name: "Jane Manager",
        email: "newrep@numi-e2e.test",
      });
    });
    await page.route(`**/invites/${token}/accept`, async (route) => {
      const body = JSON.parse(route.request().postData() ?? "{}");
      expect(body.name).toBe("New Rep");
      expect(body.password).toBeTruthy();
      await fulfillJson(route, 200, {
        refresh_token: REFRESH_TOKEN,
        access_token: "access.stub",
        role: "rep",
      });
    });
    await mockAuthMe(page, { role: "rep" });

    await page.goto(`/invite/${token}`, { waitUntil: "networkidle" });
    await expect(
      page.getByRole("heading", { name: /you'?ve been invited/i }),
    ).toBeVisible();
    // Email is pre-filled and read-only.
    const emailField = page.getByLabel(/^email$/i);
    await expect(emailField).toHaveValue("newrep@numi-e2e.test");
    await expect(emailField).toBeDisabled();

    await page.getByLabel(/your name/i).fill("New Rep");
    await page
      .getByLabel(/password/i)
      .fill("correct-horse-battery-staple-9!");
    await waitForPasswordStrong(page);
    await page.getByRole("button", { name: /join workspace/i }).click();

    // NUM-660: invite accept must establish a session and land the rep on
    // /calls. A bounce to /login means the access_token from the accept
    // response was dropped.
    await page.waitForURL(/\/calls(\?|$|\/)/);
  });

  test("Google OAuth path triggers /auth/google/start", async ({ page }) => {
    const token = "invite-token-google";
    await page.route(`**/invites/${token}`, async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await fulfillJson(route, 200, {
        workspace_name: "Acme Sales",
        inviter_name: "Jane Manager",
        email: "newrep@numi-e2e.test",
      });
    });

    let startHit = false;
    await page.route("**/auth/google/start*", async (route) => {
      startHit = true;
      await fulfillJson(route, 200, {
        auth_url: "http://localhost:3000/login?stub=google-oauth",
      });
    });

    await page.goto(`/invite/${token}`);
    const googleBtn = page.getByRole("button", {
      name: /continue with google/i,
    });
    if ((await googleBtn.count()) === 0) {
      test.skip(true, "NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED is not true");
    }
    await googleBtn.click();

    await page.waitForURL(/login\?stub=google-oauth/, { timeout: 5_000 });
    expect(startHit).toBe(true);
  });
});

/* --------------------------------------------------------------------------
 * Error branches (NUM-624 done-when explicit list)
 * -------------------------------------------------------------------------- */

test.describe("NUM-399 — Error branches", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
  });

  // NUM-731 / NUM-735 Option B: see signup spec note above.
  test("expired verification token shows expired UI + resend form", async ({
    page,
  }) => {
    await page.route("**/auth/verify-email", async (route) => {
      await fulfillJson(route, 400, {
        detail: "Verification token has expired",
      });
    });

    await page.goto("/verify-email?token=expired-token", {
      waitUntil: "networkidle",
    });
    await expect(
      page.getByRole("heading", { name: /link expired/i }),
    ).toBeVisible({ timeout: 15_000 });
    await expect(page.getByLabel(/email address/i)).toBeVisible();
    await expect(
      page.getByRole("button", { name: /send new link/i }),
    ).toBeVisible();
  });

  // NUM-732: un-fixme'd once CI runs the prod build (NUM-735 Option B /
  // NUM-736), which eliminates the dev-mode hydration race that was
  // tripping the alert-visibility wait.
  test("slug conflict on workspace step surfaces inline error", async ({
    page,
  }) => {
    await seedOnboardingToken(page);

    let calls = 0;
    await page.route("**/onboarding/workspace", async (route) => {
      calls += 1;
      await fulfillJson(route, 409, {
        detail: "Workspace slug already exists; please choose a different name.",
      });
    });

    await page.goto("/onboarding");

    // Step 1
    await page.getByLabel(/workspace name/i).fill("Acme Sales");
    await page.getByRole("button", { name: /continue/i }).click();

    // Step 2 — consent + submit, which should hit /onboarding/workspace
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: /continue/i }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: /slug already exists/i }),
    ).toBeVisible({ timeout: 5_000 });
    expect(calls).toBe(1);

    // Inline error exposes a Retry button.
    await expect(page.getByRole("button", { name: /retry/i })).toBeVisible();
  });

  // NUM-732: un-fixme'd once CI runs the prod build (NUM-735 Option B /
  // NUM-736). Walks step 1 → consent → AVV → invites so the aborted
  // /onboarding/invites POST is the one that surfaces the alert.
  test("network error on invite step shows retryable error", async ({
    page,
  }) => {
    await seedOnboardingToken(page);

    await page.route("**/onboarding/workspace", async (route) => {
      await fulfillJson(route, 201, {
        access_token: "access.stub",
        refresh_token: REFRESH_TOKEN,
        token_type: "bearer",
        workspace: { id: "ws-1", name: "Acme Sales", slug: "acme-sales" },
      });
    });
    await page.route("**/onboarding/avv", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      await fulfillJson(route, 200, {
        version: "avv.v1.test",
        body_de: "Auftragsverarbeitungsvereinbarung (Mock-Text).\n".repeat(60),
        body_en: "Data Processing Agreement (mock text).\n".repeat(60),
      });
    });
    await page.route("**/onboarding/avv/sign", async (route) => {
      await fulfillJson(route, 200, { signed_at: new Date().toISOString() });
    });
    await page.route("**/onboarding/invites", (route) =>
      route.abort("failed"),
    );

    await page.goto("/onboarding");

    // Step 1 — workspace name
    await page.getByLabel(/workspace name/i).fill("Acme Sales");
    await page.getByRole("button", { name: /continue/i }).click();

    // Step 2 — consent + submit (succeeds)
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: /continue/i }).click();

    // Step 3 — AVV / Data Processing Agreement: scroll to end, check, agree.
    await expect(
      page.getByRole("heading", { name: /data processing agreement/i }),
    ).toBeVisible();
    const avvScroller = page.getByTestId("avv-scroller");
    await expect(avvScroller).toBeVisible();
    await avvScroller.evaluate((el) => {
      el.scrollTop = el.scrollHeight;
    });
    await page.getByRole("checkbox").check();
    await page
      .getByRole("button", { name: /agree on behalf of my organization/i })
      .click();

    // Step 4 — invites: fill + send → aborted route surfaces the alert.
    await expect(
      page.getByRole("heading", { name: /invite your reps/i }),
    ).toBeVisible();
    await page
      .getByPlaceholder("rep@example.com")
      .first()
      .fill("rep@numi-e2e.test");
    await page.getByRole("button", { name: /send invites/i }).click();

    await expect(
      page.getByRole("alert").filter({ hasText: /network error/i }),
    ).toBeVisible({ timeout: 5_000 });
    await expect(page.getByRole("button", { name: /retry/i })).toBeVisible();
  });
});
