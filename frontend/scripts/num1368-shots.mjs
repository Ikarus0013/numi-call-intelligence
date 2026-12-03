// NUM-1368 — Playwright screenshot harness for the Chat surface.
// Prod build served locally with NEXT_PUBLIC_API_URL="" and every backend
// call answered by page.route mocks (webapp PRs get no Vercel preview; the
// screenshots below are the review evidence attached to the ticket).
// Run: node scripts/num1368-shots.mjs <baseURL> <outDir>

import { chromium } from "@playwright/test";

const BASE = process.argv[2] ?? "http://localhost:3187";
const OUT = process.argv[3] ?? "/tmp/num1368-shots";

const USER = {
  user_id: "u1",
  name: "Ruben Visser",
  email: "ruben@zaandata.example",
  workspace_id: "w1",
  role: "member",
  session_id: "s1",
  workspaces: [{ id: "w1", name: "zaandata-pilot", role: "member" }],
  consentAttested: true,
  productMode: "meeting",
};

const MEETINGS = [
  {
    meeting_id: "m1",
    title: "Zaandata weekly pipeline review",
    status: "done",
    language: "en",
    created_at: "2026-08-04T09:30:00Z",
    has_summary: true,
    is_sample: false,
  },
  {
    meeting_id: "m2",
    title: "Data platform onboarding call",
    status: "done",
    language: "nl",
    created_at: "2026-08-03T14:00:00Z",
    has_summary: true,
    is_sample: false,
  },
];

const MEETING_DETAIL = {
  meeting_id: "m1",
  title: "Zaandata weekly pipeline review",
  status: "done",
  language: "en",
  language_confidence: 0.97,
  uploaded_by: "ruben@zaandata.example",
  created_at: "2026-08-04T09:30:00Z",
  error_reason: null,
  segments: [
    { start: 0, end: 41, speaker: "Speaker 1", text: "Good morning everyone, let's run through the pipeline. Two renewals are up this month and I want a clear owner for each." },
    { start: 41, end: 96, speaker: "Speaker 2", text: "The Rotterdam logistics deal moved to legal review on Friday. Their counsel wants the data processing annex before they sign anything." },
    { start: 96, end: 131, speaker: "Speaker 1", text: "Fine, send them the standard annex today. What about the tldv migration question that came up last week?" },
    { start: 131, end: 178, speaker: "Speaker 3", text: "We agreed to run the pilot on the EU box first. If the transcription quality holds for Dutch calls, we roll it out to the whole team in September." },
    { start: 178, end: 214, speaker: "Speaker 2", text: "I will own the pilot checklist and report back next Tuesday with the quality numbers." },
    { start: 214, end: 240, speaker: "Speaker 1", text: "Good. Last thing: pricing for the thousand-seat scenario goes to the board on Thursday." },
  ],
  summary: {
    summary: "Weekly pipeline review covering two renewals, the Rotterdam logistics deal now in legal review, and the decision to pilot the meeting assistant on the EU box before a September rollout.",
    key_topics: ["Renewals", "Rotterdam deal", "EU box pilot"],
    action_items: [
      { text: "Send the standard data processing annex to Rotterdam counsel", owner_speaker: "Speaker 2" },
      { text: "Own the pilot checklist and report quality numbers on Tuesday", owner_speaker: "Speaker 2" },
    ],
    decisions: [{ text: "Run the pilot on the EU box before rolling out to the whole team in September." }],
  },
  speakers: [
    { label: "Speaker 1", name: null, turns: 3 },
    { label: "Speaker 2", name: null, turns: 2 },
    { label: "Speaker 3", name: null, turns: 1 },
  ],
};

const CONVERSATIONS = [
  { conversation_id: "c1", title: "Pilot rollout decision", created_at: "2026-08-05T08:10:00Z" },
  { conversation_id: "c2", title: "Rotterdam deal status", created_at: "2026-08-04T16:40:00Z" },
];

const SOURCES = [
  {
    meeting_id: "m1",
    title: "Zaandata weekly pipeline review",
    ts_start: 131,
    ts_end: 178,
    quote: "We agreed to run the pilot on the EU box first. If the transcription quality holds for Dutch calls, we roll it out to the whole team in September.",
  },
  {
    meeting_id: "m1",
    title: "Zaandata weekly pipeline review",
    ts_start: 178,
    ts_end: 214,
    quote: "I will own the pilot checklist and report back next Tuesday with the quality numbers.",
  },
];

const ANSWER =
  "You decided to run the pilot on the EU box first. If transcription quality holds for Dutch calls, the rollout to the whole team happens in September. Speaker 2 owns the pilot checklist and reports the quality numbers next Tuesday.";

function sse(events) {
  return events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
}

function tokenEvents(text) {
  const words = text.split(" ");
  const events = [];
  for (let i = 0; i < words.length; i += 4) {
    events.push({ delta: (i === 0 ? "" : " ") + words.slice(i, i + 4).join(" ") });
  }
  return events;
}

