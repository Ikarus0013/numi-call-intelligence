"use client";

// NUM-1368 — "Chat": ask questions across your OWN meetings, every answer
// grounded in cited transcript spans. Contract-first against NUM-1366 (all
// API access lives in app/lib/chatApi.ts). Hard rules from the ticket:
//   - sources rendering IS the product: title + timestamp + quote, deep-link
//     into the meeting transcript position; zero sources renders the honest
//     "not grounded" note instead of pretending.
//   - no mock data ever: backend flag off -> honest "not enabled" state.
//   - scope truth in the empty state: Chat searches only your own meetings.

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import {
  ChatLines,
  Microphone,
  NavArrowRight,
  Plus,
  SendDiagonal,
  WarningTriangle,
} from "iconoir-react";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";
import {
  type ChatSource,
  type ConversationSummary,
  createConversation,
  getConversation,
  listConversations,
  streamChatMessage,
} from "@/app/lib/chatApi";

interface UiMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  /** undefined = still streaming; [] = complete but ungrounded (refusal). */
  sources?: ChatSource[];
  failed?: boolean;
}

type Surface = "loading" | "enabled" | "disabled" | "error";

function newId(): string {
  return typeof crypto !== "undefined" && crypto.randomUUID
    ? crypto.randomUUID()
    : `m-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function formatTs(seconds: number | null): string | null {
  if (seconds == null || !Number.isFinite(seconds)) return null;
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = (s % 60).toString().padStart(2, "0");
  return h > 0 ? `${h}:${m.toString().padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

export default function ChatPage() {
  const { token } = useAuth();
  const t = useTranslations("meetChat");

  const [surface, setSurface] = useState<Surface>("loading");
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [hasMeetings, setHasMeetings] = useState<boolean | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const bootstrap = useCallback(async () => {
    if (!token) return;
    setSurface("loading");
    const result = await listConversations(token);
    if (result.kind === "disabled") {
      setSurface("disabled");
      return;
    }
    if (result.kind === "error") {
      setSurface("error");
      return;
    }
    setConversations(result.conversations);
    setSurface("enabled");
  }, [token]);

  useEffect(() => {
    bootstrap();
  }, [bootstrap]);

  // "No meetings yet" empty state needs the meetings list; only relevant once
  // the surface is enabled. Failure here degrades to the generic empty state.
  useEffect(() => {
    if (!token || surface !== "enabled") return;
    apiFetch("/meetings", { token })
      .then((r) => (r.ok ? r.json() : null))
      .then((list) => {
        if (Array.isArray(list)) setHasMeetings(list.length > 0);
      })
      .catch(() => {});
  }, [token, surface]);

  // Abort any in-flight stream when leaving the page.
  useEffect(() => () => abortRef.current?.abort(), []);

  // Keep the newest message in view while streaming.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const openConversation = useCallback(
    async (conversationId: string) => {
      if (!token) return;
      abortRef.current?.abort();
      setActiveId(conversationId);
      setHistoryLoading(true);
      setMessages([]);
      try {
        const history = await getConversation(conversationId, token);
        setMessages(
          history.map((m) => ({
            id: newId(),
            role: m.role,
            content: m.content,
            sources: m.role === "assistant" ? (m.sources ?? []) : undefined,
          })),
        );
      } catch {
        setMessages([
          { id: newId(), role: "assistant", content: t("loadError"), sources: [], failed: true },
        ]);
      } finally {
        setHistoryLoading(false);
        inputRef.current?.focus();
      }
    },
    [token, t],
  );

  const startNewChat = useCallback(() => {
    abortRef.current?.abort();
    setActiveId(null);
    setMessages([]);
    setInput("");
    inputRef.current?.focus();
  }, []);

  const send = useCallback(
    async (raw: string) => {
      const content = raw.trim();
      if (!content || !token || sending) return;
      setSending(true);
      setInput("");

      const userMsg: UiMessage = { id: newId(), role: "user", content };
      const assistantId = newId();
      setMessages((prev) => [
        ...prev,
        userMsg,
        { id: assistantId, role: "assistant", content: "" },
      ]);

      const controller = new AbortController();
      abortRef.current = controller;

      try {
        let conversationId = activeId;
        if (!conversationId) {
          conversationId = await createConversation(token);
          setActiveId(conversationId);
        }
        await streamChatMessage({
          conversationId,
          content,
          token,
          signal: controller.signal,
          callbacks: {
            onToken: (delta) =>
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantId ? { ...m, content: m.content + delta } : m,
                ),
              ),
            onFinal: (sources) =>
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantId ? { ...m, sources } : m)),
              ),
          },
        });
        // First message of a fresh conversation: reflect it in the history list.
        if (!activeId) {
          const refreshed = await listConversations(token);
          if (refreshed.kind === "ok") setConversations(refreshed.conversations);
        }
      } catch {
        if (!controller.signal.aborted) {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? { ...m, content: m.content || t("sendError"), sources: [], failed: true }
                : m,
            ),
          );
        }
      } finally {
        setSending(false);
        inputRef.current?.focus();
      }
    },
    [token, sending, activeId, t],
  );

  function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send(input);
    }
  }

  // ---------------------------------------------------------------- surfaces

  if (surface === "loading") {
    return (
      <div className="mx-auto max-w-5xl px-2 py-4 text-sm text-gray-400">Loading…</div>
    );
  }

  if (surface === "disabled") {
    return (
      <div className="mx-auto max-w-2xl px-6 py-16">
        <div
          data-testid="chat-disabled"
          className="rounded-xl border border-dashed border-gray-300 bg-paper px-8 py-14 text-center"
        >
          <ChatLines width={28} height={28} className="mx-auto text-gray-300" />
          <p className="mt-3 text-sm font-medium text-gray-700">{t("disabledTitle")}</p>
          <p className="mx-auto mt-1.5 max-w-md text-sm text-gray-500">{t("disabledBody")}</p>
        </div>
      </div>
    );
  }

  if (surface === "error") {
    return (
      <div className="mx-auto max-w-2xl px-6 py-16">
        <div className="rounded-xl border border-red-200 bg-red-50 px-8 py-10 text-center">
          <WarningTriangle width={24} height={24} className="mx-auto text-red-500" />
          <p className="mt-3 text-sm text-gray-900">{t("loadError")}</p>
          <button
            type="button"
            onClick={bootstrap}
            className="mt-4 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
          >
            {t("retry")}
          </button>
        </div>
      </div>
    );
  }

  const showIntro = messages.length === 0 && !historyLoading;

  return (
    <div className="mx-auto flex h-full max-w-5xl gap-4">
      {/* Conversation history */}
      <aside className="hidden w-56 shrink-0 flex-col md:flex">
        <button
          type="button"
          onClick={startNewChat}
          className="inline-flex items-center justify-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white transition-opacity hover:opacity-90"
        >
          <Plus width={15} height={15} />
          {t("newChat")}
        </button>
        <p className="mb-1.5 mt-4 px-1 text-[11px] font-medium uppercase tracking-wide text-gray-400">
          {t("historyTitle")}
        </p>
        <div className="flex-1 space-y-px overflow-y-auto" data-testid="chat-history">
          {conversations.length === 0 ? (
            <p className="px-1 text-xs text-gray-400">{t("historyEmpty")}</p>
          ) : (
            conversations.map((c) => (
              <button
                key={c.conversation_id}
                type="button"
                onClick={() => openConversation(c.conversation_id)}
                className={`block w-full truncate rounded-md px-2.5 py-1.5 text-left text-[13px] transition-colors ${
                  c.conversation_id === activeId
                    ? "bg-surface font-medium text-ink"
                    : "text-gray-500 hover:bg-surface/70 hover:text-gray-800"
                }`}
              >
                {c.title || t("untitled")}
              </button>
            ))
          )}
        </div>
      </aside>

      {/* Conversation */}
      <section className="flex min-w-0 flex-1 flex-col rounded-xl border border-gray-200/70 bg-paper">
        <div
          ref={scrollRef}
          className="flex-1 overflow-y-auto px-5 py-5"
          aria-live="polite"
          data-testid="chat-messages"
        >
          {historyLoading ? (
            <p className="text-sm text-gray-400">Loading…</p>
          ) : showIntro ? (
            hasMeetings === false ? (
              <EmptyNoMeetings t={t} />
            ) : (
              <EmptyIntro t={t} onSuggestion={(q) => send(q)} />
            )
          ) : (
            <div className="space-y-4">
              {messages.map((m) => (
                <MessageRow key={m.id} message={m} streaming={sending} t={t} />
              ))}
            </div>
          )}
        </div>

        {/* Composer */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
          className="border-t border-gray-200/70 p-3"
        >
          <div className="flex items-end gap-2 rounded-lg border border-gray-200/70 bg-white px-3 py-2 focus-within:border-bronze-deep">
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              rows={1}
              aria-label={t("inputLabel")}
              placeholder={t("inputPlaceholder")}
              className="max-h-32 min-h-[24px] flex-1 resize-none bg-transparent text-sm text-gray-900 placeholder:text-gray-400 focus:outline-none"
              style={{ height: "auto" }}
              onInput={(e) => {
                const el = e.currentTarget;
                el.style.height = "auto";
                el.style.height = `${Math.min(el.scrollHeight, 128)}px`;
              }}
            />
            <button
              type="submit"
              disabled={!input.trim() || sending}
              aria-label={t("send")}
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-bronze-deep text-white transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {sending ? (
                <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent" />
              ) : (
                <SendDiagonal width={15} height={15} />
              )}
            </button>
          </div>
          <p className="mt-1.5 px-1 text-[11px] text-gray-400">{t("scopeNote")}</p>
        </form>
      </section>
    </div>
  );
}

