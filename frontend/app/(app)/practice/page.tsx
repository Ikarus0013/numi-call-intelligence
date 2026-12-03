"use client";

import { useState, useEffect, useRef, KeyboardEvent } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Sparks, SendDiagonal } from "iconoir-react";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { Skeleton } from "@/components/ui/Skeleton";
import { InsightsChatBubble, type SourceCall } from "@/components/ui/InsightsChatBubble";

interface PracticeSessionRow {
  id: string;
  persona_role: string | null;
  persona_industry: string | null;
  difficulty: string | null;
  status: string;
  overall_score: number | null;
  created_at: string | null;
}

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: SourceCall[];
}

const MANAGER_QUESTIONS = [
  "Welche Calls hatten Preiseinwände?",
  "Welcher Rep behandelt Einwände am besten?",
  "Was sind die häufigsten Gründe, warum Prospects nicht konvertieren?",
  "Wie entwickelt sich der Discovery-Score im Team?",
];

const REP_QUESTIONS = [
  "Welche meiner Calls hatten Preiseinwände?",
  "Was sind meine häufigsten Schwachstellen?",
  "Wie entwickelt sich mein Discovery-Score?",
  "Welche meiner Calls haben am besten abgeschnitten?",
];

function difficultyLabel(d: string | null, t: (k: string) => string): string {
  if (d === "easy") return t("easy");
  if (d === "medium") return t("medium");
  if (d === "hard") return t("hard");
  return d ?? "—";
}

function difficultyColor(d: string | null): string {
  if (d === "easy") return "text-score-green";
  if (d === "medium") return "text-score-amber";
  if (d === "hard") return "text-score-red";
  return "text-gray-400";
}

function scoreColorClass(score: number): string {
  if (score >= 75) return "bg-score-green/20 text-score-green";
  if (score >= 50) return "bg-score-amber/20 text-score-amber";
  return "bg-score-red/20 text-score-red";
}