async function newPage(browser, { conversations, meetings, sources, disabled } = {}) {
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    baseURL: BASE,
  });
  await ctx.addCookies([
    { name: "NEXT_LOCALE", value: "en", url: BASE },
  ]);
  const page = await ctx.newPage();

  await page.route("**/auth/v2/refresh", (r) =>
    r.fulfill({ json: { access_token: "test-access", refresh_token: "test-refresh" } }),
  );
  await page.route("**/auth/v2/me", (r) => r.fulfill({ json: USER }));
  await page.route("**/meetings-config", (r) => r.fulfill({ json: {} }));
  await page.route("**/meetings/sample", (r) => r.fulfill({ json: { ok: true } }));
  // API base is "" (same origin), so /meetings{,/m1} is BOTH the HTML page and
  // the API path. Only mock fetch/xhr; let document navigations through.
  await page.route("**/meetings", (r) =>
    r.request().resourceType() === "document"
      ? r.fallback()
      : r.fulfill({ json: meetings ?? MEETINGS }),
  );
  await page.route("**/meetings/m1", (r) =>
    r.request().resourceType() === "document"
      ? r.fallback()
      : r.fulfill({ json: MEETING_DETAIL }),
  );

  if (disabled) {
    await page.route("**/chat/conversations", (r) =>
      r.fulfill({ status: 404, json: { detail: "Not found" } }),
    );
  } else {
    await page.route("**/chat/conversations", (r) => {
      if (r.request().method() === "POST") {
        r.fulfill({ json: { conversation_id: "c-new" } });
      } else {
        r.fulfill({ json: conversations ?? CONVERSATIONS });
      }
    });
    await page.route("**/chat/conversations/*/messages", (r) =>
      r.fulfill({
        contentType: "text/event-stream",
        body: sse([...tokenEvents(ANSWER), { sources: sources ?? SOURCES }]),
      }),
    );
    await page.route("**/chat/conversations/c1", (r) =>
      r.fulfill({
        json: {
          messages: [
            { role: "user", content: "What did we decide about the pilot rollout?" },
            { role: "assistant", content: ANSWER, sources: SOURCES },
          ],
        },
      }),
    );
  }

  await page.addInitScript(() => {
    localStorage.setItem("cc_refresh_token", "test-refresh");
  });
  return { ctx, page };
}

const shots = [];
async function shoot(page, name) {
  const path = `${OUT}/${name}.png`;
  await page.screenshot({ path, fullPage: false });
  shots.push(path);
}

const browser = await chromium.launch();

// 1. Conversation with streamed answer + cited sources (the product).
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meet/chat");
  await page.getByTestId("chat-empty").waitFor();
  await page.getByLabel("Message").fill("What did we decide about the pilot rollout?");
  await page.keyboard.press("Enter");
  await page.getByTestId("chat-sources").waitFor();
  await page.waitForTimeout(300);
  await shoot(page, "01-chat-conversation-sources");
  await ctx.close();
}

// 2. Empty state: no conversations yet, scope copy + suggestions.
{
  const { ctx, page } = await newPage(browser, { conversations: [] });
  await page.goto("/meet/chat");
  await page.getByTestId("chat-empty").waitFor();
  await page.waitForTimeout(200);
  await shoot(page, "02-chat-empty-scope-copy");
  await ctx.close();
}

// 3. No meetings yet.
{
  const { ctx, page } = await newPage(browser, { conversations: [], meetings: [] });
  await page.goto("/meet/chat");
  await page.getByTestId("chat-no-meetings").waitFor();
  await shoot(page, "03-chat-no-meetings");
  await ctx.close();
}

// 4. Flag off: honest disabled state.
{
  const { ctx, page } = await newPage(browser, { disabled: true });
  await page.goto("/meet/chat");
  await page.getByTestId("chat-disabled").waitFor();
  await shoot(page, "04-chat-disabled");
  await ctx.close();
}

// 5. Ungrounded answer: refusal note instead of sources.
{
  const { ctx, page } = await newPage(browser, { conversations: [], sources: [] });
  await page.goto("/meet/chat");
  await page.getByTestId("chat-empty").waitFor();
  await page.getByLabel("Message").fill("What is our Q4 revenue target?");
  await page.keyboard.press("Enter");
  await page.getByTestId("chat-no-sources").waitFor();
  await shoot(page, "05-chat-refusal-no-sources");
  await ctx.close();
}

// 6. Source deep-link target: transcript position highlighted via ?t=.
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meetings/m1?t=131");
  await page.getByTestId("transcript-segment").first().waitFor();
  await page.waitForTimeout(900);
  await shoot(page, "06-transcript-deeplink-highlight");
  await ctx.close();
}

// 7. Loading history from the conversation list.
{
  const { ctx, page } = await newPage(browser);
  await page.goto("/meet/chat");
  await page.getByTestId("chat-empty").waitFor();
  await page.getByRole("button", { name: "Pilot rollout decision" }).click();
  await page.getByTestId("chat-sources").waitFor();
  await shoot(page, "07-chat-history-conversation");
  await ctx.close();
}

await browser.close();
console.log(JSON.stringify(shots, null, 2));
