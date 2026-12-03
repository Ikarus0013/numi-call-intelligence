/**
 * NUM-1592 — crash-safe tab-recorder recovery, exercised in a real browser.
 *
 * Why this spec exists: the unit tests for `recordingStore` / `recordingUpload`
 * run against `fake-indexeddb`, which starts EMPTY on every run. They were all
 * green while the shipped build was dead on arrival for any profile that
 * already held a `numi-recordings` database without the expected object stores
 * (2026-09-07 QA failure). Nothing covered the page wiring in
 * (meet)/meetings/page.tsx against a real IndexedDB, so nothing could catch it.
 *
 * These specs drive the actual meetings page in Chromium with real IndexedDB:
 *   1. the broken-database shape self-repairs, shows no scan-error banner, and
 *      a recording written afterwards survives a reload into the prompt;
 *   2. "Upload now" retries a transient failure and purges the local copy only
 *      after the server confirms a 2xx with a meeting_id.
 *
 * The recorder itself (getDisplayMedia + MediaRecorder) still needs a human;
 * everything after "audio is on disk" is covered here.
 *
 * Run against a prod server on a non-reserved port:
 *   PLAYWRIGHT_BASE_URL=http://localhost:3277 \
 *     npx playwright test e2e/num1592-recording-recovery.spec.ts
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const REFRESH_TOKEN = "refresh-jwt.stub.value";
const ACCESS_TOKEN = "access-jwt.stub.value";
const DB_NAME = "numi-recordings";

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

async function bootMeetingSession(page: Page, baseURL?: string) {
  await page.context().addCookies([
    {
      name: "NEXT_LOCALE",
      value: "en",
      url: baseURL ?? "http://localhost:3000",
    },
  ]);
  await page.addInitScript((rt) => {
    localStorage.setItem("cc_refresh_token", rt as string);
    // Mark the 3-step welcome as seen: its modal overlays the whole page on a
    // first run and would swallow clicks on the recovery prompt.
    localStorage.setItem(
      "numi_meet_onboarding_v1:u-meet-1",
      JSON.stringify({
        welcomeSeen: true,
        viewedSummary: false,
        triedAction: false,
        checklistDismissed: true,
      }),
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
  // Same-origin API: only fulfill the XHR, let the document navigation through.
  await page.route("**/meetings", (r) => {
    const req = r.request();
    if (req.resourceType() === "document") return r.fallback();
    if (req.method() !== "GET") return r.fallback();
    return fulfillJson(r, 200, []);
  });
}

/**
 * Land on a same-origin page that does NOT touch the recording store, so the
 * seeding below runs to completion before the meetings page opens the database.
 */
async function openOriginWithoutStore(page: Page) {
  await page.goto("/login");
  await expect(page).toHaveURL(/\/login/);
}

/**
 * Reproduce the exact profile state that broke QA: a `numi-recordings`
 * database at version 1 with ZERO object stores. Pre-repair code opened at a
 * hardcoded version 1, never fired `onupgradeneeded`, and every transaction
 * threw NotFoundError forever.
 */
async function seedBrokenDatabase(page: Page) {
  await page.evaluate(async (dbName) => {
    await new Promise<void>((resolve) => {
      const del = indexedDB.deleteDatabase(dbName);
      del.onsuccess = () => resolve();
      del.onerror = () => resolve();
      del.onblocked = () => resolve();
    });
    await new Promise<void>((resolve, reject) => {
      const req = indexedDB.open(dbName, 1);
      // Deliberately create nothing: this is the broken shape.
      req.onupgradeneeded = () => {};
      req.onsuccess = () => {
        req.result.close();
        resolve();
      };
      req.onerror = () => reject(req.error);
    });
  }, DB_NAME);
}

/**
 * Write one unfinished recording (metadata row + a single chunk) straight into
 * whatever schema the app left behind, the way an interrupted capture does.
 * Opened version-less so it meets the database at its own version.
 */