type Translator = ReturnType<typeof useTranslations<"meetChat">>;

function EmptyIntro({
  t,
  onSuggestion,
}: {
  t: Translator;
  onSuggestion: (q: string) => void;
}) {
  const suggestions = [t("suggestion1"), t("suggestion2"), t("suggestion3")];
  return (
    <div className="flex h-full flex-col items-center justify-center text-center" data-testid="chat-empty">
      <ChatLines width={28} height={28} className="text-gray-300" />
      <p className="mt-3 text-sm font-medium text-gray-700">{t("emptyTitle")}</p>
      <p className="mx-auto mt-1.5 max-w-sm text-sm text-gray-500">{t("emptyBody")}</p>
      <p className="mt-1.5 text-xs text-gray-400">{t("scopeNote")}</p>
      <div className="mt-5 flex flex-col gap-2">
        {suggestions.map((q) => (
          <button
            key={q}
            type="button"
            onClick={() => onSuggestion(q)}
            className="rounded-lg border border-gray-200/70 bg-white px-3.5 py-2 text-sm text-gray-600 transition-colors hover:border-bronze-deep/40 hover:text-bronze-deep"
          >
            {q}
          </button>
        ))}
      </div>
    </div>
  );
}

function EmptyNoMeetings({ t }: { t: Translator }) {
  return (
    <div className="flex h-full flex-col items-center justify-center text-center" data-testid="chat-no-meetings">
      <Microphone width={28} height={28} className="text-gray-300" />
      <p className="mt-3 text-sm font-medium text-gray-700">{t("noMeetingsTitle")}</p>
      <p className="mx-auto mt-1.5 max-w-sm text-sm text-gray-500">{t("noMeetingsBody")}</p>
      <p className="mt-1.5 text-xs text-gray-400">{t("scopeNote")}</p>
      <Link
        href="/meetings"
        className="mt-4 inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
      >
        <Microphone width={15} height={15} />
        {t("noMeetingsCta")}
      </Link>
    </div>
  );
}

