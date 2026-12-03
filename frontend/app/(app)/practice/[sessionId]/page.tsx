"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { IssuePill } from "@/components/ui/IssuePill";
import { NavArrowLeft, Check, WarningTriangle } from "iconoir-react";
import { capture } from "@/app/lib/posthog";

interface Message {
  role: "rep" | "prospect";
  content: string;
  ts: string;
}

interface Persona {
  industry: string;
  role: string;
  company_size: string;
  pain_points: string;
  difficulty: string;
}

interface Coaching {
  overall_score: number;
  summary: string;
  strengths: string[];
  improvements: string[];
  objection_handling_score: number;
  discovery_score: number;
  issue_tags: string[];
}

interface SessionData {
  id: string;
  persona: Persona;
  messages: Message[];
  status: string;
  coaching: Coaching | null;
}

type ChatState = "idle" | "sending" | "waiting" | "completing" | "done";

function scoreColorClass(score: number): string {
  if (score >= 75) return "bg-score-green/20 text-score-green";
  if (score >= 50) return "bg-score-amber/20 text-score-amber";
  return "bg-score-red/20 text-score-red";
}

function ScorePill({ label, score }: { label: string; score: number }) {
  return (
    <div className="flex items-center gap-2">
      <span className="text-xs text-gray-400">{label}</span>
      <span className={`text-xs font-mono font-semibold px-2 py-0.5 rounded ${scoreColorClass(score)}`}>
        {score}
      </span>
    </div>
  );
}

function PersonaChip({
  persona,
  difficultyText,
}: {
  persona: Persona;
  difficultyText: string;
}) {
  const parts = [
    persona.role,
    persona.company_size,
    persona.industry,
    difficultyText,
  ].filter(Boolean);

  return (
    <span className="text-xs font-mono bg-gray-100 text-gray-600 px-3 py-1.5 rounded-full">
      {parts.join(" · ")}
    </span>
  );
}

