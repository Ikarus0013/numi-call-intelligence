"use client";

import { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { IssuePill } from "@/components/ui/IssuePill";
import { Skeleton } from "@/components/ui/Skeleton";
import { NavArrowLeft, Check, WarningTriangle } from "iconoir-react";
import { useTranslations, useLocale } from "next-intl";
import { capture } from "@/app/lib/posthog";
import { V3Report } from "@/components/report/V3Report";
import type {
  CoachingPoint,
  CriticDeltas,
  EventTimeline,
  HappyEarsDelta,
  Rubrics,
  ScoreAuditLedger,
  Synthesis,
  TrustGates,
  V3Metrics,
} from "@/components/report/types";

interface TranscriptSegment {
  speaker?: string;
  text: string;
  start?: number;
  end?: number;
  asr_confidence?: number;
}

interface ApiCallDetail {
  call_id: string;
  rep_id: string | null;
  rep_name: string | null;
  source: string | null;
  call_date: string | null;
  duration_seconds: number | null;
  prospect_type: string | null;
  call_type: string | null;
  status: string;
  trust_gates?: TrustGates | null;
  transcript: {
    full_text: string;
    segments: TranscriptSegment[] | null;
    language: string;
    asr_mean_confidence?: number | null;
  } | null;
  coaching: {
    overall_score: number;
    summary: string;
    strengths: string[];
    improvements: string[];
    objection_handling_score: number;
    discovery_score: number;
    issue_tags: string[];
    metrics?: V3Metrics | null;
    score_audit_ledger?: ScoreAuditLedger | null;
    coaching_point?: CoachingPoint | null;
    pipeline_version?: string | null;
  } | null;
  // NUM-862 (D1): v3 evidence layers, present only when v3 ran.
  event_timeline?: EventTimeline;
  rubrics?: Rubrics;
  critic_deltas?: CriticDeltas;
  // NUM-941 (Direction C): synthesis + happy-ears delta passthrough,
  // present only when v3 synthesis / C9 ran.
  synthesis?: Synthesis;
  happy_ears_delta?: HappyEarsDelta;
}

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

export default function CallDetailPage({
  params,
}: {
  params: { callId: string };
}) {
  const { token } = useAuth();
  const router = useRouter();
  const t = useTranslations("callDetail");
  const tCallTypes = useTranslations("callTypes");
  const locale = useLocale();
  const [call, setCall] = useState<ApiCallDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [selectedCallType, setSelectedCallType] = useState<string>("");
  const [callTypeSaving, setCallTypeSaving] = useState(false);

  useEffect(() => {
    const apiUrl = process.env.NEXT_PUBLIC_API_URL;
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    let cancelled = false;

    // NUM-782: distinguish a real 403/404 from a transient/5xx/network blip.
    // Freshly uploaded calls have a short race between POST /calls/upload
    // returning 202 and the row being visible on GET /calls/{id}; the old
    // .catch(() => setCall(null)) collapsed that into "Call not found" so
    // the first click failed and the second succeeded. Retry once on
    // transient failures before surfacing the not-found UI.
    async function attempt(): Promise<"ok" | "forbidden" | "notfound" | "transient"> {
      try {
        const r = await fetch(`${apiUrl}/calls/${params.callId}`, { headers });
        if (r.status === 403) return "forbidden";
        if (r.status === 404) return "notfound";
        if (!r.ok) return "transient";
        const data: ApiCallDetail = await r.json();
        if (cancelled) return "ok";
        setCall(data);
        setSelectedCallType(data.call_type ?? "");
        return "ok";
      } catch {
        return "transient";
      }
    }

    (async () => {
      let outcome = await attempt();
      if (outcome === "transient" && !cancelled) {
        await new Promise((res) => setTimeout(res, 600));
        if (cancelled) return;
        outcome = await attempt();
      }
      if (cancelled) return;
      if (outcome === "forbidden") {
        setForbidden(true);
      } else if (outcome !== "ok") {
        setCall(null);
        setSelectedCallType("");
      }
      setLoading(false);
    })();

    return () => {
      cancelled = true;
    };
  }, [params.callId, token]);

  async function handleCallTypeChange(newType: string) {
    const prev = selectedCallType;
    setSelectedCallType(newType);
    setCallTypeSaving(true);
    try {
      const apiUrl = process.env.NEXT_PUBLIC_API_URL;
      const res = await fetch(`${apiUrl}/calls/${params.callId}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ call_type: newType || null }),
      });
      if (!res.ok) {
        setSelectedCallType(prev);
      } else {
        capture("coaching_action_taken", {
          action: "call_type_changed",
          call_id: params.callId,
          previous: prev || null,
          next: newType || null,
        });
      }
    } catch {
      setSelectedCallType(prev);
    } finally {
      setCallTypeSaving(false);
    }
  }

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
              {[0, 1, 2, 3, 4].map((i) => (
                <div key={i}>
                  <Skeleton className="h-2 w-14 mb-1" />
                  <Skeleton className="h-4 w-24" />
                </div>
              ))}
            </div>
          </BentoCard>
        </BentoGrid>
        <BentoGrid className="mb-4">
          <BentoCard colSpan={12}>
            <Skeleton className="h-3 w-20 mb-4" />
            <div className="space-y-3">
              {[0, 1, 2, 3, 4].map((i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          </BentoCard>
        </BentoGrid>
      </div>
    );
  }

  if (forbidden) {
    return (
      <div className="flex items-center justify-center min-h-[60vh] px-4">
        <div className="w-full max-w-sm text-center">
          <div
            className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-red-50 mb-4"
            aria-hidden="true"
          >
            <svg
              width="28"
              height="28"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="text-red-500"
            >
              <circle cx="12" cy="12" r="10" />
              <line x1="15" y1="9" x2="9" y2="15" />
              <line x1="9" y1="9" x2="15" y2="15" />
            </svg>
          </div>
          <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
            {t("noAccessTitle")}
          </h1>
          <p className="text-gray-500 text-sm mb-6">{t("noAccess")}</p>
          <button
            onClick={() => router.push("/calls")}
            className="inline-flex items-center gap-1 bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
          >
            <NavArrowLeft width={14} height={14} /> {t("backToCalls")}
          </button>
        </div>
      </div>
    );
  }

  if (!call) {
    return (
      <div className="flex items-center justify-center min-h-[60vh] px-4">
        <div className="w-full max-w-sm text-center">
          <div
            className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-red-50 mb-4"
            aria-hidden="true"
          >
            <svg
              width="28"
              height="28"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="text-red-500"
            >
              <circle cx="12" cy="12" r="10" />
              <line x1="15" y1="9" x2="9" y2="15" />
              <line x1="9" y1="9" x2="15" y2="15" />
            </svg>
          </div>
          <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
            {t("notFoundTitle")}
          </h1>
          <p className="text-gray-500 text-sm mb-6">{t("notFound")}</p>
          <button
            onClick={() => router.push("/calls")}
            className="inline-flex items-center gap-1 bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
          >
            <NavArrowLeft width={14} height={14} /> {t("backToCalls")}
          </button>
        </div>
      </div>
    );
  }

  const isProcessing = call.status !== "done";
  const coaching = call.coaching;

  // NUM-855: v3 calls (evidence layers present) and trust-gate refusals
  // render the spec'd report; v1/v2 calls keep the legacy layout below.
  const refused = call.trust_gates?.scorability_verdict === "cannot_assess";
  const isV3Report =
    !isProcessing && (refused || (call.rubrics != null && call.event_timeline != null));

  if (isV3Report) {
    return (
      <div className="animate-fade-in">
        <button
          onClick={() => router.push("/calls")}
          className="text-sm text-ink-faint hover:text-ink transition-colors mb-6 flex items-center gap-1"
        >
          <NavArrowLeft width={14} height={14} /> {t("backToCalls")}
        </button>
        <V3Report
          call={call}
          token={token}
          reclassifySaving={callTypeSaving}
          onReclassify={handleCallTypeChange}
        />
      </div>
    );
  }

  const callTypeValues = ["cold_call", "discovery", "demo", "follow_up", "closing", "other"] as const;

  function sourceLabel(source: string | null): string {
    if (source === "manual_upload") return t("webApp");
    if (source === "numi_capture") return t("numiCapture");
    if (source === "hubspot") return t("hubspot");
    return source ?? "—";
  }

  const metaRows = [
    { label: t("rep"), value: call.rep_name ?? "—" },
    { label: t("date"), value: formatCallDate(call.call_date, locale) },
    { label: t("duration"), value: formatDuration(call.duration_seconds) },
    { label: t("prospectType"), value: call.prospect_type ?? "—" },
    { label: t("source"), value: sourceLabel(call.source) },
  ];

  return (
    <div className="animate-fade-in">
      <button
        onClick={() => router.push("/calls")}
        className="text-sm text-gray-400 hover:text-gray-900 transition-colors mb-6 flex items-center gap-1"
      >
        <NavArrowLeft width={14} height={14} /> {t("backToCalls")}
      </button>

      {isProcessing ? (
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="flex flex-col items-center justify-center py-16 gap-3">
              <div className="w-2 h-2 rounded-full bg-score-amber animate-pulse" />
              <div className="text-sm text-gray-500">{t("analysisInProgress")}</div>
              <div className="text-xs text-gray-400">{t("processingMessage")}</div>
            </div>
          </BentoCard>
        </BentoGrid>
      ) : (
        <>
          {/* Row 1: Coaching hero + Call meta */}
          <BentoGrid className="mb-4">
            <BentoCard colSpan={8}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
                {t("coaching")}
              </div>
              <div className="flex items-start gap-6">
                <span
                  className={`inline-block font-mono text-4xl font-semibold px-5 py-2 rounded-xl shrink-0 ${scoreColorClass(coaching?.overall_score ?? 0)}`}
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

              {/* Sub-scores */}
              {coaching && (
                <div className="flex gap-6 mt-4 pt-4 border-t border-gray-200">
                  <ScorePill label={t("objectionHandling")} score={coaching.objection_handling_score} />
                  <ScorePill label={t("discovery")} score={coaching.discovery_score} />
                </div>
              )}

              {/* Issue tags */}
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
                {t("callDetails")}
              </div>
              <div className="space-y-4">
                {/* Editable call type */}
                <div>
                  <div className="text-xs text-gray-400 mb-1">{t("callType")}</div>
                  <select
                    value={selectedCallType}
                    onChange={(e) => handleCallTypeChange(e.target.value)}
                    disabled={callTypeSaving}
                    className="w-full text-sm font-mono text-gray-700 bg-white border border-gray-200 rounded-md px-2 py-1 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:opacity-50"
                  >
                    <option value="">—</option>
                    {callTypeValues.map((v) => (
                      <option key={v} value={v}>{tCallTypes(v)}</option>
                    ))}
                  </select>
                </div>
                {metaRows.map(({ label, value }) => (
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
                {t("transcript")}
              </div>
              {!call.transcript ? (
                <div className="text-gray-400 text-sm py-4 text-center">
                  {t("noTranscript")}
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
          <BentoGrid>
            <BentoCard colSpan={6}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {t("strengths")}
              </div>
              <div className="space-y-2.5">
                {(coaching?.strengths ?? []).map((s, i) => (
                  <div key={i} className="flex items-start gap-2 text-sm">
                    <Check width={13} height={13} className="text-score-green mt-0.5 shrink-0" strokeWidth={2.5} />
                    <span className="text-gray-800">{s}</span>
                  </div>
                ))}
              </div>
            </BentoCard>

            <BentoCard colSpan={6}>
              <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-3">
                {t("improvements")}
              </div>
              <div className="space-y-2.5">
                {(coaching?.improvements ?? []).map((s, i) => (
                  <div key={i} className="flex items-start gap-2 text-sm">
                    <WarningTriangle width={13} height={13} className="text-score-amber mt-0.5 shrink-0" strokeWidth={2} />
                    <span className="text-gray-800">{s}</span>
                  </div>
                ))}
              </div>
            </BentoCard>
          </BentoGrid>
        </>
      )}
    </div>
  );
}
