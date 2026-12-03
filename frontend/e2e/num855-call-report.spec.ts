/**
 * NUM-855 — V3 call report: click-to-evidence, audit expander, histogram,
 * refusal state.
 *
 * Backend fully mocked via page.route(). The payloads are NOT hand-written:
 * they are generated from the planted-flaw fixture corpus + the real
 * tribunal eval records by
 *   backend/scripts/seed_v3_fixture_corpus.py --export-e2e
 * so these specs assert the UI against the same data shape the read API
 * serves (NUM-862 D1–D7). Regenerate the fixtures when the corpus or the
 * tribunal records change.
 *
 * The page document and the call-detail API share the URL /calls/{id}
 * (NEXT_PUBLIC_API_URL="" in e2e), so route handlers must let
 * resourceType "document" fall through.
 */

import { test, expect, type Page, type Route } from "@playwright/test";
import scoredCall from "./fixtures/num855/call-scored.json";
import refusedCall from "./fixtures/num855/call-refused.json";
import scoreContext from "./fixtures/num855/score-context.json";

const REFRESH_TOKEN = "refresh-jwt.stub.value";
const USER = {
  user_id: "u-1",
  name: "Jonas K.",
  email: "jonas@numi-e2e.test",
  workspace_id: "ws-1",
  role: "manager",
  session_id: "s-1",
  workspaces: [{ id: "ws-1", name: "Acme Sales", role: "manager" }],
};

const SCORED_ID = scoredCall.call_id;
const REFUSED_ID = refusedCall.call_id;

type FlatEvent = {
  event_id: string;
  verbatim_quote: string;
  timestamp_seconds: number;
  type: string;
};
const flatEvents: FlatEvent[] = scoredCall.event_timeline.flat;
const eventById = new Map(flatEvents.map((e) => [e.event_id, e]));

