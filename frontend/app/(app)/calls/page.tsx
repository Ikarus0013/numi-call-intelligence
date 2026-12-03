"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";
import { filterByPeriod, isoWeekStart, type FilterPeriod } from "@/app/lib/callFilters";
import { capture } from "@/app/lib/posthog";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { KpiCard } from "@/components/ui/KpiCard";
import { ScoreBadge } from "@/components/ui/ScoreBadge";
import { Skeleton } from "@/components/ui/Skeleton";
import { NavArrowLeft, Xmark, Check, Upload } from "iconoir-react";
import { useTranslations, useLocale } from "next-intl";

type CallStatus = "done" | "transcribing" | "analyzing" | "processing" | "pending" | "error";

const CALL_TYPE_VALUES = ["cold_call", "discovery", "demo", "follow_up", "closing", "other"] as const;
type CallTypeValue = typeof CALL_TYPE_VALUES[number];

const CALL_TYPE_COLORS: Record<CallTypeValue, string> = {
  cold_call: "bg-blue-100 text-blue-700",
  discovery: "bg-purple-100 text-purple-700",
  demo: "bg-indigo-100 text-indigo-700",
  follow_up: "bg-gray-100 text-gray-600",
  closing: "bg-green-100 text-green-700",
  other: "bg-gray-100 text-gray-500",
};

interface ApiCall {
  id: string;
  call_date: string;
  prospect_type: string;
  call_type: string | null;
  duration_seconds: number;
  score: number | null;
  status: CallStatus;
  issue_tags: string[];
  rep_id: string;
  rep_name?: string;
}

