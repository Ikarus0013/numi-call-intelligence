"use client";

// NUM-1368 — Chat API client, contract-first against the NUM-1366 backend
// ticket. Every endpoint the Chat surface talks to lives in this one file so
// contract refinements from the Founding Engineer land as a one-file change
// (assumptions posted as a comment on NUM-1366).
//
// Pinned contract (NUM-1366 day-1 comment, 2026-08-05):
//   POST /chat/conversations                -> 201 { conversation_id }
//   GET  /chat/conversations               -> conversation list (user-scoped)
//   GET  /chat/conversations/{id}          -> message history
//   POST /chat/conversations/{id}/messages { content } -> text/event-stream:
//     event: token  data: { delta }
//     event: done   data: { message_id, sources: [{ meeting_id, title,
//                           ts_start, ts_end, quote }], grounded }  (terminal)
//     event: error  data: { code, message }                         (terminal)
//   ts_start/ts_end are seconds (float) from meeting start, same unit as
//   transcript segment.start/end.
//
// CHAT_ENABLED=false leaves the /chat/* router unmounted -> 404 on every
// route. 404 is the ONLY disabled signal; 401/403 are auth/scope failures
// and surface through normal error handling.

import { apiFetch } from "@/app/lib/api";

export interface ChatSource {
  meeting_id: string;
  title: string | null;
  ts_start: number | null;
  ts_end: number | null;
  quote: string;
}

export interface ChatHistoryMessage {
  role: "user" | "assistant";
  content: string;
  sources?: ChatSource[];
}

export interface ConversationSummary {
  conversation_id: string;
  title?: string | null;
  created_at?: string | null;
}

export type ListConversationsResult =
  | { kind: "ok"; conversations: ConversationSummary[] }
  | { kind: "disabled" }
  | { kind: "error"; status: number | null };

// CHAT_ENABLED=false -> router not mounted -> 404 (per pinned contract).
// 403 must NOT land here: it is an auth/scope failure, and mapping it to
// "disabled" would show a stale-session user a false "Chat is disabled".
const DISABLED_STATUS = 404;

function asArray(body: unknown, key: string): unknown[] {
  if (Array.isArray(body)) return body;
  if (body && typeof body === "object") {
    const inner = (body as Record<string, unknown>)[key];
    if (Array.isArray(inner)) return inner;
  }
  return [];
}

function toSource(raw: unknown): ChatSource | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.meeting_id !== "string") return null;
  return {
    meeting_id: r.meeting_id,
    title: typeof r.title === "string" ? r.title : null,
    ts_start: typeof r.ts_start === "number" ? r.ts_start : null,
    ts_end: typeof r.ts_end === "number" ? r.ts_end : null,
    quote: typeof r.quote === "string" ? r.quote : "",
  };
}

export function parseSources(raw: unknown): ChatSource[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(toSource).filter((s): s is ChatSource => s !== null);
}

export async function listConversations(
  token: string,
): Promise<ListConversationsResult> {
  let res: Response;
  try {
    res = await apiFetch("/chat/conversations", { token });
  } catch {
    return { kind: "error", status: null };
  }
  if (res.status === DISABLED_STATUS) return { kind: "disabled" };
  if (!res.ok) return { kind: "error", status: res.status };
  const body = await res.json().catch(() => []);
  const conversations = asArray(body, "conversations")
    .map((c): ConversationSummary | null => {
      if (!c || typeof c !== "object") return null;
      const r = c as Record<string, unknown>;
      const id =
        typeof r.conversation_id === "string"
          ? r.conversation_id
          : typeof r.id === "string"
            ? r.id
            : null;
      if (!id) return null;
      return {
        conversation_id: id,
        title: typeof r.title === "string" ? r.title : null,
        created_at: typeof r.created_at === "string" ? r.created_at : null,
      };
    })
    .filter((c): c is ConversationSummary => c !== null);
  return { kind: "ok", conversations };
}

