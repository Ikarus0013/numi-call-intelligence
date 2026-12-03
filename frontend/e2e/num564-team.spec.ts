/**
 * NUM-564 — Manager team page (list, invite, resend, revoke).
 *
 * Backend is fully mocked via page.route() — these specs assert FE flow
 * wiring only. The /team route is gated by AuthContext silent refresh,
 * so each test seeds `cc_refresh_token` in localStorage and stubs the
 * /auth/v2/refresh + /auth/v2/me responses to put a manager user on the
 * page before the layout's manager guard runs.
 *
 * Locale is forced to `en` so assertions can match the English message
 * catalog (default request locale is `de`).
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const REFRESH_TOKEN = "refresh-jwt.stub.value";
const MANAGER = {
  user_id: "u-1",
  name: "Jane Manager",
  email: "jane@numi-e2e.test",
  workspace_id: "ws-1",
  role: "manager",
  session_id: "s-1",
  workspaces: [{ id: "ws-1", name: "Acme Sales", role: "manager" }],
};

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

async function seedManagerSession(page: Page) {
  // Stub the silent refresh + me endpoints so AuthContext authenticates
  // as a manager before the layout's redirect-to-/login fires.
  await page.route("**/auth/v2/refresh", async (route) => {
    await fulfillJson(route, 200, {
      access_token: "access.stub",
      refresh_token: REFRESH_TOKEN,
    });
  });
  await page.route("**/auth/v2/me", async (route) => {
    await fulfillJson(route, 200, MANAGER);
  });
  // Seed the refresh token so AuthContext's mount effect triggers silent refresh.
  await page.goto("/");
  await page.evaluate(
    (rt) => localStorage.setItem("cc_refresh_token", rt),
    REFRESH_TOKEN,
  );
}

function inviteFixture(overrides: Partial<{
  id: string;
  email: string;
  role: "rep" | "manager";
  status: "active" | "expired" | "accepted" | "revoked";
}> = {}) {
  const now = new Date();
  return {
    id: overrides.id ?? "inv-1",
    email: overrides.email ?? "pending@numi-e2e.test",
    role: overrides.role ?? "rep",
    status: overrides.status ?? "active",
    invited_by_rep_id: "u-1",
    expires_at: new Date(now.getTime() + 14 * 86_400_000).toISOString(),
    accepted_at: null,
    revoked_at: null,
    created_at: now.toISOString(),
  };
}