function MessageRow({
  message,
  streaming,
  t,
}: {
  message: UiMessage;
  streaming: boolean;
  t: Translator;
}) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <div className="max-w-[80%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-bronze-deep px-4 py-2.5 text-sm leading-relaxed text-white">
          {message.content}
        </div>
      </div>
    );
  }

  const pending = message.sources === undefined;
  return (
    <div className="flex justify-start">
      <div className="max-w-[85%]">
        <div
          className={`whitespace-pre-wrap rounded-2xl rounded-bl-sm border px-4 py-2.5 text-sm leading-relaxed ${
            message.failed
              ? "border-red-200 bg-red-50 text-gray-900"
              : "border-gray-200/70 bg-white text-gray-800"
          }`}
        >
          {message.content || (
            <span className="text-gray-400">{pending ? t("thinking") : ""}</span>
          )}
          {pending && streaming && message.content && (
            <span className="ml-0.5 inline-block h-3.5 w-[7px] animate-pulse rounded-sm bg-bronze align-middle" />
          )}
        </div>
        {message.sources !== undefined && !message.failed && (
          <SourcesBlock sources={message.sources} t={t} />
        )}
      </div>
    </div>
  );
}

// The grounding block under each completed answer. Zero sources is a first-
// class honest state, never hidden: this answer cites nothing in the user's
// meetings, and the UI says so.
function SourcesBlock({ sources, t }: { sources: ChatSource[]; t: Translator }) {
  if (sources.length === 0) {
    return (
      <p
        data-testid="chat-no-sources"
        className="mt-1.5 flex items-start gap-1.5 px-1 text-[11px] text-amber-700"
      >
        <WarningTriangle width={12} height={12} className="mt-px shrink-0" />
        {t("noSourcesNote")}
      </p>
    );
  }
  return (
    <div className="mt-2 space-y-1.5" data-testid="chat-sources">
      <p className="px-1 text-[11px] font-medium uppercase tracking-wide text-gray-400">
        {t("sourcesLabel")}
      </p>
      {sources.map((s, i) => {
        const ts = formatTs(s.ts_start);
        const href = `/meetings/${s.meeting_id}${
          s.ts_start != null ? `?t=${Math.floor(s.ts_start)}` : ""
        }`;
        return (
          <Link
            key={`${s.meeting_id}-${i}`}
            href={href}
            className="group block rounded-lg border border-gray-200/70 bg-surface/60 px-3 py-2 transition-colors hover:border-bronze-deep/40"
          >
            <span className="flex items-center gap-1.5 text-xs font-medium text-gray-700 group-hover:text-bronze-deep">
              <span className="truncate">{s.title || "Meeting"}</span>
              {ts && (
                <span className="shrink-0 font-mono text-[11px] text-gray-400">{ts}</span>
              )}
              <NavArrowRight
                width={12}
                height={12}
                className="ml-auto shrink-0 text-gray-300 group-hover:text-bronze-deep"
              />
            </span>
            {s.quote && (
              <span className="mt-1 block border-l-2 border-bronze/40 pl-2 text-xs italic leading-relaxed text-gray-500">
                {s.quote}
              </span>
            )}
          </Link>
        );
      })}
    </div>
  );
}