function formatTime(ts: string): string {
  try {
    return new Date(ts).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

export default function PracticeSessionPage({
  params,
}: {
  params: { sessionId: string };
}) {
  const { token } = useAuth();
  const router = useRouter();
  const t = useTranslations("practice");
  const tCallDetail = useTranslations("callDetail");

  const [session, setSession] = useState<SessionData | null>(null);
  const [loading, setLoading] = useState(true);
  const [chatState, setChatState] = useState<ChatState>("idle");
  const [input, setInput] = useState("");
  const [coaching, setCoaching] = useState<Coaching | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const apiUrl = process.env.NEXT_PUBLIC_API_URL;
  const authHeaders: HeadersInit = token
    ? { Authorization: `Bearer ${token}`, "Content-Type": "application/json" }
    : { "Content-Type": "application/json" };

  useEffect(() => {
    fetch(`${apiUrl}/practice/sessions/${params.sessionId}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    })
      .then(async (r) => {
        if (!r.ok) throw new Error("fetch failed");
        const data: SessionData = await r.json();
        setSession(data);
        if (data.status === "completed" && data.coaching) {
          setCoaching(data.coaching);
          setChatState("done");
        }
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [params.sessionId, token]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [session?.messages]);

  async function sendMessage() {
    if (!input.trim() || chatState !== "idle") return;
    const content = input.trim();
    setInput("");
    setChatState("sending");

    const optimisticMsg: Message = {
      role: "rep",
      content,
      ts: new Date().toISOString(),
    };
    setSession((prev) =>
      prev ? { ...prev, messages: [...prev.messages, optimisticMsg] } : prev
    );
    setChatState("waiting");

    try {
      const res = await fetch(
        `${apiUrl}/practice/sessions/${params.sessionId}/message`,
        {
          method: "POST",
          headers: authHeaders,
          body: JSON.stringify({ content }),
        }
      );
      if (!res.ok) throw new Error("send failed");
      const data = await res.json();
      setSession((prev) =>
        prev ? { ...prev, messages: data.messages } : prev
      );
    } catch {
      // revert optimistic message on error
      setSession((prev) =>
        prev
          ? { ...prev, messages: prev.messages.slice(0, -1) }
          : prev
      );
    } finally {
      setChatState("idle");
      inputRef.current?.focus();
    }
  }

  async function endCall() {
    if (chatState !== "idle") return;
    setChatState("completing");

    try {
      const res = await fetch(
        `${apiUrl}/practice/sessions/${params.sessionId}/complete`,
        { method: "POST", headers: authHeaders }
      );
      if (!res.ok) throw new Error("complete failed");
      const data = await res.json();
      setCoaching(data.coaching);
      setChatState("done");
      capture("practice_completed", {
        session_id: params.sessionId,
        overall_score: data.coaching?.overall_score ?? null,
        message_count: session?.messages.length ?? 0,
      });
    } catch {
      setChatState("idle");
    }
  }

  function handleKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <div className="text-gray-400 text-sm">{t("loadingSession")}</div>
      </div>
    );
  }

  if (!session) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-3">
        <div className="text-gray-400 text-sm">{t("sessionNotFound")}</div>
        <button
          onClick={() => router.push("/practice")}
          className="flex items-center gap-1 text-xs text-blue-500 hover:text-blue-600 transition-colors"
        >
          <NavArrowLeft width={12} height={12} /> {t("backToPractice")}
        </button>
      </div>
    );
  }

  return (
    <div className="animate-fade-in flex flex-col h-full">
      <button
        onClick={() => router.push("/practice")}
        className="text-sm text-gray-400 hover:text-gray-900 transition-colors mb-4 flex items-center gap-1 shrink-0"
      >
        <NavArrowLeft width={14} height={14} /> {t("backToPractice")}
      </button>

      {/* Top bar */}
      <div className="flex items-center justify-between mb-4 shrink-0">
        <PersonaChip
          persona={session.persona}
          difficultyText={
            session.persona.difficulty === "easy"
              ? t("easy")
              : session.persona.difficulty === "medium"
              ? t("medium")
              : session.persona.difficulty === "hard"
              ? t("hard")
              : session.persona.difficulty
          }
        />
        {chatState !== "done" && (
          <button
            onClick={endCall}
            disabled={chatState !== "idle"}
            className="text-sm bg-score-red/10 hover:bg-score-red/20 text-score-red disabled:opacity-50 px-4 py-1.5 rounded transition-colors"
          >
            {t("endCall")}
          </button>
        )}
      </div>

      {/* Coaching card (shown after call ends) */}
      {chatState === "done" && coaching && (
        <div className="mb-4 shrink-0">
          <BentoGrid className="mb-4">
            <BentoCard colSpan={12}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
                {tCallDetail("coaching")}
              </div>
              <div className="flex items-start gap-6">
                <span
                  className={`inline-block font-mono text-4xl font-semibold px-5 py-2 rounded-xl shrink-0 ${scoreColorClass(coaching.overall_score)}`}
                >
                  {coaching.overall_score}
                </span>
                <div className="flex-1">
                  <p className="text-sm text-gray-600 mb-4 leading-relaxed">{coaching.summary}</p>
                  <div className="space-y-2.5">
                    {coaching.improvements.slice(0, 3).map((item, i) => (
                      <div key={i} className="flex items-start gap-2 text-sm">
                        <span className="text-blue-500 font-mono text-xs mt-0.5 w-4 shrink-0">
                          {i + 1}.
                        </span>
                        <span className="text-gray-800">{item}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              <div className="flex gap-6 mt-4 pt-4 border-t border-gray-200">
                <ScorePill label={tCallDetail("objectionHandling")} score={coaching.objection_handling_score} />
                <ScorePill label={tCallDetail("discovery")} score={coaching.discovery_score} />
              </div>

              {coaching.issue_tags.length > 0 && (
                <div className="flex gap-2 mt-3 flex-wrap">
                  {coaching.issue_tags.map((tag) => (
                    <IssuePill key={tag} issue={tag} />
                  ))}
                </div>
              )}
            </BentoCard>
          </BentoGrid>

          <BentoGrid className="mb-4">
            <BentoCard colSpan={6}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {tCallDetail("strengths")}
              </div>
              <div className="space-y-2.5">
                {coaching.strengths.map((s, i) => (
                  <div key={i} className="flex items-start gap-2 text-sm">
                    <Check
                      width={13}
                      height={13}
                      className="text-score-green mt-0.5 shrink-0"
                      strokeWidth={2.5}
                    />
                    <span className="text-gray-800">{s}</span>
                  </div>
                ))}
              </div>
            </BentoCard>

            <BentoCard colSpan={6}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {tCallDetail("improvements")}
              </div>
              <div className="space-y-2.5">
                {coaching.improvements.map((s, i) => (
                  <div key={i} className="flex items-start gap-2 text-sm">
                    <WarningTriangle
                      width={13}
                      height={13}
                      className="text-score-amber mt-0.5 shrink-0"
                      strokeWidth={2}
                    />
                    <span className="text-gray-800">{s}</span>
                  </div>
                ))}
              </div>
            </BentoCard>
          </BentoGrid>

          <div className="flex gap-3">
            <button
              onClick={() => router.push("/practice")}
              className="text-sm border border-gray-200 text-gray-600 hover:bg-gray-50 px-4 py-2 rounded transition-colors"
            >
              {t("backToPractice")}
            </button>
            <button
              onClick={() => router.push("/practice/new")}
              className="text-sm bg-blue-500 hover:bg-blue-600 text-white px-4 py-2 rounded transition-colors"
            >
              {t("tryAgain")}
            </button>
          </div>
        </div>
      )}

      {/* Evaluating spinner */}
      {chatState === "completing" && (
        <div className="flex items-center gap-3 py-6 shrink-0">
          <div className="w-2 h-2 rounded-full bg-score-amber animate-pulse" />
          <div className="text-sm text-gray-500">{t("evaluatingCall")}</div>
        </div>
      )}

      {/* Chat area */}
      <BentoGrid className="flex-1 min-h-0">
        <BentoCard colSpan={12}>
          <div className="flex flex-col h-full" style={{ minHeight: "400px" }}>
            {/* Messages */}
            <div className="flex-1 overflow-y-auto space-y-3 pr-1 mb-4">
              {session.messages.length === 0 && chatState === "idle" && (
                <div className="text-center text-gray-400 text-sm py-8">
                  {t("typeOpening")}
                </div>
              )}
              {session.messages.map((msg, i) => (
                <div
                  key={i}
                  className={`flex ${msg.role === "rep" ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`max-w-[70%] ${
                      msg.role === "rep" ? "items-end" : "items-start"
                    } flex flex-col`}
                  >
                    <div className="flex items-center gap-1.5 mb-1">
                      <span className="text-xs text-gray-400 font-mono">
                        {msg.role === "rep" ? t("you") : t("prospect")}
                      </span>
                      <span className="text-xs text-gray-300 font-mono">{formatTime(msg.ts)}</span>
                    </div>
                    <div
                      className={`px-4 py-2.5 rounded-2xl text-sm leading-relaxed ${
                        msg.role === "rep"
                          ? "bg-blue-500 text-white rounded-tr-sm"
                          : "bg-gray-100 text-gray-800 rounded-tl-sm"
                      }`}
                    >
                      {msg.content}
                    </div>
                  </div>
                </div>
              ))}
              {chatState === "waiting" && (
                <div className="flex justify-start">
                  <div className="bg-gray-100 rounded-2xl rounded-tl-sm px-4 py-3">
                    <div className="flex gap-1">
                      <span className="w-1.5 h-1.5 rounded-full bg-gray-400 animate-bounce" style={{ animationDelay: "0ms" }} />
                      <span className="w-1.5 h-1.5 rounded-full bg-gray-400 animate-bounce" style={{ animationDelay: "150ms" }} />
                      <span className="w-1.5 h-1.5 rounded-full bg-gray-400 animate-bounce" style={{ animationDelay: "300ms" }} />
                    </div>
                  </div>
                </div>
              )}
              <div ref={messagesEndRef} />
            </div>

            {/* Input row */}
            {chatState !== "done" && chatState !== "completing" && (
              <div className="flex gap-2 shrink-0 border-t border-gray-100 pt-3">
                <input
                  ref={inputRef}
                  type="text"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKeyDown}
                  disabled={chatState !== "idle"}
                  placeholder={t("typeMessage")}
                  className="flex-1 text-sm border border-gray-200 rounded-lg px-3 py-2 text-gray-700 placeholder-gray-300 focus:outline-none focus:border-blue-400 disabled:opacity-50"
                  autoFocus
                />
                <button
                  onClick={sendMessage}
                  disabled={chatState !== "idle" || !input.trim()}
                  className="text-sm bg-blue-500 hover:bg-blue-600 disabled:opacity-40 text-white px-4 py-2 rounded-lg transition-colors"
                >
                  {t("send")}
                </button>
              </div>
            )}
          </div>
        </BentoCard>
      </BentoGrid>
    </div>
  );
}
