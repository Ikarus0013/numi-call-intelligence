// NUM-1363 (NUM-1290 C5) — Playwright screenshot harness for the meeting
// sharing UI + private/shared/workspace badges.
//
// Webapp PRs get no Vercel preview, so these screenshots are the review
// evidence attached to the ticket. Prod build served locally with
// NEXT_PUBLIC_API_URL="" (same-origin API, so /meetings is BOTH an HTML page
// and an API path — fetch/xhr is mocked, document navigations fall through).
//
// The backend is mocked by a STATEFUL fake of the C3 sharing API (NUM-1361),
// not a frozen fixture: a share POSTs, the panel re-reads GET /shares, and the
// badge recomputes from what the fake actually stored. So the share-flow shots
// below prove the wiring round-trips, not just that the markup renders. The
// fake mirrors the real contract, including the two things that matter for
// confidentiality:
//   * a non-owner's list omits someone else's private meeting (C2), and
//   * a non-owner is never sent `shared_group_count` (it stays 0).
//
// Run: node scripts/num1363-sharing-shots.mjs <baseURL> <outDir>

import { chromium } from "@playwright/test";

const BASE = process.argv[2] ?? "http://localhost:3263";
const OUT = process.argv[3] ?? "/tmp/num1363-shots";

const OWNER = {
  user_id: "u-owner",
  name: "Ruben Visser",
  email: "ruben@zaandata.example",
  workspace_id: "w1",
  role: "member",
  session_id: "s1",
  workspaces: [{ id: "w1", name: "zaandata-pilot", role: "member" }],
  consentAttested: true,
  productMode: "meeting",
};

const TEAMMATE = { ...OWNER, user_id: "u-mate", name: "Femke de Vries", email: "femke@zaandata.example" };

const CANDIDATES = [
  { user_id: "u-owner", name: "Ruben Visser", email: "ruben@zaandata.example" },
  { user_id: "u-mate", name: "Femke de Vries", email: "femke@zaandata.example" },
  { user_id: "u-three", name: "Pieter Jansen", email: "pieter@zaandata.example" },
];

const SEGMENTS = [
  { start: 0, end: 38, speaker: "Speaker 1", text: "Before we start — this one covers the compensation review, so I would rather it did not sit open for the whole workspace." },
  { start: 38, end: 91, speaker: "Speaker 2", text: "Understood. The Rotterdam renewal is the other item; their counsel wants the data processing annex before they sign." },
  { start: 91, end: 140, speaker: "Speaker 1", text: "Send the standard annex today. I will share this recording with the leadership group only." },
];

const SUMMARY = {
  summary:
    "Review of the compensation cycle and the Rotterdam renewal. The recording is kept owner-only and shared to the leadership group rather than the whole workspace.",
  key_topics: ["Compensation review", "Rotterdam renewal", "Access"],
  action_items: [
    { text: "Send the standard data processing annex to Rotterdam counsel", owner_speaker: "Speaker 2" },
  ],
  decisions: [{ text: "Share the recording with the leadership group only, not the whole workspace." }],
};

/**
 * A stateful fake of the meeting + sharing surface for one logged-in user.
 *
 * `viewerId` is who is calling. Everything the real backend derives per-caller
 * — ACL filtering, `is_owner`, the withheld share count — is derived here the
 * same way, from the same stored state.
 */
