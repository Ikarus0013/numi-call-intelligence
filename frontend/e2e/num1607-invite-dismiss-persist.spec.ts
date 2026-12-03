/**
 * NUM-1607 — dismissing a terminal invite card must survive a refresh.
 *
 * Ron hit this on 2026-09-08: closing the red "Google Meet meeting" failed-join
 * card worked, then a reload brought it straight back. `useBotInvites` kept the
 * dismissed ids in an in-memory Set that died with the page, and the backend
 * `list_invites` has no dismissed filter, so every refresh re-rendered the same
 * terminal invite.
 *
 * These specs drive the real meetings page in Chromium with real localStorage,
 * because that is the only place the bug lived — the hook's logic looked fine in
 * isolation. They cover the four things that can regress:
 *   1. dismiss survives a hard reload (the reported bug);
 *   2. the stored set is namespaced per workspace, so two accounts sharing a
 *      browser never hide each other's cards;
 *   3. a NEW failed invite still surfaces after an older one was dismissed
 *      (the NUM-1117/1121 honesty invariant — we hide on explicit click only);
 *   4. ids the backend no longer returns are pruned, so the set stays bounded.
 *
 * Run against a prod server on a non-reserved port:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3277 \
 *     npx playwright test e2e/num1607-invite-dismiss-persist.spec.ts
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";
const DISMISS_KEY_PREFIX = "numi_meet_dismissed_invites_v1";

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

interface SessionUser {
  userId: string;
  workspaceId: string;
  workspaceName: string;
}

const ACME: SessionUser = {
  userId: "u-meet-1",
  workspaceId: "ws-meet-1",
  workspaceName: "Acme",
};

// A second account on the SAME browser profile — the cross-account bleed guard.
const ZAANDATA: SessionUser = {
  userId: "u-meet-2",
  workspaceId: "ws-meet-2",
  workspaceName: "Zaandata",
};

function authUser(u: SessionUser) {
  return {
    user_id: u.userId,
    name: "Meeting Owner",
    email: `${u.userId}@numi.test`,
    locale: "en",
    workspace_id: u.workspaceId,
    role: "owner",
    session_id: `sess-${u.userId}`,
    workspaces: [
      { id: u.workspaceId, name: u.workspaceName, role: "owner" },
    ],
    consentAttested: true,
    consentRequiredCopyVersion: "v1",
    productMode: "meeting",
  };
}

/** A terminal `failed` invite — exactly the red card Ron dismissed. */
function failedInvite(inviteId: string, title: string) {
  return {
    invite_id: inviteId,
    session_id: `sess-${inviteId}`,
    meeting_url: "https://meet.google.com/abc-defg-hij",
    platform: "google_meet",
    title,
    state: "failed",
    raw_status: null,
    error_reason: "The bot was never admitted from the lobby.",
    announce_posted: false,
    announce_method: null,
    status_stale: false,
    meeting_id: null,
    created_at: "2026-09-08T09:00:00Z",
    updated_at: "2026-09-08T09:05:00Z",
  };
}

/**
 * Boot an authenticated meeting session for `user`. `invites()` is read on every
 * poll so a spec can change what the backend returns between reloads.
 */
async function bootMeetingSession(
  page: Page,
  user: SessionUser,
  invites: () => unknown[],
  baseURL?: string,
) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: baseURL ?? "http://localhost:3000" },
  ]);
  await page.addInitScript(
    ({ rt, userId }) => {
      localStorage.setItem("cc_refresh_token", rt as string);
      // The 3-step welcome modal overlays the page and would swallow the click
      // on the card's dismiss X.
      localStorage.setItem(
        `numi_meet_onboarding_v1:${userId}`,
        JSON.stringify({
          welcomeSeen: true,
          viewedSummary: false,
          triedAction: false,
          checklistDismissed: true,
        }),
      );
    },
    { rt: REFRESH_TOKEN, userId: user.userId },
  );

  await page.route("**/auth/v2/refresh", (r) =>
    fulfillJson(r, 200, {
      access_token: ACCESS_TOKEN,
      refresh_token: REFRESH_TOKEN,
      token_type: "bearer",
    }),
  );
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, authUser(user)));
  // Same-origin API: only fulfill the XHR, let the document navigation through.
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, []);
  });
  await page.route("**/meetings/sample", (r) => fulfillJson(r, 200, {}));
  await page.route("**/meetings/invite", (r) => {
    if (r.request().method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, invites());
  });
}