async function seedUnfinishedRecording(
  page: Page,
  rec: { id: string; title: string; bytes: number },
) {
  await page.evaluate(
    async ({ dbName, id, title, bytes }) => {
      const db = await new Promise<IDBDatabase>((resolve, reject) => {
        const req = indexedDB.open(dbName);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      const now = Date.now();
      await new Promise<void>((resolve, reject) => {
        const tx = db.transaction(["recordings", "chunks"], "readwrite");
        tx.objectStore("recordings").put({
          id,
          title,
          mime: "audio/webm",
          createdAt: now,
          updatedAt: now,
          durationSec: 42,
          size: bytes,
          chunkCount: 1,
          status: "stopped",
          silent: false,
          attestedAt: null,
          consentCopyVersion: null,
        });
        tx.objectStore("chunks").put({
          recordingId: id,
          seq: 0,
          blob: new Blob([new Uint8Array(bytes).fill(7)], {
            type: "audio/webm",
          }),
        });
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
        tx.onabort = () => reject(tx.error);
      });
      db.close();
    },
    { dbName: DB_NAME, ...rec },
  );
}

/**
 * The schema as it exists on disk right now. The whole QA failure was this
 * coming back empty forever, so assert on it directly rather than letting a
 * later helper throw NotFoundError.
 */
async function schemaShape(
  page: Page,
): Promise<{ stores: string[]; byRecordingIndex: boolean }> {
  return page.evaluate(async (dbName) => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const req = indexedDB.open(dbName);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    const stores = Array.from(db.objectStoreNames);
    let byRecordingIndex = false;
    if (stores.includes("chunks")) {
      const tx = db.transaction("chunks", "readonly");
      byRecordingIndex = tx
        .objectStore("chunks")
        .indexNames.contains("by_recording");
      tx.abort();
    }
    db.close();
    return { stores, byRecordingIndex };
  }, DB_NAME);
}

/** How many recording rows are still on this device. */
async function countStoredRecordings(page: Page): Promise<number> {
  return page.evaluate(async (dbName) => {
    const db = await new Promise<IDBDatabase>((resolve, reject) => {
      const req = indexedDB.open(dbName);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    const n = await new Promise<number>((resolve, reject) => {
      const req = db
        .transaction("recordings", "readonly")
        .objectStore("recordings")
        .count();
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    db.close();
    return n;
  }, DB_NAME);
}

const SCAN_ERROR = "Couldn't check this device for unsent recordings";

test("a broken recordings database repairs itself and still recovers a take", async ({
  page,
  baseURL,
}) => {
  await bootMeetingSession(page, baseURL);
  await openOriginWithoutStore(page);
  await seedBrokenDatabase(page);

  // Load the surface that owns recovery. Pre-fix this rejected every call into
  // a swallowed catch: no banner, no prompt, page looked perfectly clean.
  await page.goto("/meetings");
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await expect(page.getByText(SCAN_ERROR)).toHaveCount(0);

  // The discriminating assertion: merely opening the page must have repaired
  // the schema in place. Against the unfixed build this stays empty forever,
  // which is why Ron's take had nowhere to land and the page looked clean.
  const shape = await schemaShape(page);
  expect(shape.stores).toContain("recordings");
  expect(shape.stores).toContain("chunks");
  expect(shape.byRecordingIndex).toBe(true);

  // An interrupted capture written after the repair now has somewhere to land.
  await seedUnfinishedRecording(page, {
    id: "rec-repaired-1",
    title: "Interview with Lisa",
    bytes: 2048,
  });

  // …and must survive the reload that used to destroy it.
  await page.reload();
  await expect(
    page.getByText("You have an unsent recording"),
  ).toBeVisible();
  await expect(page.getByText("Interview with Lisa")).toBeVisible();
  await expect(page.getByText(SCAN_ERROR)).toHaveCount(0);
});

test("Upload now retries a transient failure and purges only after a confirmed 2xx", async ({
  page,
  baseURL,
}) => {
  await bootMeetingSession(page, baseURL);
  await openOriginWithoutStore(page);
  await seedBrokenDatabase(page);

  // Repair the schema through the app, then park an unfinished take on it.
  await page.goto("/meetings");
  await expect(page.getByRole("heading", { name: "Meetings" })).toBeVisible();
  await seedUnfinishedRecording(page, {
    id: "rec-retry-1",
    title: "Discovery call",
    bytes: 4096,
  });

  // First POST fails transiently (503), the second confirms receipt. The local
  // copy must survive the failure and disappear only after the 202.
  let attempts = 0;
  await page.route("**/meetings/upload**", async (r) => {
    if (r.request().method() !== "POST") return r.fallback();
    attempts += 1;
    if (attempts === 1) {
      return fulfillJson(r, 503, { detail: "upstream busy" });
    }
    return fulfillJson(r, 202, { meeting_id: "m-recovered-1" });
  });

  await page.reload();
  await expect(page.getByText("Discovery call")).toBeVisible();
  expect(await countStoredRecordings(page)).toBe(1);

  await page.getByRole("button", { name: "Upload now" }).click();

  // Bounded backoff is 2s before the second attempt; allow room for it.
  await expect(page.getByText("Discovery call")).toHaveCount(0, {
    timeout: 20_000,
  });
  expect(attempts).toBeGreaterThanOrEqual(2);
  expect(await countStoredRecordings(page)).toBe(0);
});