function makeBackend(viewerId, { groups: seedGroups, shares: seedShares, visibility } = {}) {
  const state = {
    groups: seedGroups ?? [
      { id: "g-lead", name: "Leadership", created_by_user_id: "u-owner", created_at: "2026-07-02T10:00:00Z", members: [{ user_id: "u-owner", name: "Ruben Visser", email: "ruben@zaandata.example" }, { user_id: "u-mate", name: "Femke de Vries", email: "femke@zaandata.example" }] },
      { id: "g-deal", name: "Rotterdam deal team", created_by_user_id: "u-owner", created_at: "2026-07-09T10:00:00Z", members: [{ user_id: "u-three", name: "Pieter Jansen", email: "pieter@zaandata.example" }] },
    ],
    // meetingId -> [groupId]
    shares: seedShares ?? { "m-private": [], "m-shared": ["g-lead"], "m-workspace": [] },
    visibility: visibility ?? { "m-private": "private", "m-shared": "private", "m-workspace": "workspace" },
  };

  const meetings = [
    { meeting_id: "m-private", title: "Compensation review — leadership only", owner: "u-owner", language: "en", created_at: "2026-08-04T09:30:00Z" },
    { meeting_id: "m-shared", title: "Rotterdam renewal — legal review", owner: "u-owner", language: "nl", created_at: "2026-08-03T14:00:00Z" },
    { meeting_id: "m-workspace", title: "Monday all-hands", owner: "u-mate", language: "en", created_at: "2026-08-02T08:00:00Z" },
  ];

  const groupIdsFor = (userId) =>
    state.groups.filter((g) => g.members.some((m) => m.user_id === userId)).map((g) => g.id);

  /** The real C2 read predicate: owner OR workspace-visible OR shared to a group I'm in. */
  const canRead = (m, userId) => {
    if (state.visibility[m.meeting_id] === "workspace") return true;
    if (m.owner === userId) return true;
    const mine = groupIdsFor(userId);
    return (state.shares[m.meeting_id] ?? []).some((gid) => mine.includes(gid));
  };

  const row = (m, userId) => {
    const isOwner = m.owner === userId;
    return {
      meeting_id: m.meeting_id,
      title: m.title,
      status: "done",
      language: m.language,
      created_at: m.created_at,
      has_summary: true,
      is_sample: false,
      visibility: state.visibility[m.meeting_id],
      is_owner: isOwner,
      // Owner-only, exactly like the backend: a non-owner is never told how
      // many groups someone else's meeting is shared to.
      shared_group_count: isOwner ? (state.shares[m.meeting_id] ?? []).length : 0,
    };
  };

  const detail = (id, userId) => {
    const m = meetings.find((x) => x.meeting_id === id);
    if (!m || !canRead(m, userId)) return null;
    return {
      meeting_id: m.meeting_id,
      title: m.title,
      status: "done",
      language: m.language,
      language_confidence: 0.97,
      uploaded_by: m.owner === "u-owner" ? "ruben@zaandata.example" : "femke@zaandata.example",
      created_at: m.created_at,
      error_reason: null,
      segments: SEGMENTS,
      summary: SUMMARY,
      is_sample: false,
      speakers: [
        { label: "Speaker 1", name: null, turns: 2 },
        { label: "Speaker 2", name: null, turns: 1 },
      ],
      action_items: [],
      decisions: [],
      visibility: state.visibility[m.meeting_id],
      is_owner: m.owner === userId,
    };
  };

  return { state, meetings, canRead, row, detail, viewerId };
}

/**
 * Wire one page to a fake backend.
 *
 * `failShares` forces GET /shares to 500 so the honest error + retry state can
 * be captured (no mock fallbacks: a failed load must never render as an empty,
 * reassuring picker).
 */
