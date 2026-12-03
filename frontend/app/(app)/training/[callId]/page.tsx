"use client";

import { useState, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { IssuePill } from "@/components/ui/IssuePill";
import { Skeleton } from "@/components/ui/Skeleton";
import { NavArrowLeft, Check, WarningTriangle, Sparks } from "iconoir-react";
import { useLocale, useTranslations } from "next-intl";

interface TranscriptSegment {
  speaker?: string;
  text: string;
  start?: number;
  end?: number;
}

type TrainingCategory = "onboarding" | "objection_handling" | "discovery" | "closing";

interface TrainingCallDetail {
  call_id: string;
  training_title: string;
  rep_name: string | null;
  call_date: string | null;
  duration_seconds: number | null;
  training_category: TrainingCategory | null;
  status: string;
  transcript: {
    full_text: string;
    segments: TranscriptSegment[] | null;
    language: string;
  } | null;
  coaching: {
    overall_score: number;
    summary: string;
    strengths: string[];
    improvements: string[];
    objection_handling_score: number;
    discovery_score: number;
    issue_tags: string[];
  } | null;
}

const CATEGORY_COLORS: Record<TrainingCategory, string> = {
  onboarding: "bg-purple-100 text-purple-700",
  objection_handling: "bg-amber-100 text-amber-700",
  discovery: "bg-blue-100 text-blue-700",
  closing: "bg-green-100 text-green-700",
};

function formatDuration(seconds: number | null): string {
  if (seconds == null) return "—";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatTimestamp(seconds?: number): string {
  if (seconds == null) return "";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatCallDate(dateStr: string | null, locale: string): string {
  if (!dateStr) return "—";
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return dateStr;
  return date.toLocaleString(locale === "de" ? "de-DE" : "en-US", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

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

export default function TrainingCallDetailPage({
  params,
}: {
  params: { callId: string };
}) {
  const { token } = useAuth();
  const router = useRouter();
  const locale = useLocale();
  const t = useTranslations("training");
  const tCallDetail = useTranslations("callDetail");

  const categoryLabel = (cat: TrainingCategory): string => {
    switch (cat) {
      case "onboarding": return t("tabOnboarding");
      case "objection_handling": return t("tabObjectionHandling");
      case "discovery": return t("tabDiscovery");
      case "closing": return t("tabClosing");
    }
  };

  const [call, setCall] = useState<TrainingCallDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [practicing, setPracticing] = useState(false);
  const [practiceError, setPracticeError] = useState(false);
  const [studyNotes, setStudyNotes] = useState("");

  const NOTES_KEY = `training_notes_${params.callId}`;

  useEffect(() => {
    const stored = localStorage.getItem(NOTES_KEY);
    if (stored) setStudyNotes(stored);
  }, [NOTES_KEY]);

  useEffect(() => {
    const apiUrl = process.env.NEXT_PUBLIC_API_URL;
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    fetch(`${apiUrl}/training/${params.callId}`, { headers })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((data: TrainingCallDetail) => setCall(data))
      .catch(() => setCall(null))
      .finally(() => setLoading(false));
  }, [params.callId, token]);

  const handlePractice = useCallback(async () => {
    setPracticing(true);
    setPracticeError(false);
    try {
      const apiUrl = process.env.NEXT_PUBLIC_API_URL;
      const res = await fetch(`${apiUrl}/training/${params.callId}/practice-session`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
      });
      if (!res.ok) throw new Error("Failed to create session");
      const data = await res.json();
      router.push(`/practice?session_id=${data.session_id as string}`);
    } catch {
      setPracticeError(true);
      setPracticing(false);
    }
  }, [params.callId, token, router]);

  if (loading) {
    return (
      <div className="animate-fade-in">
        <Skeleton className="h-4 w-28 mb-6" />
        <BentoGrid className="mb-4">
          <BentoCard colSpan={8}>
            <Skeleton className="h-3 w-20 mb-4" />
            <div className="flex gap-6">
              <Skeleton className="h-14 w-20 rounded-xl shrink-0" />
              <div className="flex-1 space-y-2">
                <Skeleton className="h-3 w-full" />
                <Skeleton className="h-3 w-4/5" />
                <Skeleton className="h-3 w-3/5" />
              </div>
            </div>
          </BentoCard>
          <BentoCard colSpan={4}>
            <Skeleton className="h-3 w-20 mb-4" />
            <div className="space-y-4">
              {[0, 1, 2, 3].map((i) => (
                <div key={i}>
                  <Skeleton className="h-2 w-14 mb-1" />
                  <Skeleton className="h-4 w-24" />
                </div>
              ))}
            </div>
          </BentoCard>
        </BentoGrid>
      </div>
    );
  }

  if (!call) {
    return (
      <div className="flex flex-col items-center justify-center h-64 gap-3">
        <div className="text-gray-400 text-sm">{t("callNotFound")}</div>
        <button
          onClick={() => router.push("/training")}
          className="flex items-center gap-1 text-xs text-blue-500 hover:text-blue-600 transition-colors"
        >
          <NavArrowLeft width={12} height={12} /> {t("backToTraining")}
        </button>
      </div>
    );
  }

  const coaching = call.coaching;
  const isProcessing = call.status !== "done";

  return (
    <div className="animate-fade-in">
      {/* Back link + badges */}
      <div className="flex items-center gap-3 mb-6">
        <button
          onClick={() => router.push("/training")}
          className="text-sm text-gray-400 hover:text-gray-900 transition-colors flex items-center gap-1"
        >
          <NavArrowLeft width={14} height={14} /> {t("backToTraining")}
        </button>
        <span className="inline-block text-xs font-semibold px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-700">
          {t("badge")}
        </span>
        {call.training_category && (
          <span
            className={`inline-block text-xs font-medium px-2 py-0.5 rounded-full ${
              CATEGORY_COLORS[call.training_category]
            }`}
          >
            {categoryLabel(call.training_category)}
          </span>
        )}
      </div>

      <div className="mb-5 flex items-start justify-between gap-4">
        <h1 className="text-xl font-semibold text-gray-900">{call.training_title}</h1>
        <button
          onClick={handlePractice}
          disabled={practicing}
          className="flex items-center gap-2 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium shrink-0"
        >
          <Sparks width={14} height={14} />
          {practicing ? t("starting") : t("practiceScenario")}
        </button>
      </div>

      {practiceError && (
        <div className="mb-4 text-xs text-red-500 bg-red-50 border border-red-200 rounded-lg px-4 py-2">
          {t("practiceError")}
        </div>
      )}

      {isProcessing ? (
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="flex flex-col items-center justify-center py-16 gap-3">
              <div className="w-2 h-2 rounded-full bg-score-amber animate-pulse" />
              <div className="text-sm text-gray-500">{tCallDetail("analysisInProgress")}</div>
              <div className="text-xs text-gray-400">
                {tCallDetail("processingMessage")}
              </div>
            </div>
          </BentoCard>
        </BentoGrid>
      ) : (
        <>
          {/* Row 1: Coaching hero + Call meta */}
          <BentoGrid className="mb-4">
            <BentoCard colSpan={8}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
                {tCallDetail("coaching")}
              </div>
              <div className="flex items-start gap-6">
                <span
                  className={`inline-block font-mono text-4xl font-semibold px-5 py-2 rounded-xl shrink-0 ${scoreColorClass(
                    coaching?.overall_score ?? 0
                  )}`}
                >
                  {coaching?.overall_score ?? "—"}
                </span>
                <div className="flex-1">
                  <p className="text-sm text-gray-600 mb-4 leading-relaxed">
                    {coaching?.summary || "—"}
                  </p>
                  <div className="space-y-2.5">
                    {(coaching?.improvements ?? []).slice(0, 3).map((item, i) => (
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

              {coaching && (
                <div className="flex gap-6 mt-4 pt-4 border-t border-gray-200">
                  <ScorePill label={tCallDetail("objectionHandling")} score={coaching.objection_handling_score} />
                  <ScorePill label={tCallDetail("discovery")} score={coaching.discovery_score} />
                </div>
              )}

              {(coaching?.issue_tags ?? []).length > 0 && (
                <div className="flex gap-2 mt-3 flex-wrap">
                  {coaching!.issue_tags.map((tag) => (
                    <IssuePill key={tag} issue={tag} />
                  ))}
                </div>
              )}
            </BentoCard>

            <BentoCard colSpan={4}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
                {tCallDetail("callDetails")}
              </div>
              <div className="space-y-4">
                {[
                  { label: tCallDetail("rep"), value: call.rep_name ?? t("anonymous") },
                  { label: tCallDetail("date"), value: formatCallDate(call.call_date, locale) },
                  { label: tCallDetail("duration"), value: formatDuration(call.duration_seconds) },
                ].map(({ label, value }) => (
                  <div key={label}>
                    <div className="text-xs text-gray-400 mb-0.5">{label}</div>
                    <div className="text-sm font-mono text-gray-700">{value}</div>
                  </div>
                ))}
              </div>
            </BentoCard>
          </BentoGrid>

          {/* Row 2: Transcript */}
          <BentoGrid className="mb-4">
            <BentoCard colSpan={12}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
                {tCallDetail("transcript")}
              </div>
              {!call.transcript ? (
                <div className="text-gray-400 text-sm py-4 text-center">
                  {tCallDetail("noTranscript")}
                </div>
              ) : call.transcript.segments && call.transcript.segments.length > 0 ? (
                <div>
                  {call.transcript.segments.map((seg, i) => (
                    <div
                      key={i}
                      className={`flex gap-4 p-3 rounded-lg ${i % 2 === 0 ? "bg-gray-50" : ""}`}
                    >
                      <div className="w-24 shrink-0">
                        {seg.speaker && (
                          <span
                            className={`text-xs font-semibold font-mono ${
                              seg.speaker === "Rep" || seg.speaker === "SPEAKER_00"
                                ? "text-blue-500"
                                : "text-gray-500"
                            }`}
                          >
                            {seg.speaker}
                          </span>
                        )}
                        {seg.start != null && (
                          <div className="text-xs text-gray-400 font-mono mt-0.5">
                            {formatTimestamp(seg.start)}
                          </div>
                        )}
                      </div>
                      <p className="text-sm text-gray-700 font-mono leading-relaxed">
                        {seg.text}
                      </p>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="space-y-3">
                  {call.transcript.full_text
                    .split("\n\n")
                    .filter(Boolean)
                    .map((para, i) => (
                      <p key={i} className="text-sm text-gray-700 font-mono leading-relaxed">
                        {para}
                      </p>
                    ))}
                </div>
              )}
            </BentoCard>
          </BentoGrid>

          {/* Row 3: Strengths + Improvements */}
          <BentoGrid className="mb-4">
            <BentoCard colSpan={6}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {tCallDetail("strengths")}
              </div>
              <div className="space-y-2.5">
                {(coaching?.strengths ?? []).map((s, i) => (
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
                {(coaching?.improvements ?? []).map((s, i) => (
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

          {/* Row 4: Study Notes */}
          <BentoGrid>
            <BentoCard colSpan={12}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {t("studyNotes")}
              </div>
              <textarea
                value={studyNotes}
                onChange={(e) => {
                  setStudyNotes(e.target.value);
                  localStorage.setItem(NOTES_KEY, e.target.value);
                }}
                placeholder={t("studyNotesPlaceholder")}
                rows={5}
                className="w-full bg-gray-50 border border-gray-200 rounded-lg px-3 py-2.5 text-sm text-gray-700 font-mono placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 resize-none"
              />
              <p className="text-xs text-gray-400 mt-1.5">
                {t("studyNotesHelp")}
              </p>
            </BentoCard>
          </BentoGrid>
        </>
      )}
    </div>
  );
}