/** The dismissed-invite ids this browser has stored for `workspaceId`. */
async function storedDismissed(
  page: Page,
  workspaceId: string,
): Promise<string[] | null> {
  return page.evaluate((key) => {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as string[]) : null;
  }, `${DISMISS_KEY_PREFIX}:${workspaceId}`);
}

function card(page: Page, title: string) {
  return page.getByText(title, { exact: true });
}

test("a dismissed failed-join card stays dismissed across a hard refresh", async ({
  page,
  baseURL,
}) => {
  // The backend keeps returning the terminal invite — it has no dismissed
  // column, and this fix deliberately did not add one.
  const rows = [failedInvite("inv-failed-1", "Numi <> Zaandata sync")];
  await bootMeetingSession(page, ACME, () => rows, baseURL);

  await page.goto("/meetings");
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect(card(page, "Numi <> Zaandata sync")).toBeVisible();

  // NUM-1587 AC3 guard: the honest fallback CTA lives on this exact card, and
  // dismissal must not be the thing that removes it from the product.
  await expect(
    page.getByRole("button", {
      name: "Record this meeting from your browser tab instead",
    }),
  ).toBeVisible();

  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(card(page, "Numi <> Zaandata sync")).toHaveCount(0);
  expect(await storedDismissed(page, ACME.workspaceId)).toEqual([
    "inv-failed-1",
  ]);

  // The reported bug: pre-fix, this reload brought the red card straight back.
  await page.reload();
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect(card(page, "Numi <> Zaandata sync")).toHaveCount(0);
});

test("a NEW failed invite still surfaces after an older one was dismissed", async ({
  page,
  baseURL,
}) => {
  const rows = [failedInvite("inv-failed-1", "Dismissed call")];
  await bootMeetingSession(page, ACME, () => rows, baseURL);

  await page.goto("/meetings");
  await expect(card(page, "Dismissed call")).toBeVisible();
  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(card(page, "Dismissed call")).toHaveCount(0);

  // A second join fails later. Suppressing it would be exactly the dishonesty
  // NUM-1117/1121 exists to prevent.
  rows.unshift(failedInvite("inv-failed-2", "Brand new failure"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect(card(page, "Brand new failure")).toBeVisible();
  await expect(card(page, "Dismissed call")).toHaveCount(0);
});

test("dismissals do not bleed across workspaces on a shared browser", async ({
  page,
  baseURL,
}) => {
  const rows = [failedInvite("inv-shared-1", "Shared browser call")];
  await bootMeetingSession(page, ACME, () => rows, baseURL);

  await page.goto("/meetings");
  await expect(card(page, "Shared browser call")).toBeVisible();
  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(card(page, "Shared browser call")).toHaveCount(0);

  // Same profile, same storage, different account. Re-route /auth/v2/me and
  // reload: the other workspace must not inherit Acme's hidden card.
  await page.unroute("**/auth/v2/me");
  await page.route("**/auth/v2/me", (r) => fulfillJson(r, 200, authUser(ZAANDATA)));
  await page.addInitScript(
    (userId) =>
      localStorage.setItem(
        `numi_meet_onboarding_v1:${userId}`,
        JSON.stringify({
          welcomeSeen: true,
          viewedSummary: false,
          triedAction: false,
          checklistDismissed: true,
        }),
      ),
    ZAANDATA.userId,
  );

  await page.reload();
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect(card(page, "Shared browser call")).toBeVisible();
  expect(await storedDismissed(page, ZAANDATA.workspaceId)).toBeNull();
  expect(await storedDismissed(page, ACME.workspaceId)).toEqual([
    "inv-shared-1",
  ]);
});

test("stored ids the backend no longer returns are pruned", async ({
  page,
  baseURL,
}) => {
  const rows = [failedInvite("inv-transient-1", "Old failed call")];
  await bootMeetingSession(page, ACME, () => rows, baseURL);

  await page.goto("/meetings");
  await expect(card(page, "Old failed call")).toBeVisible();
  await page.getByRole("button", { name: "Dismiss" }).click();
  expect(await storedDismissed(page, ACME.workspaceId)).toEqual([
    "inv-transient-1",
  ]);

  // The invite ages out of the list. Its id has nothing left to hide, so it
  // must not sit in localStorage forever.
  rows.length = 0;
  await page.reload();
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect
    .poll(() => storedDismissed(page, ACME.workspaceId))
    .toEqual([]);
});
