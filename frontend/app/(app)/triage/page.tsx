"use client";

import { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { ScoreBadge } from "@/components/ui/ScoreBadge";
import { Skeleton } from "@/components/ui/Skeleton";
import { NavArrowRight, Prohibition, WarningTriangle } from "iconoir-react";
import { useTranslations, useLocale } from "next-intl";

interface TriageReason {
  label: string;
  event_id: string | null;
  item_id?: string | null;
}

interface TriageRow {
  call_id: string;
  rank: number;
  score: number | null;
  percentile: number | null;
  downgrade_count: number;
  reason: TriageReason | null;
  trust: { verdict: string; reason: string | null };
  rep_name: string | null;
  classified_call_type: string;
  call_date: string | null;
  duration_seconds: number | null;
  prospect_type: string | null;
}

interface RefusedRow {
  call_id: string;
  rep_name: string | null;
  classified_call_type: string;
  call_date: string | null;
  duration_seconds: number | null;
  prospect_type: string | null;
  trust: { verdict: string; reason: string; metadata?: Record<string, unknown> };
}

interface TriageResponse {
  window: string;
  rows: TriageRow[];
  refused: RefusedRow[];
}

type Window = "7d" | "30d";
type Tab = "queue" | "refused";

function formatDuration(seconds: number | null): string {
  if (seconds == null) return "—";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatCallDate(dateStr: string | null, locale: string): string {
  if (!dateStr) return "—";
  const d = new Date(dateStr);
  if (isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString(locale === "de" ? "de-DE" : "en-US", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function callToEventUrl(callId: string, eventId: string | null | undefined): string {
  if (eventId) return `/calls/${callId}?event=${eventId}`;
  return `/calls/${callId}`;
}

export default function TriagePage() {
  const { isManager, token } = useAuth();
  const router = useRouter();
  const t = useTranslations("triage");
  const tCct = useTranslations("classifiedCallTypes");
  const locale = useLocale();

  const [window, setWindow] = useState<Window>("7d");
  const [tab, setTab] = useState<Tab>("queue");
  const [data, setData] = useState<TriageResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!isManager || !token) return;
    setLoading(true);
    setError(false);

    const apiUrl = process.env.NEXT_PUBLIC_API_URL;
    fetch(`${apiUrl}/triage?window=${window}`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => {
        if (!r.ok) throw new Error("API error");
        return r.json();
      })
      .then((d: TriageResponse) => setData(d))
      .catch(() => setError(true))
      .finally(() => setLoading(false));
  }, [isManager, token, window]);

  if (!isManager) return null;

  function classifiedCallTypeLabel(type: string): string {
    const known = ["discovery", "demo", "negotiation", "internal", "no_show", "voicemail", "other"];
    if (known.includes(type)) return tCct(type as Parameters<typeof tCct>[0]);
    return type;
  }

  function refusalReasonLabel(reason: string): string {
    const map: Record<string, string> = {
      no_show: t("refusalNoShow"),
      internal_call: t("refusalInternal"),
      low_asr_confidence: t("refusalLowAsr"),
      wrong_language: t("refusalWrongLanguage"),
      call_too_short: t("refusalTooShort"),
      voicemail: t("refusalVoicemail"),
    };
    return map[reason] ?? reason;
  }

  const rows = data?.rows ?? [];
  const refused = data?.refused ?? [];

  return (
    <div className="animate-fade-in">
      {/* Header */}
      <div className="mb-6 flex items-start justify-between">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/20 text-blue-600 font-mono">
              {t("managerView")}
            </span>
          </div>
          <p className="text-gray-500 text-sm mt-1">{t("subtitle")}</p>
        </div>

        {/* Window selector */}
        <div className="flex items-center gap-1 border border-gray-200 rounded-md p-0.5 bg-white shrink-0">
          {(["7d", "30d"] as Window[]).map((w) => (
            <button
              key={w}
              onClick={() => setWindow(w)}
              className={`px-3 py-1 text-xs font-mono rounded transition-colors ${
                window === w
                  ? "bg-surface text-ink font-medium"
                  : "text-gray-400 hover:text-gray-700"
              }`}
            >
              {w}
            </button>
          ))}
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-1 mb-4 border-b border-gray-200">
        <button
          onClick={() => setTab("queue")}
          className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors ${
            tab === "queue"
              ? "border-bronze text-bronze-deep"
              : "border-transparent text-gray-500 hover:text-gray-700"
          }`}
        >
          {t("tabQueue")}
          {!loading && rows.length > 0 && (
            <span className="ml-2 text-[10px] font-mono text-gray-400 tabular-nums">
              {rows.length}
            </span>
          )}
        </button>
        <button
          onClick={() => setTab("refused")}
          className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px transition-colors ${
            tab === "refused"
              ? "border-bronze text-bronze-deep"
              : "border-transparent text-gray-500 hover:text-gray-700"
          }`}
        >
          {t("tabRefused")}
          {!loading && refused.length > 0 && (
            <span className="ml-2 text-[10px] font-mono text-gray-400 tabular-nums">
              {refused.length}
            </span>
          )}
        </button>
      </div>

      {error ? (
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="flex items-center justify-center py-16 text-gray-400 text-sm">
              {t("loadError")}
            </div>
          </BentoCard>
        </BentoGrid>
      ) : tab === "queue" ? (
        <BentoGrid>
          <BentoCard colSpan={12}>
            {loading ? (
              <div className="space-y-3">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-14 w-full" />
                ))}
              </div>
            ) : rows.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-16 gap-2">
                <span className="text-gray-300 text-4xl">✓</span>
                <p className="text-gray-500 text-sm">{t("queueEmpty")}</p>
                <p className="text-gray-400 text-xs">{t("queueEmptyHint")}</p>
              </div>
            ) : (
              <table className="w-full">
                <thead>
                  <tr className="text-left text-xs text-gray-400 border-b border-gray-200">
                    <th className="pb-3 font-semibold w-8">#</th>
                    <th className="pb-3 font-semibold">{t("colRep")}</th>
                    <th className="pb-3 font-semibold">{t("colType")}</th>
                    <th className="pb-3 font-semibold">{t("colDate")}</th>
                    <th className="pb-3 font-semibold">{t("colDuration")}</th>
                    <th className="pb-3 font-semibold">{t("colScore")}</th>
                    <th className="pb-3 font-semibold">{t("colReason")}</th>
                    <th className="pb-3 font-semibold w-6" />
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => {
                    const callUrl = callToEventUrl(row.call_id, row.reason?.event_id);
                    return (
                      <tr
                        key={row.call_id}
                        className="border-b border-gray-100 hover:bg-gray-50 cursor-pointer transition-colors"
                        onClick={() => router.push(callUrl)}
                      >
                        <td className="py-3 text-xs font-mono text-gray-400 tabular-nums">
                          {row.rank}
                        </td>
                        <td className="py-3 text-sm text-gray-900">
                          {row.rep_name ?? "—"}
                        </td>
                        <td className="py-3 text-xs text-gray-500">
                          {classifiedCallTypeLabel(row.classified_call_type)}
                        </td>
                        <td className="py-3 text-xs font-mono text-gray-500 tabular-nums">
                          {formatCallDate(row.call_date, locale)}
                        </td>
                        <td className="py-3 text-xs font-mono text-gray-500 tabular-nums">
                          {formatDuration(row.duration_seconds)}
                        </td>
                        <td className="py-3">
                          {row.score != null ? (
                            <ScoreBadge score={row.score} />
                          ) : (
                            <span className="text-gray-400 font-mono text-xs">—</span>
                          )}
                        </td>
                        <td className="py-3 max-w-xs">
                          {row.reason ? (
                            <span className="inline-flex items-center gap-1.5 text-xs px-2 py-1 rounded bg-score-amber/10 text-score-amber font-medium">
                              <WarningTriangle width={11} height={11} strokeWidth={2} />
                              {row.reason.label}
                            </span>
                          ) : row.score != null ? (
                            <span className="text-xs text-gray-400">
                              {t("reasonLowScore")}
                            </span>
                          ) : null}
                        </td>
                        <td className="py-3 text-gray-400">
                          <NavArrowRight width={14} height={14} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </BentoCard>
        </BentoGrid>
      ) : (
        /* Refused tab */
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
              {t("refusedDescription")}
            </div>
            {loading ? (
              <div className="space-y-3">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-12 w-full" />
                ))}
              </div>
            ) : refused.length === 0 ? (
              <div className="flex items-center justify-center py-16 text-gray-400 text-sm">
                {t("refusedEmpty")}
              </div>
            ) : (
              <table className="w-full">
                <thead>
                  <tr className="text-left text-xs text-gray-400 border-b border-gray-200">
                    <th className="pb-3 font-semibold">{t("colRep")}</th>
                    <th className="pb-3 font-semibold">{t("colType")}</th>
                    <th className="pb-3 font-semibold">{t("colDate")}</th>
                    <th className="pb-3 font-semibold">{t("colDuration")}</th>
                    <th className="pb-3 font-semibold">{t("colRefusalReason")}</th>
                    <th className="pb-3 font-semibold w-6" />
                  </tr>
                </thead>
                <tbody>
                  {refused.map((row) => (
                    <tr
                      key={row.call_id}
                      className="border-b border-gray-100 hover:bg-gray-50 cursor-pointer transition-colors"
                      onClick={() => router.push(`/calls/${row.call_id}`)}
                    >
                      <td className="py-3 text-sm text-gray-900">
                        {row.rep_name ?? "—"}
                      </td>
                      <td className="py-3 text-xs text-gray-500">
                        {classifiedCallTypeLabel(row.classified_call_type)}
                      </td>
                      <td className="py-3 text-xs font-mono text-gray-500 tabular-nums">
                        {formatCallDate(row.call_date, locale)}
                      </td>
                      <td className="py-3 text-xs font-mono text-gray-500 tabular-nums">
                        {formatDuration(row.duration_seconds)}
                      </td>
                      <td className="py-3">
                        <span className="inline-flex items-center gap-1.5 text-xs px-2 py-1 rounded bg-gray-100 text-gray-600 font-medium">
                          <Prohibition width={11} height={11} strokeWidth={2} />
                          {refusalReasonLabel(row.trust.reason)}
                        </span>
                      </td>
                      <td className="py-3 text-gray-400">
                        <NavArrowRight width={14} height={14} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </BentoCard>
        </BentoGrid>
      )}
    </div>
  );
}