async function newPage(browser, { viewer = OWNER, backendOpts, failShares = false } = {}) {
  const be = makeBackend(viewer.user_id, backendOpts);
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, baseURL: BASE });
  await ctx.addCookies([{ name: "NEXT_LOCALE", value: "en", url: BASE }]);
  const page = await ctx.newPage();

  await page.addInitScript((userId) => {
    localStorage.setItem("cc_refresh_token", "test-refresh");
    // Pre-dismiss the first-run onboarding (useMeetOnboarding, localStorage
    // keyed by user id) — its welcome modal otherwise covers the meeting list
    // and the checklist pushes the rows off-screen.
    localStorage.setItem(
      `numi_meet_onboarding_v1:${userId}`,
      JSON.stringify({ welcomeSeen: true, checklistDismissed: true, viewedSummary: true, triedAction: true }),
    );
  }, viewer.user_id);

  // One dispatcher: route by pathname + method so no two globs can overlap.
  await page.route("**/*", async (route) => {
    const req = route.request();
    // Mock ONLY the API. Document navigations, JS chunks, CSS and fonts must
    // fall through to the real Next server — intercepting them serves JSON in
    // place of the app bundle and nothing renders at all.
    const kind = req.resourceType();
    if (kind !== "fetch" && kind !== "xhr") return route.fallback();
    const url = new URL(req.url());
    const p = url.pathname;
    const method = req.method();
    const json = (body, status = 200) => route.fulfill({ status, json: body });

    if (p === "/auth/v2/refresh") return json({ access_token: "test-access", refresh_token: "test-refresh" });
    if (p === "/auth/v2/me") return json(viewer);
    if (p === "/meetings-config") return json({});
    if (p === "/meeting-api-tokens") return json([]);
    if (p === "/meetings/sample" && method === "POST") return json({ ok: true });
    if (p === "/meetings/local-recorder/heartbeat" || p === "/meetings/local-recorder/end") return json({ ok: true });
    if (p === "/meetings/invite" || p.startsWith("/meetings/invite")) return json([]);
    if (p === "/meeting-share-candidates") return json(CANDIDATES);

    if (p === "/meetings" && method === "GET") {
      return json(be.meetings.filter((m) => be.canRead(m, be.viewerId)).map((m) => be.row(m, be.viewerId)));
    }

    if (p === "/meeting-groups") {
      if (method === "GET") return json(be.state.groups);
      if (method === "POST") {
        const body = JSON.parse(req.postData() ?? "{}");
        const g = { id: `g-${be.state.groups.length + 1}`, name: body.name, created_by_user_id: be.viewerId, created_at: "2026-08-05T10:00:00Z", members: [] };
        be.state.groups.push(g);
        return json(g, 201);
      }
    }

    let m = p.match(/^\/meeting-groups\/([^/]+)\/members$/);
    if (m && method === "POST") {
      const body = JSON.parse(req.postData() ?? "{}");
      const g = be.state.groups.find((x) => x.id === m[1]);
      const cand = CANDIDATES.find((c) => c.user_id === body.user_id);
      if (g && cand && !g.members.some((x) => x.user_id === cand.user_id)) g.members.push(cand);
      return json(g, 201);
    }

    // Owner-only share list. 403 for a non-owner, mirroring the real guard.
    m = p.match(/^\/meetings\/([^/]+)\/shares$/);
    if (m) {
      const meeting = be.meetings.find((x) => x.meeting_id === m[1]);
      if (!meeting || meeting.owner !== be.viewerId) return json({ detail: "Only the meeting owner may change its sharing or visibility." }, 403);
      if (failShares) return json({ detail: "boom" }, 500);
      if (method === "GET") {
        return json((be.state.shares[m[1]] ?? []).map((gid) => ({ group_id: gid, group_name: be.state.groups.find((g) => g.id === gid)?.name ?? null, created_at: "2026-08-05T09:00:00Z" })));
      }
      if (method === "POST") {
        const body = JSON.parse(req.postData() ?? "{}");
        const list = (be.state.shares[m[1]] ??= []);
        if (!list.includes(body.group_id)) list.push(body.group_id);
        return json({ meeting_id: m[1], group_id: body.group_id, shared: true }, 201);
      }
    }

    m = p.match(/^\/meetings\/([^/]+)\/shares\/([^/]+)$/);
    if (m && method === "DELETE") {
      be.state.shares[m[1]] = (be.state.shares[m[1]] ?? []).filter((g) => g !== m[2]);
      return route.fulfill({ status: 204, body: "" });
    }

    m = p.match(/^\/meetings\/([^/]+)\/visibility$/);
    if (m && method === "PUT") {
      const body = JSON.parse(req.postData() ?? "{}");
      be.state.visibility[m[1]] = body.visibility;
      return json({ meeting_id: m[1], visibility: body.visibility });
    }

    m = p.match(/^\/meetings\/([^/]+)$/);
    if (m && method === "GET") {
      const d = be.detail(m[1], be.viewerId);
      return d ? json(d) : json({ detail: "Meeting not found" }, 404);
    }

    return json({});
  });

  return { ctx, page, be };
}

const shots = [];
async function shoot(page, name) {
  const path = `${OUT}/${name}.png`;
  await page.screenshot({ path, fullPage: false });
  shots.push(path);
  console.log("  shot:", path);
}

const browser = await chromium.launch();

// 1. Index as the OWNER: all three badge states side by side.
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meetings");
  await page.getByText("Compensation review — leadership only").waitFor();
  await page.getByTitle("Only you can open this recording.").first().waitFor();
  await page.waitForTimeout(250);
  await shoot(page, "01-index-owner-badges-private-shared-workspace");
  await ctx.close();
}

// 2. Index as a NON-OWNER teammate: the owner's private meeting is absent.
//    Femke is in the Leadership group, so she sees the shared one (badge
//    "Shared", with no share count) plus the workspace-visible all-hands.
{
  const { ctx, page } = await newPage(browser, { viewer: TEAMMATE });
  await page.goto("/meetings");
  await page.getByText("Rotterdam renewal — legal review").waitFor();
  const privateVisible = await page.getByText("Compensation review — leadership only").count();
  if (privateVisible !== 0) throw new Error("FAIL: a non-owner can see the owner's private meeting");
  await page.waitForTimeout(250);
  await shoot(page, "02-index-nonowner-private-meeting-omitted");
  await ctx.close();
}