export async function createConversation(token: string): Promise<string> {
  const res = await apiFetch("/chat/conversations", {
    method: "POST",
    token,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  if (!res.ok) throw new Error(`create failed (${res.status})`);
  const body = await res.json();
  const id = body?.conversation_id ?? body?.id;
  if (typeof id !== "string") throw new Error("create returned no id");
  return id;
}

export async function getConversation(
  conversationId: string,
  token: string,
): Promise<ChatHistoryMessage[]> {
  const res = await apiFetch(`/chat/conversations/${conversationId}`, { token });
  if (!res.ok) throw new Error(`history failed (${res.status})`);
  const body = await res.json().catch(() => ({}));
  return asArray(body, "messages")
    .map((m) => {
      if (!m || typeof m !== "object") return null;
      const r = m as Record<string, unknown>;
      const role = r.role === "user" ? "user" : "assistant";
      const content = typeof r.content === "string" ? r.content : "";
      if (!content && role !== "assistant") return null;
      return { role, content, sources: parseSources(r.sources) } as ChatHistoryMessage;
    })
    .filter((m): m is ChatHistoryMessage => m !== null);
}

export interface StreamCallbacks {
  onToken: (delta: string) => void;
  /** Fires exactly once, when the answer is complete. Empty `sources` means
   *  the answer is not grounded in any transcript passage. */
  onFinal: (sources: ChatSource[]) => void;
}

interface StreamState {
  finished: boolean;
  sources: ChatSource[];
  finalContent?: string;
}

// One SSE event: named event + `data:` lines joined. Tolerant mapping so
// minor contract drift (delta vs token vs text) does not break the stream.
function handleEvent(
  eventName: string,
  data: string,
  cb: StreamCallbacks,
  state: StreamState,
) {
  if (!data || data === "[DONE]") return;
  let obj: unknown;
  try {
    obj = JSON.parse(data);
  } catch {
    return;
  }
  if (!obj || typeof obj !== "object") return;
  const r = obj as Record<string, unknown>;
  // Pinned contract: `event: error` data is { code, message } and is terminal.
  if (eventName === "error") {
    const msg =
      typeof r.message === "string" && r.message
        ? r.message
        : typeof r.code === "string"
          ? r.code
          : "stream error";
    throw new Error(msg);
  }
  if (typeof r.error === "string") throw new Error(r.error);
  if (Array.isArray(r.sources)) {
    state.sources = parseSources(r.sources);
    // A final event may also carry the full text; tokens already streamed, so
    // only use it if nothing streamed (non-token backends).
    if (typeof r.content === "string" && r.content && !state.finished) {
      state.finalContent = r.content;
    }
    state.finished = true;
    return;
  }
  const delta = r.delta ?? r.token ?? r.text;
  if (typeof delta === "string" && delta) cb.onToken(delta);
}

/**
 * Send a message and stream the answer. Falls back to a plain JSON body if the
 * backend answers without `text/event-stream` (early contract iterations).
 */
export async function streamChatMessage(opts: {
  conversationId: string;
  content: string;
  token: string;
  signal: AbortSignal;
  callbacks: StreamCallbacks;
}): Promise<void> {
  const { conversationId, content, token, signal, callbacks } = opts;
  const res = await apiFetch(`/chat/conversations/${conversationId}/messages`, {
    method: "POST",
    token,
    signal,
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ content }),
  });
  if (!res.ok) throw new Error(`send failed (${res.status})`);

  const contentType = res.headers.get("content-type") ?? "";
  if (!contentType.includes("text/event-stream")) {
    const body = await res.json();
    const text = body?.content ?? body?.answer ?? body?.message ?? "";
    if (typeof text === "string" && text) callbacks.onToken(text);
    callbacks.onFinal(parseSources(body?.sources));
    return;
  }

  function parseFrame(rawEvent: string): [string, string] {
    const lines = rawEvent.split("\n");
    const eventName =
      lines
        .find((l) => l.startsWith("event:"))
        ?.slice(6)
        .trim() ?? "";
    const data = lines
      .filter((l) => l.startsWith("data:"))
      .map((l) => l.slice(5).trimStart())
      .join("\n");
    return [eventName, data];
  }

  if (!res.body) throw new Error("empty stream");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  const state: StreamState = { finished: false, sources: [] };
  let buffer = "";
  let streamedAny = false;

  const wrapped: StreamCallbacks = {
    onToken: (d) => {
      streamedAny = true;
      callbacks.onToken(d);
    },
    onFinal: callbacks.onFinal,
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const rawEvent = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const [eventName, data] = parseFrame(rawEvent);
      handleEvent(eventName, data, wrapped, state);
    }
  }
  // Trailing event without a final \n\n (lenient servers).
  if (buffer.trim()) {
    const [eventName, data] = parseFrame(buffer);
    handleEvent(eventName, data, wrapped, state);
  }
  if (!streamedAny && state.finalContent) callbacks.onToken(state.finalContent);
  callbacks.onFinal(state.sources);
}