function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatCallDate(dateStr: string, locale: string): string {
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return dateStr;
  return date.toLocaleDateString(locale === "de" ? "de-DE" : "en-US", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
}

function callsThisIsoWeekDone(calls: ApiCall[]): ApiCall[] {
  const start = isoWeekStart(new Date());
  return calls.filter(
    (c) => c.status === "done" && new Date(c.call_date) >= start,
  );
}

function CallTypeBadge({ callType }: { callType: string | null }) {
  const t = useTranslations("callTypes");
  if (!callType) return <span className="text-gray-300 text-xs">—</span>;
  const colorClass = CALL_TYPE_COLORS[callType as CallTypeValue] ?? "bg-gray-100 text-gray-500";
  const label = CALL_TYPE_VALUES.includes(callType as CallTypeValue) ? t(callType as CallTypeValue) : callType;
  return (
    <span className={`inline-block text-xs font-medium px-2 py-0.5 rounded-full ${colorClass}`}>
      {label}
    </span>
  );
}

function StatusDot({ status }: { status: CallStatus }) {
  const t = useTranslations("status");
  if (status === "done") {
    return <span className="inline-flex items-center gap-1.5 text-xs text-score-green"><span className="w-1.5 h-1.5 rounded-full bg-score-green inline-block" />{t("done")}</span>;
  }
  if (status === "transcribing") {
    return <span className="inline-flex items-center gap-1.5 text-xs text-blue-500"><span className="w-1.5 h-1.5 rounded-full bg-blue-500 inline-block animate-pulse" />{t("transcribing")}</span>;
  }
  if (status === "analyzing") {
    return <span className="inline-flex items-center gap-1.5 text-xs text-score-amber"><span className="w-1.5 h-1.5 rounded-full bg-score-amber inline-block animate-pulse" />{t("analyzing")}</span>;
  }
  if (status === "processing" || status === "pending") {
    return <span className="inline-flex items-center gap-1.5 text-xs text-score-amber"><span className="w-1.5 h-1.5 rounded-full bg-score-amber inline-block animate-pulse" />{t("processing")}</span>;
  }
  return <span className="inline-flex items-center gap-1.5 text-xs text-score-red"><span className="w-1.5 h-1.5 rounded-full bg-score-red inline-block" />{t("error")}</span>;
}

export default function CallsPage() {
  const { isManager, token } = useAuth();
  const router = useRouter();
  const searchParams = useSearchParams();
  const repIdParam = searchParams.get("rep_id");
  const t = useTranslations("calls");
  const tCallTypes = useTranslations("callTypes");
  const locale = useLocale();

  const [allCalls, setAllCalls] = useState<ApiCall[]>([]);
  const [loading, setLoading] = useState(true);
  const [period, setPeriod] = useState<FilterPeriod>("week");
  const [callTypeFilter, setCallTypeFilter] = useState<string>("all");
  const [showUpload, setShowUpload] = useState(false);
  const [transcribingCallId, setTranscribingCallId] = useState<string | null>(null);
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const apiUrl = process.env.NEXT_PUBLIC_API_URL;
  const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};

  const callListViewedRef = useRef(false);
  const fetchCalls = useCallback(() => {
    if (!token) return;
    const url = repIdParam
      ? `${apiUrl}/calls?rep_id=${repIdParam}`
      : `${apiUrl}/calls`;
    fetch(url, { headers })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((data) => {
        const rows: ApiCall[] = (data.calls ?? []).map((c: Record<string, unknown>) => ({
          id: c.call_id as string,
          call_date: (c.call_date as string) ?? "",
          prospect_type: (c.prospect_type as string) ?? "—",
          call_type: (c.call_type as string) ?? null,
          duration_seconds: (c.duration_seconds as number) ?? 0,
          score: c.score != null ? (c.score as number) : null,
          status: c.status as CallStatus,
          issue_tags: [],
          rep_id: "",
          rep_name: c.rep_name as string | undefined,
        }));
        setAllCalls(rows);
        if (!callListViewedRef.current) {
          callListViewedRef.current = true;
          capture("call_list_viewed", {
            scope: repIdParam ? "rep" : "workspace",
            call_count: rows.length,
          });
        }
      })
      .catch(() => setAllCalls([]))
      .finally(() => setLoading(false));
  }, [apiUrl, repIdParam, token]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    fetchCalls();
  }, [fetchCalls]);

  useEffect(() => {
    const hasProcessing = allCalls.some((c) =>
      c.status === "processing" || c.status === "transcribing" || c.status === "analyzing" || c.status === "pending"
    );
    if (hasProcessing && !pollingRef.current) {
      pollingRef.current = setInterval(fetchCalls, 5000);
    } else if (!hasProcessing && pollingRef.current) {
      clearInterval(pollingRef.current);
      pollingRef.current = null;
    }
    return () => {
      if (pollingRef.current) clearInterval(pollingRef.current);
    };
  }, [allCalls, fetchCalls]);

  const periodFiltered = filterByPeriod(allCalls, period);
  const filtered = callTypeFilter === "all"
    ? periodFiltered
    : periodFiltered.filter((c) => c.call_type === callTypeFilter);
  const thisWeekDone = callsThisIsoWeekDone(allCalls);
  const scoredThisWeek = thisWeekDone.filter((c) => c.score !== null);
  const avgScore = scoredThisWeek.length > 0
    ? Math.round(scoredThisWeek.reduce((s, c) => s + c.score!, 0) / scoredThisWeek.length)
    : null;
  const last3 = scoredThisWeek.slice(0, 3).map((c) => c.score!);

  const pageTitle = repIdParam
    ? (allCalls[0]?.rep_name ?? "Rep Calls")
    : isManager
    ? t("allCalls")
    : t("myCalls");

  const periodLabels: Record<FilterPeriod, string> = {
    week: t("thisWeek"),
    month: t("thisMonth"),
    all: t("all"),
  };

  return (
    <div className="animate-fade-in">
      <div className="mb-6 flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-gray-900">{pageTitle}</h1>
          {repIdParam && (
            <button
              onClick={() => router.push("/dashboard")}
              className="flex items-center gap-1 text-xs text-gray-400 hover:text-gray-900 mt-1 transition-colors"
            >
              <NavArrowLeft width={12} height={12} /> {t("backToDashboard")}
            </button>
          )}
        </div>
        <button
          onClick={() => setShowUpload(true)}
          className="flex items-center gap-2 bg-blue-600 hover:bg-blue-500 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium"
        >
          <Upload width={14} height={14} />
          {t("uploadRecording")}
        </button>
      </div>

      {/* Transcription Status Banner */}
      {transcribingCallId && (
        <TranscriptionBanner
          callId={transcribingCallId}
          token={token}
          apiUrl={apiUrl}
          onDismiss={() => { setTranscribingCallId(null); fetchCalls(); }}
        />
      )}

      {/* KPI Cards */}
      <BentoGrid className="mb-4">
        {loading ? (
          <>
            {[0, 1, 2].map((i) => (
              <BentoCard key={i} colSpan={4}>
                <Skeleton className="h-3 w-24 mb-3" />
                <Skeleton className="h-8 w-16" />
              </BentoCard>
            ))}
          </>
        ) : (
          <>
            <KpiCard title={t("callsThisWeek")} value={thisWeekDone.length} colSpan={4} />
            <KpiCard title={t("myAvgScore")} value={avgScore !== null ? `${avgScore}/100` : "—"} colSpan={4} />
            <BentoCard colSpan={4}>
              <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-2">
                {last3.length === 0 ? t("last3Calls") : t("lastNCalls", { count: last3.length })}
              </p>
              {last3.length === 0 ? (
                <p className="text-gray-400 text-sm">—</p>
              ) : (
                <div className="flex gap-2 items-center">
                  {last3.map((score, i) => (
                    <ScoreBadge key={i} score={score} />
                  ))}
                </div>
              )}
            </BentoCard>
          </>
        )}
      </BentoGrid>

      {/* Call History */}
      <BentoGrid>
        <BentoCard colSpan={12}>
          <div className="flex items-center justify-between mb-4">
            <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider">
              {t("callHistory")}
            </div>
            <div className="flex items-center gap-2">
              <select
                value={callTypeFilter}
                onChange={(e) => setCallTypeFilter(e.target.value)}
                className="text-xs border border-gray-200 rounded px-2 py-1 text-gray-600 bg-white focus:outline-none focus:ring-1 focus:ring-blue-500"
              >
                <option value="all">{t("allTypes")}</option>
                {CALL_TYPE_VALUES.map((v) => (
                  <option key={v} value={v}>{tCallTypes(v)}</option>
                ))}
              </select>
              <div className="flex gap-1">
                {(["week", "month", "all"] as FilterPeriod[]).map((p) => (
                  <button
                    key={p}
                    onClick={() => setPeriod(p)}
                    className={`text-xs px-3 py-1 rounded transition-colors ${
                      period === p
                        ? "bg-gray-200 text-gray-900"
                        : "text-gray-400 hover:text-gray-900"
                    }`}
                  >
                    {periodLabels[p]}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {loading ? (
            <div className="space-y-3">
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : filtered.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-gray-400">
              <div className="text-sm">{t("noCalls")}</div>
            </div>
          ) : (
            <div role="table" className="w-full">
              <div
                role="row"
                className={`grid items-center gap-4 text-left text-xs text-gray-400 border-b border-gray-200 pb-3 ${
                  isManager || repIdParam
                    ? "grid-cols-[1.4fr_1fr_0.9fr_1fr_0.6fr_0.6fr_0.7fr_0.3fr]"
                    : "grid-cols-[1.4fr_0.9fr_1fr_0.6fr_0.6fr_0.7fr_0.3fr]"
                }`}
              >
                <div role="columnheader" className="font-semibold">{t("date")}</div>
                {(isManager || repIdParam) && (
                  <div role="columnheader" className="font-semibold">{t("rep")}</div>
                )}
                <div role="columnheader" className="font-semibold">{t("callType")}</div>
                <div role="columnheader" className="font-semibold">{t("prospectType")}</div>
                <div role="columnheader" className="font-semibold">{t("duration")}</div>
                <div role="columnheader" className="font-semibold">{t("score")}</div>
                <div role="columnheader" className="font-semibold">{t("status")}</div>
                <div role="columnheader" />
              </div>
              {filtered.map((call) => {
                const rowGrid = `grid items-center gap-4 border-b border-gray-100 transition-colors ${
                  isManager || repIdParam
                    ? "grid-cols-[1.4fr_1fr_0.9fr_1fr_0.6fr_0.6fr_0.7fr_0.3fr]"
                    : "grid-cols-[1.4fr_0.9fr_1fr_0.6fr_0.6fr_0.7fr_0.3fr]"
                }`;
                const cells = (
                  <>
                    <div className="py-3 text-sm font-mono text-gray-600">
                      {formatCallDate(call.call_date, locale)}
                    </div>
                    {(isManager || repIdParam) && (
                      <div className="py-3 text-sm text-gray-900">{call.rep_name ?? "—"}</div>
                    )}
                    <div className="py-3">
                      <CallTypeBadge callType={call.call_type} />
                    </div>
                    <div className="py-3 text-sm text-gray-600">{call.prospect_type}</div>
                    <div className="py-3 text-sm font-mono text-gray-600">
                      {formatDuration(call.duration_seconds)}
                    </div>
                    <div className="py-3">
                      {call.status === "done" ? <ScoreBadge score={call.score!} /> : <span className="text-gray-400 font-mono text-xs">—</span>}
                    </div>
                    <div className="py-3">
                      <StatusDot status={call.status} />
                    </div>
                    <div className="py-3 text-gray-400 text-sm">
                      {call.status === "done" && "›"}
                    </div>
                  </>
                );
                if (call.status === "done") {
                  return (
                    <Link
                      key={call.id}
                      href={`/calls/${call.id}`}
                      role="row"
                      className={`${rowGrid} cursor-pointer hover:bg-gray-50`}
                    >
                      {cells}
                    </Link>
                  );
                }
                return (
                  <div key={call.id} role="row" className={rowGrid}>
                    {cells}
                  </div>
                );
              })}
            </div>
          )}
        </BentoCard>
      </BentoGrid>

      {/* Upload Modal */}
      {showUpload && (
        <UploadModal
          onClose={() => setShowUpload(false)}
          onUploaded={(callId) => { setShowUpload(false); setTranscribingCallId(callId); fetchCalls(); }}
          token={token}
        />
      )}
    </div>
  );
}

function TranscriptionBanner({
  callId,
  token,
  apiUrl,
  onDismiss,
}: {
  callId: string;
  token: string | null;
  apiUrl: string | undefined;
  onDismiss: () => void;
}) {
  const t = useTranslations("calls");
  const [status, setStatus] = useState<"transcribing" | "analyzing" | "done" | "error">("transcribing");

  useEffect(() => {
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    const poll = setInterval(async () => {
      try {
        const res = await fetch(`${apiUrl}/calls/${callId}/status`, { headers });
        if (!res.ok) return;
        const data = await res.json();
        const s = data.status as string;
        if (s === "done") {
          setStatus("done");
          clearInterval(poll);
          setTimeout(onDismiss, 2000);
        } else if (s === "analyzing") {
          setStatus("analyzing");
        } else if (s === "error") {
          setStatus("error");
          clearInterval(poll);
        }
      } catch {
        // ignore transient network errors
      }
    }, 5000);
    return () => clearInterval(poll);
  }, [callId, token, apiUrl, onDismiss]);

  if (status === "done") {
    return (
      <div className="mb-4 flex items-center gap-3 bg-green-50 border border-green-200 rounded-lg px-4 py-3">
        <Check className="text-score-green shrink-0" width={16} height={16} strokeWidth={2} />
        <span className="text-sm text-gray-900 font-medium">{t("callAnalyzed")}</span>
      </div>
    );
  }

  if (status === "error") {
    return (
      <div className="mb-4 flex items-center gap-3 bg-red-50 border border-red-200 rounded-lg px-4 py-3">
        <Xmark className="text-score-red shrink-0" width={16} height={16} />
        <span className="text-sm text-gray-900 font-medium">{t("transcriptionFailed")}</span>
        <button onClick={onDismiss} className="ml-auto text-gray-400 hover:text-gray-600 transition-colors">
          <Xmark width={14} height={14} />
        </button>
      </div>
    );
  }

  return (
    <div className="mb-4 flex items-center gap-3 bg-blue-50 border border-blue-200 rounded-lg px-4 py-3">
      <div className="w-4 h-4 border-2 border-blue-500 border-t-transparent rounded-full animate-spin shrink-0" />
      <span className="text-sm text-gray-900 font-medium">
        {status === "analyzing" ? t("analyzingCall") : t("transcribingCall")}
      </span>
      <button onClick={onDismiss} className="ml-auto text-gray-400 hover:text-gray-600 transition-colors">
        <Xmark width={14} height={14} />
      </button>
    </div>
  );
}

function UploadModal({
  onClose,
  onUploaded,
  token,
}: {
  onClose: () => void;
  onUploaded: (callId: string) => void;
  token: string | null;
}) {
  const t = useTranslations("upload");
  const tCallTypes = useTranslations("callTypes");
  const [file, setFile] = useState<File | null>(null);
  const [prospectType, setProspectType] = useState("");
  const [callType, setCallType] = useState("");
  const [uploading, setUploading] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [dragOver, setDragOver] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("file", file);
      if (prospectType) form.append("prospect_type", prospectType);
      if (callType) form.append("call_type", callType);
      const res = await apiFetch("/calls/upload", {
        method: "POST",
        token,
        body: form,
      });
      // 402 is already routed to the paywall store by apiFetch; close
      // the upload modal so the overlay isn't double-stacked.
      if (res.status === 402) {
        onClose();
        return;
      }
      if (!res.ok) throw new Error("Upload failed");
      const data = await res.json();
      setSubmitted(true);
      setTimeout(() => onUploaded(data.call_id as string), 1500);
    } catch {
      setUploading(false);
    }
  }

  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4">
      <div className="bg-white border border-gray-200 rounded-xl w-full max-w-md p-6">
        <div className="flex items-center justify-between mb-5">
          <h2 className="text-gray-900 font-semibold">{t("title")}</h2>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-900 p-0.5 rounded transition-colors">
            <Xmark width={18} height={18} />
          </button>
        </div>

        {submitted ? (
          <div className="text-center py-8">
            <div className="text-score-green mb-3 flex justify-center"><Check width={32} height={32} strokeWidth={2} /></div>
            <p className="text-gray-900 text-sm">{t("uploaded")}</p>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div
              className={`border-2 border-dashed rounded-lg p-8 text-center transition-colors ${
                dragOver ? "border-blue-500 bg-blue-500/5" : "border-gray-200"
              }`}
              onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                const dropped = e.dataTransfer.files[0];
                if (dropped) setFile(dropped);
              }}
            >
              {file ? (
                <p className="text-sm text-gray-900 font-mono">{file.name}</p>
              ) : (
                <>
                  <p className="text-gray-500 text-sm mb-2">{t("dragDrop")}</p>
                  <label className="cursor-pointer text-blue-500 text-sm hover:text-blue-600">
                    {t("orBrowse")}
                    <input
                      type="file"
                      accept="audio/*"
                      className="sr-only"
                      onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                    />
                  </label>
                </>
              )}
            </div>

            <div>
              <label className="block text-xs text-gray-600 mb-1.5">
                {t("callType")} <span className="text-gray-400">({t("optional")})</span>
              </label>
              <select
                value={callType}
                onChange={(e) => setCallType(e.target.value)}
                className="w-full bg-gray-50 border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500"
              >
                <option value="">—</option>
                {CALL_TYPE_VALUES.map((v) => (
                  <option key={v} value={v}>{tCallTypes(v)}</option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs text-gray-600 mb-1.5">
                {t("prospectType")} <span className="text-gray-400">({t("optional")})</span>
              </label>
              <input
                type="text"
                value={prospectType}
                onChange={(e) => setProspectType(e.target.value)}
                placeholder={t("placeholder")}
                className="w-full bg-gray-50 border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500"
              />
            </div>

            <button
              type="submit"
              disabled={!file || uploading}
              className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
            >
              {uploading ? t("uploading") : t("uploadAnalyze")}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