test.describe("NUM-564 — Team page", () => {
  test.beforeEach(async ({ page }) => {
    await seedLocaleCookie(page);
    await seedManagerSession(page);
  });

  test("renders reps + pending invites with status pills", async ({ page }) => {
    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, [
        {
          id: "rep-1",
          name: "Anna Rep",
          email: "anna@numi-e2e.test",
          is_active: true,
        },
      ]);
    });
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, [
        inviteFixture({ email: "pending@numi-e2e.test", status: "active" }),
        inviteFixture({
          id: "inv-2",
          email: "old@numi-e2e.test",
          status: "expired",
        }),
        inviteFixture({
          id: "inv-3",
          email: "revoked@numi-e2e.test",
          status: "revoked",
        }),
      ]);
    });

    await page.goto("/team");

    await expect(
      page.getByRole("heading", { name: /^team$/i }),
    ).toBeVisible();
    await expect(page.getByText("Anna Rep")).toBeVisible();
    await expect(page.getByText("pending@numi-e2e.test")).toBeVisible();

    // Active rep + active invite both render "Active" pills; assert at row level.
    await expect(
      page
        .getByRole("row")
        .filter({ hasText: "Anna Rep" })
        .getByText("Active", { exact: true }),
    ).toBeVisible();
    await expect(
      page
        .getByRole("row")
        .filter({ hasText: "old@numi-e2e.test" })
        .getByText("Expired", { exact: true }),
    ).toBeVisible();
    await expect(
      page
        .getByRole("row")
        .filter({ hasText: "revoked@numi-e2e.test" })
        .getByText("Revoked", { exact: true }),
    ).toBeVisible();
  });

  test("non-managers are redirected to /dashboard", async ({ page }) => {
    // Override /auth/v2/me to return a rep instead of a manager.
    await page.unroute("**/auth/v2/me");
    await page.route("**/auth/v2/me", async (route) => {
      await fulfillJson(route, 200, { ...MANAGER, role: "rep" });
    });

    await page.goto("/team");
    await page.waitForURL(/\/dashboard|\/login/);
  });

  test("Invite modal submits POST /api/invites and refreshes the list", async ({
    page,
  }) => {
    let invites = [inviteFixture({ email: "existing@numi-e2e.test" })];

    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, []);
    });
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, invites);
    });

    let createCalls = 0;
    let createdEmail = "";
    let createdRole = "";
    await page.route("**/api/invites", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      createCalls += 1;
      const body = JSON.parse(route.request().postData() ?? "{}");
      createdEmail = body.email;
      createdRole = body.role;
      invites = [
        ...invites,
        inviteFixture({
          id: "inv-new",
          email: body.email,
          role: body.role,
          status: "active",
        }),
      ];
      await fulfillJson(route, 200, invites[invites.length - 1]);
    });

    await page.goto("/team");
    await expect(
      page.getByText("existing@numi-e2e.test"),
    ).toBeVisible();

    await page
      .getByRole("button", { name: /invite rep/i })
      .first()
      .click();

    const dialog = page.getByRole("dialog");
    await expect(
      dialog.getByRole("heading", { name: /invite a rep/i }),
    ).toBeVisible();

    await dialog.getByLabel(/email/i).fill("newhire@numi-e2e.test");
    await dialog.getByLabel(/role/i).selectOption("manager");
    await dialog.getByRole("button", { name: /send invite/i }).click();

    // Dialog closes
    await expect(dialog).toBeHidden({ timeout: 5_000 });
    // New row appears
    await expect(page.getByText("newhire@numi-e2e.test")).toBeVisible();

    expect(createCalls).toBe(1);
    expect(createdEmail).toBe("newhire@numi-e2e.test");
    expect(createdRole).toBe("manager");
  });

  test("Invite modal surfaces backend error and stays open", async ({ page }) => {
    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, []);
    });
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, []);
    });
    await page.route("**/api/invites", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      await fulfillJson(route, 429, {
        detail: "Too many requests — please try again later.",
      });
    });

    await page.goto("/team");
    await page
      .getByRole("button", { name: /invite your first rep/i })
      .click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel(/email/i).fill("flood@numi-e2e.test");
    await dialog.getByRole("button", { name: /send invite/i }).click();

    await expect(
      dialog.getByRole("alert").filter({ hasText: /too many requests/i }),
    ).toBeVisible();
    // Modal remains open
    await expect(dialog).toBeVisible();
  });

  test("Resend re-POSTs the same email", async ({ page }) => {
    const invite = inviteFixture({ email: "pending@numi-e2e.test" });
    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, []);
    });
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, [invite]);
    });

    let resendEmail = "";
    await page.route("**/api/invites", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      const body = JSON.parse(route.request().postData() ?? "{}");
      resendEmail = body.email;
      await fulfillJson(route, 200, invite);
    });

    await page.goto("/team");
    await expect(page.getByText("pending@numi-e2e.test")).toBeVisible();

    await page
      .getByRole("button", { name: /resend invite to pending@numi-e2e.test/i })
      .click();

    await expect.poll(() => resendEmail).toBe("pending@numi-e2e.test");
  });

  test("Revoke confirms then DELETEs /api/invites/{id}", async ({ page }) => {
    const invite = inviteFixture({ email: "doomed@numi-e2e.test" });
    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, []);
    });

    let invitesPayload = [invite];
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, invitesPayload);
    });

    let deletedId = "";
    await page.route(`**/api/invites/${invite.id}`, async (route) => {
      if (route.request().method() !== "DELETE") return route.fallback();
      deletedId = invite.id;
      invitesPayload = [{ ...invite, status: "revoked", revoked_at: new Date().toISOString() }];
      await route.fulfill({ status: 204, body: "" });
    });

    // Auto-accept the confirm() dialog.
    page.on("dialog", (dialog) => dialog.accept());

    await page.goto("/team");
    await expect(page.getByText("doomed@numi-e2e.test")).toBeVisible();

    await page
      .getByRole("button", { name: /revoke invite for doomed@numi-e2e.test/i })
      .click();

    await expect.poll(() => deletedId).toBe(invite.id);
    // Row re-renders with Revoked status and the action buttons disappear.
    await expect(
      page
        .getByRole("row")
        .filter({ hasText: "doomed@numi-e2e.test" })
        .getByText("Revoked", { exact: true }),
    ).toBeVisible();
  });

  test("empty list renders the empty-state CTA", async ({ page }) => {
    await page.route("**/users", async (route) => {
      await fulfillJson(route, 200, []);
    });
    await page.route("**/api/invites?status=all", async (route) => {
      await fulfillJson(route, 200, []);
    });

    await page.goto("/team");
    await expect(page.getByText(/no team members yet/i)).toBeVisible();
    await expect(
      page.getByRole("button", { name: /invite your first rep/i }),
    ).toBeVisible();
  });

  test("load error renders a retry CTA", async ({ page }) => {
    await page.route("**/users", (route) => route.abort("failed"));
    await page.route("**/api/invites?status=all", (route) =>
      route.abort("failed"),
    );

    await page.goto("/team");
    await expect(page.getByRole("alert")).toBeVisible();
    await expect(
      page.getByRole("button", { name: /^retry$/i }),
    ).toBeVisible();
  });
});