// 3. Detail as the OWNER of a still-private meeting: the share control, with
//    both groups unshared and the workspace toggle off.
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meetings/m-private");
  await page.getByRole("heading", { name: "Who can see this" }).waitFor();
  await page.getByText("Leadership", { exact: true }).waitFor();
  await page.waitForTimeout(250);
  await page.getByRole("heading", { name: "Who can see this" }).scrollIntoViewIfNeeded();
  await shoot(page, "03-detail-owner-share-panel-private");
  await ctx.close();
}

// 4. The share round-trip: click Leadership -> POST /shares -> panel re-reads
//    GET /shares -> row checked and the header badge becomes "Shared · 1 group".
{
  const { ctx, page, be } = await newPage(browser);
  await page.goto("/meetings/m-private");
  await page.getByText("Leadership", { exact: true }).waitFor();
  await page.getByRole("button", { name: /Leadership/ }).click();
  await page.getByText("Shared · 1 group").waitFor();
  if (!be.state.shares["m-private"].includes("g-lead")) {
    throw new Error("FAIL: the share never reached the backend");
  }
  await page.getByRole("heading", { name: "Who can see this" }).scrollIntoViewIfNeeded();
  await page.waitForTimeout(250);
  await shoot(page, "04-detail-owner-shared-to-group");
  await ctx.close();
}

// 5. The whole-workspace grant: toggle on -> PUT /visibility -> badge flips to
//    "Workspace" and the panel says group shares are overridden for now.
{
  const { ctx, page, be } = await newPage(browser);
  await page.goto("/meetings/m-private");
  await page.getByRole("switch", { name: "Share with the whole workspace" }).waitFor();
  await page.getByRole("switch", { name: "Share with the whole workspace" }).click();
  await page.getByText("The whole workspace can already see this recording.", { exact: false }).waitFor();
  if (be.state.visibility["m-private"] !== "workspace") {
    throw new Error("FAIL: the visibility change never reached the backend");
  }
  await page.getByRole("heading", { name: "Who can see this" }).scrollIntoViewIfNeeded();
  await page.waitForTimeout(250);
  await shoot(page, "05-detail-owner-workspace-toggle-on");
  await ctx.close();
}

// 6. Creating a group with its members (the picker would dead-end without the
//    roster read — a group with no members grants nobody access).
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meetings/m-private");
  await page.getByRole("button", { name: "New group" }).click();
  await page.getByPlaceholder("e.g. Sales leadership").fill("Compensation committee");
  await page.getByText("Pieter Jansen").waitFor();
  await page.getByRole("checkbox").nth(1).check();
  await page.getByRole("heading", { name: "Who can see this" }).scrollIntoViewIfNeeded();
  await page.waitForTimeout(250);
  await shoot(page, "06-detail-owner-create-group-member-picker");
  await ctx.close();
}

// 7. Detail as a NON-OWNER who may read it: badge says "Shared", and there is
//    no share control at all (every sharing route would 403 for them).
{
  const { ctx, page } = await newPage(browser, { viewer: TEAMMATE });
  await page.goto("/meetings/m-shared");
  await page.getByText("Rotterdam renewal — legal review").first().waitFor();
  await page.getByTitle("Shared with a group.").first().waitFor();
  if ((await page.getByRole("heading", { name: "Who can see this" }).count()) !== 0) {
    throw new Error("FAIL: a non-owner was offered the share control");
  }
  await page.waitForTimeout(250);
  await shoot(page, "07-detail-nonowner-no-share-control");
  await ctx.close();
}

// 8. Failed share load: an honest error + retry, never an empty picker that
//    would read as "you have no groups" (no mock fallbacks).
{
  const { ctx, page } = await newPage(browser, { failShares: true });
  await page.goto("/meetings/m-private");
  await page.getByText(/Could not load sharing for this meeting/).waitFor();
  await page.getByRole("heading", { name: "Who can see this" }).scrollIntoViewIfNeeded();
  await page.waitForTimeout(250);
  await shoot(page, "08-detail-owner-share-load-error-retry");
  await ctx.close();
}

await browser.close();
console.log(`\n${shots.length} screenshots written to ${OUT}`);