async function fulfillJson(route: Route, status: number, body: unknown) {
  await route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

const BASE_URL = process.env.PLAYWRIGHT_BASE_URL ?? "http://localhost:3000";

async function seedSession(page: Page) {
  await page.context().addCookies([
    { name: "NEXT_LOCALE", value: "en", url: BASE_URL },
  ]);
  await page.route("**/auth/v2/refresh", async (route) => {
    await fulfillJson(route, 200, {
      access_token: "access.stub",
      refresh_token: REFRESH_TOKEN,
    });
  });
  await page.route("**/auth/v2/me", async (route) => {
    await fulfillJson(route, 200, USER);
  });
  await page.goto("/");
  await page.evaluate(
    (rt) => localStorage.setItem("cc_refresh_token", rt),
    REFRESH_TOKEN,
  );
}

async function mockCallApis(page: Page) {
  await page.route(`**/calls/${SCORED_ID}`, async (route) => {
    if (route.request().resourceType() === "document") return route.fallback();
    await fulfillJson(route, 200, scoredCall);
  });
  await page.route(`**/calls/${SCORED_ID}/score-context`, async (route) => {
    await fulfillJson(route, 200, scoreContext);
  });
  await page.route(`**/calls/${REFUSED_ID}`, async (route) => {
    if (route.request().resourceType() === "document") return route.fallback();
    await fulfillJson(route, 200, refusedCall);
  });
}

test.describe("NUM-855 — V3 call report", () => {
  test.beforeEach(async ({ page }) => {
    await seedSession(page);
    await mockCallApis(page);
  });

  test("every evidence chip on the report resolves to its highlighted quote (no dead citations)", async ({
    page,
  }) => {
    await page.goto(`/calls/${SCORED_ID}`);
    await expect(page.getByTestId("v3-report")).toBeVisible();

    // The ONE coaching point keeps its citations as always-on chips. In
    // Direction C the audit trail reveals each criterion's citation as an
    // inline quote block on expand (covered by the audit-expander test), not
    // as a persistent chip, so only the coaching-point ids must be attached.
    const citedIds = new Set<string>(
      scoredCall.coaching.coaching_point.cited_event_ids,
    );
    for (const id of Array.from(citedIds)) {
      await expect
        .soft(page.locator(`[data-evidence-chip="${id}"]`).first())
        .toBeAttached();
    }

    // Clicking each distinct chip highlights the exact verbatim quote in
    // the transcript pane and stamps the deep-link hash.
    const chips = page.locator("[data-evidence-chip]");
    const count = await chips.count();
    expect(count).toBeGreaterThan(0);
    const seen = new Set<string>();
    for (let i = 0; i < count; i++) {
      const chip = chips.nth(i);
      const eventId = await chip.getAttribute("data-evidence-chip");
      if (!eventId || seen.has(eventId)) continue;
      seen.add(eventId);
      const event = eventById.get(eventId);
      expect(event, `chip cites unknown event ${eventId}`).toBeTruthy();
      await chip.scrollIntoViewIfNeeded();
      await chip.click();
      const mark = page.getByTestId("transcript-pane").locator("mark");
      await expect(mark).toBeVisible();
      await expect(mark).toHaveText(event!.verbatim_quote);
      expect(page.url()).toContain(`#e=${encodeURIComponent(eventId)}`);
    }
  });

  test("audit expander renders the real ledger chain for a criterion", async ({
    page,
  }) => {
    await page.goto(`/calls/${SCORED_ID}`);
    await expect(page.getByTestId("tribunal-section")).toBeVisible();

    // Pick a ledger entry the critic actually downgraded — the fixture is
    // a real tribunal record, so the chain must render verbatim.
    const entry = scoredCall.coaching.score_audit_ledger.entries.find(
      (e: { critic: { verdict: string } | null }) =>
        e.critic && e.critic.verdict !== "confirm",
    );
    expect(entry, "fixture has no critic downgrade").toBeTruthy();

    const row = page
      .getByTestId("tribunal-row")
      .filter({ hasText: entry.rubric_anchor.slice(0, 40) });
    // A downgrade row may be the one pre-expanded on load; only click to open
    // it when it is currently collapsed.
    const toggle = row.locator("button[aria-expanded]").first();
    if ((await toggle.getAttribute("aria-expanded")) !== "true") {
      await toggle.click();
    }

    const expander = row.getByTestId("audit-expander");
    await expect(expander).toBeVisible();
    await expect(expander).toContainText(entry.rater.rationale.slice(0, 60));
    // Direction C surfaces the downgrade as a dedicated badge (localized
    // "Heruntergestuft von X auf Y") rather than the raw verdict token, so
    // assert on the badge's presence, not locale-specific copy.
    await expect(expander.getByTestId("downgrade-badge")).toBeVisible();
    await expect(expander).toContainText(
      entry.critic.counter_evidence.slice(0, 60),
    );
  });

  test("a critic downgrade row is pre-expanded with its downgrade badge", async ({
    page,
  }) => {
    await page.goto(`/calls/${SCORED_ID}`);
    await expect(page.getByTestId("tribunal-section")).toBeVisible();
    const downgraded = scoredCall.coaching.score_audit_ledger.entries.filter(
      (e: { critic: { verdict: string } | null }) =>
        e.critic && e.critic.verdict !== "confirm",
    );
    expect(downgraded.length).toBeGreaterThan(0);
    // One downgrade row is pre-expanded (no click), so its badge is visible.
    await expect(page.getByTestId("downgrade-badge").first()).toBeVisible();
  });

  test("histogram and calibration labels are wired to score-context", async ({
    page,
  }) => {
    await page.goto(`/calls/${SCORED_ID}`);
    const histogram = page.getByTestId("score-histogram");
    await expect(histogram).toBeVisible();
    // 10 fixed bins (each bar carries the hover tooltip), own bin marked.
    await expect(histogram.locator("[title]")).toHaveCount(10);
    await expect(page.getByTestId("histogram-own-bin")).toBeAttached();
    // Calibrating badge: backend-owned flag + n, never re-derived.
    const badge = page.getByTestId("uncertainty-badge");
    await expect(badge).toContainText(`CALIBRATING · n=${scoreContext.n}`);
    if (scoreContext.calibrating_message) {
      await expect(badge).toContainText(scoreContext.calibrating_message);
    }
    // Percentile caption (non-null in fixture): ×100 rounded.
    const pct = Math.round((scoreContext.percentile as number) * 100);
    await expect(page.getByTestId("score-block")).toContainText(
      `Percentile ${pct}`,
    );
  });

  test("ONE coaching point renders as apex with mono/sans honesty split", async ({
    page,
  }) => {
    await page.goto(`/calls/${SCORED_ID}`);
    const card = page.getByTestId("coaching-point");
    await expect(card).toBeVisible();
    await expect(card).toContainText(
      scoredCall.coaching.coaching_point.title,
    );
    // The suggested line is engine-authored: must NOT be mono.
    const suggestion = page.getByTestId("should-have-said");
    await expect(suggestion).toBeVisible();
    const fontFamily = await suggestion.evaluate(
      (el) => getComputedStyle(el).fontFamily,
    );
    expect(fontFamily.toLowerCase()).not.toContain("mono");
    // Exactly one apex card.
    await expect(page.getByTestId("coaching-point")).toHaveCount(1);
  });

  test("refused call renders the RefusalCard and no score anywhere", async ({
    page,
  }) => {
    await page.goto(`/calls/${REFUSED_ID}`);
    const card = page.getByTestId("refusal-card");
    await expect(card).toBeVisible();
    await expect(card).toContainText("Not scored");
    await expect(card).toContainText(
      "This call did not meet the bar for judgment.",
    );
    // No score surface on refused calls — anywhere.
    await expect(page.getByTestId("overall-score")).toHaveCount(0);
    await expect(page.getByTestId("score-histogram")).toHaveCount(0);
    await expect(page.getByTestId("tribunal-section")).toHaveCount(0);
    await expect(page.getByTestId("coaching-point")).toHaveCount(0);
    // Trust strip still renders, and no alarm styling on the card.
    await expect(page.getByTestId("trust-strip")).toBeVisible();
  });

  test("#e= deep link highlights on load; Esc dismisses", async ({ page }) => {
    const flawEventId = "fp01_obj1";
    const quote = eventById.get(flawEventId)!.verbatim_quote;
    await page.goto(`/calls/${SCORED_ID}#e=${flawEventId}`);
    const mark = page.getByTestId("transcript-pane").locator("mark");
    await expect(mark).toBeVisible();
    await expect(mark).toHaveText(quote);
    await page.keyboard.press("Escape");
    await expect(mark).toHaveCount(0);
    expect(page.url()).not.toContain("#e=");
  });

  test("#item= deep link opens that rubric row's audit expander", async ({
    page,
  }) => {
    const entry = scoredCall.coaching.score_audit_ledger.entries[0];
    await page.goto(`/calls/${SCORED_ID}#item=${entry.item_id}`);
    await expect(page.getByTestId("tribunal-section")).toBeVisible();
    const expander = page.locator(`#audit-${entry.item_id}`);
    await expect(expander).toBeVisible();
  });
});