export default function PracticePage() {
  const { token, isManager } = useAuth();
  const t = useTranslations("practice");
  const tStatus = useTranslations("status");
  const [tab, setTab] = useState<"sessions" | "insights">("sessions");
  const suggestedQuestions = isManager ? MANAGER_QUESTIONS : REP_QUESTIONS;

  function localizeStatus(s: string): string {
    const known = ["completed", "pending", "processing", "done", "error"];
    if (known.includes(s)) {
      try {
        return tStatus(s);
      } catch {
        return s;
      }
    }
    return s;
  }

  // Sessions state
  const [sessions, setSessions] = useState<PracticeSessionRow[]>([]);
  const [loading, setLoading] = useState(true);

  // Insights chat state
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const apiUrl = process.env.NEXT_PUBLIC_API_URL;
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    fetch(`${apiUrl}/practice/sessions`, { headers })
      .then(async (r) => {
        if (!r.ok) throw new Error("fetch failed");
        const data = await r.json();
        setSessions(data.sessions ?? []);
      })
      .catch(() => setSessions([]))
      .finally(() => setLoading(false));
  }, [token]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  async function submitQuestion(question: string) {
    const trimmed = question.trim();
    if (!trimmed || sending) return;

    const userMsg: ChatMessage = {
      id: crypto.randomUUID(),
      role: "user",
      content: trimmed,
    };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setSending(true);

    try {
      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/insights/query`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ question: trimmed }),
      });
      if (!res.ok) throw new Error("query failed");
      const data = await res.json();
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: data.answer,
          sources: data.sources ?? [],
        },
      ]);
    } catch {
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: t("insightsError"),
          sources: [],
        },
      ]);
    } finally {
      setSending(false);
    }
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitQuestion(input);
    }
  }

  return (
    <div className="animate-fade-in flex flex-col h-full">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div className="flex items-center gap-1 bg-gray-100 rounded-lg p-1">
          <button
            onClick={() => setTab("sessions")}
            className={`px-3 py-1.5 rounded-md text-[13px] transition-colors ${
              tab === "sessions"
                ? "bg-white shadow-sm text-gray-900 font-medium"
                : "text-gray-500 hover:text-gray-700"
            }`}
          >
            {t("sessions")}
          </button>
          <button
            onClick={() => setTab("insights")}
            className={`flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] transition-colors ${
              tab === "insights"
                ? "bg-white shadow-sm text-gray-900 font-medium"
                : "text-gray-500 hover:text-gray-700"
            }`}
          >
            <Sparks width={13} height={13} />
            {t("insights")}
          </button>
        </div>
        {tab === "sessions" && (
          <Link
            href="/practice/new"
            className="text-sm bg-blue-500 hover:bg-blue-600 text-white px-4 py-2 rounded transition-colors"
          >
            {t("startNewSession")}
          </Link>
        )}
      </div>

      {/* Sessions tab */}
      {tab === "sessions" && (
        <BentoGrid>
          <BentoCard colSpan={12}>
            {loading ? (
              <div className="space-y-3">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-10 w-full" />
                ))}
              </div>
            ) : sessions.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-16 gap-3">
                <div className="text-gray-400 text-sm">
                  {t("emptyState")}
                </div>
                <Link
                  href="/practice/new"
                  className="text-sm text-blue-500 hover:text-blue-600 transition-colors"
                >
                  {t("startFirstSession")}
                </Link>
              </div>
            ) : (
              <div>
                <div className="grid grid-cols-5 gap-4 px-3 pb-2 border-b border-gray-100 text-xs text-gray-400 font-semibold uppercase tracking-wider">
                  <div>{t("date")}</div>
                  <div>{t("persona")}</div>
                  <div>{t("difficulty")}</div>
                  <div>{t("score")}</div>
                  <div>{t("status")}</div>
                </div>
                {sessions.map((s) => (
                  <Link
                    key={s.id}
                    href={`/practice/${s.id}`}
                    className="grid grid-cols-5 gap-4 px-3 py-3 hover:bg-gray-50 rounded transition-colors text-sm"
                  >
                    <div className="text-gray-500 font-mono text-xs">
                      {s.created_at
                        ? new Date(s.created_at).toLocaleDateString("de-DE", {
                            day: "2-digit",
                            month: "2-digit",
                            year: "numeric",
                          })
                        : "—"}
                    </div>
                    <div className="text-gray-700">
                      {[s.persona_role, s.persona_industry].filter(Boolean).join(", ") || "—"}
                    </div>
                    <div className={`font-mono text-xs font-semibold ${difficultyColor(s.difficulty)}`}>
                      {difficultyLabel(s.difficulty, t)}
                    </div>
                    <div>
                      {s.overall_score != null ? (
                        <span
                          className={`font-mono text-xs font-semibold px-2 py-0.5 rounded ${scoreColorClass(s.overall_score)}`}
                        >
                          {s.overall_score}
                        </span>
                      ) : (
                        <span className="text-gray-400 text-xs">—</span>
                      )}
                    </div>
                    <div>
                      <span
                        className={`text-xs font-mono px-1.5 py-0.5 rounded ${
                          s.status === "completed"
                            ? "bg-score-green/20 text-score-green"
                            : "bg-score-amber/20 text-score-amber"
                        }`}
                      >
                        {localizeStatus(s.status)}
                      </span>
                    </div>
                  </Link>
                ))}
              </div>
            )}
          </BentoCard>
        </BentoGrid>
      )}

      {/* Insights chat tab */}
      {tab === "insights" && (
        <div className="flex flex-col flex-1 min-h-0 bg-white border border-gray-200 rounded-xl overflow-hidden">
          {/* Message list */}
          <div
            ref={scrollRef}
            className="flex-1 overflow-y-auto px-5 py-5 space-y-4 min-h-0"
            style={{ maxHeight: "calc(100vh - 280px)" }}
          >
            {messages.length === 0 ? (
              <div className="flex flex-col items-center justify-center h-full gap-6 py-12">
                <div className="flex flex-col items-center gap-2">
                  <div className="w-9 h-9 rounded-full bg-blue-50 flex items-center justify-center">
                    <Sparks width={18} height={18} className="text-blue-500" />
                  </div>
                  <p className="text-[13px] text-gray-500 text-center max-w-xs">
                    {t("insightsEmptyState")}
                  </p>
                </div>
                <div className="flex flex-col gap-2 w-full max-w-md">
                  {suggestedQuestions.map((q) => (
                    <button
                      key={q}
                      onClick={() => submitQuestion(q)}
                      className="text-left text-[13px] text-gray-600 bg-gray-50 hover:bg-gray-100 border border-gray-200 rounded-lg px-4 py-2.5 transition-colors"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              messages.map((msg) => (
                <InsightsChatBubble
                  key={msg.id}
                  role={msg.role}
                  content={msg.content}
                  sources={msg.sources}
                />
              ))
            )}
            {sending && (
              <div className="flex gap-1.5 items-center pl-1">
                <div className="w-1.5 h-1.5 bg-gray-300 rounded-full animate-bounce [animation-delay:0ms]" />
                <div className="w-1.5 h-1.5 bg-gray-300 rounded-full animate-bounce [animation-delay:150ms]" />
                <div className="w-1.5 h-1.5 bg-gray-300 rounded-full animate-bounce [animation-delay:300ms]" />
              </div>
            )}
          </div>

          {/* Input area */}
          <div className="border-t border-gray-100 px-4 py-3 flex items-end gap-2 bg-gray-50/50">
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={t("askQuestion")}
              rows={1}
              disabled={sending}
              className="flex-1 resize-none bg-white border border-gray-200 rounded-lg px-3 py-2 text-[13px] text-gray-800 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-blue-500/30 focus:border-blue-400 transition-colors disabled:opacity-50"
              style={{ minHeight: "38px", maxHeight: "120px" }}
              onInput={(e) => {
                const el = e.currentTarget;
                el.style.height = "auto";
                el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
              }}
            />
            <button
              onClick={() => submitQuestion(input)}
              disabled={!input.trim() || sending}
              className="flex items-center justify-center w-9 h-9 bg-blue-500 hover:bg-blue-600 disabled:bg-gray-200 disabled:cursor-not-allowed text-white rounded-lg transition-colors shrink-0"
              aria-label="Senden"
            >
              <SendDiagonal width={15} height={15} />
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
