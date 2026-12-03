"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Sparks, Check, WarningTriangle } from "iconoir-react";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { IssuePill } from "@/components/ui/IssuePill";
import { Skeleton } from "@/components/ui/Skeleton";

interface PracticeSessionRow {
  id: string;
  persona_role: string | null;
  persona_industry: string | null;
  difficulty: string | null;
  status: string;
  overall_score: number | null;
  created_at: string | null;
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

interface SessionDetail {
  id: string;
  status: string;
  coaching: Coaching | null;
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

function formatSessionLabel(s: PracticeSessionRow): string {
  const date = s.created_at
    ? new Date(s.created_at).toLocaleDateString("de-DE", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
      })
    : "—";
  const persona = [s.persona_role, s.persona_industry].filter(Boolean).join(", ");
  return persona ? `${date} · ${persona}` : date;
}

export default function PracticeInsightsPage() {
  const { token } = useAuth();
  const t = useTranslations("practice");
  const tCallDetail = useTranslations("callDetail");

  const [sessions, setSessions] = useState<PracticeSessionRow[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<SessionDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const apiUrl = process.env.NEXT_PUBLIC_API_URL;

  useEffect(() => {
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    fetch(`${apiUrl}/practice/sessions`, { headers })
      .then(async (r) => {
        if (!r.ok) {
          setSessions([]);
          return;
        }
        const data = await r.json();
        const rows: PracticeSessionRow[] = data.sessions ?? [];
        setSessions(rows);
        const latestCompleted = rows.find(
          (s) => s.status === "completed" && s.overall_score != null,
        );
        if (latestCompleted) setSelectedId(latestCompleted.id);
      })
      .catch(() => setSessions([]))
      .finally(() => setLoadingSessions(false));
  }, [apiUrl, token]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    setLoadingDetail(true);
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};
    fetch(`${apiUrl}/practice/sessions/${selectedId}`, { headers })
      .then(async (r) => {
        if (!r.ok) {
          setDetail(null);
          return;
        }
        const data: SessionDetail = await r.json();
        setDetail(data);
      })
      .catch(() => setDetail(null))
      .finally(() => setLoadingDetail(false));
  }, [apiUrl, selectedId, token]);

  const completedSessions = sessions.filter(
    (s) => s.status === "completed" && s.overall_score != null,
  );

  if (loadingSessions) {
    return (
      <div className="animate-fade-in">
        <div className="flex items-center gap-2 mb-6">
          <Sparks width={16} height={16} className="text-blue-500" />
          <h1 className="text-[15px] font-medium text-gray-900">{t("insights")}</h1>
        </div>
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="space-y-3">
              <Skeleton className="h-6 w-1/3" />
              <Skeleton className="h-20 w-full" />
            </div>
          </BentoCard>
        </BentoGrid>
      </div>
    );
  }

  if (completedSessions.length === 0) {
    return (
      <div className="animate-fade-in">
        <div className="flex items-center gap-2 mb-6">
          <Sparks width={16} height={16} className="text-blue-500" />
          <h1 className="text-[15px] font-medium text-gray-900">{t("insights")}</h1>
        </div>
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="flex flex-col items-center justify-center py-16 gap-3 text-center">
              <div className="w-10 h-10 rounded-full bg-blue-50 flex items-center justify-center">
                <Sparks width={18} height={18} className="text-blue-500" />
              </div>
              <p className="text-sm text-gray-500 max-w-sm">
                {t("insightsNoSessionsState")}
              </p>
              <Link
                href="/practice/new"
                className="text-sm bg-blue-500 hover:bg-blue-600 text-white px-4 py-2 rounded transition-colors"
              >
                {t("insightsNoSessionsCta")}
              </Link>
            </div>
          </BentoCard>
        </BentoGrid>
      </div>
    );
  }

  const coaching = detail?.coaching ?? null;

  return (
    <div className="animate-fade-in">
      <div className="flex items-center justify-between mb-6 gap-4 flex-wrap">
        <div className="flex items-center gap-2">
          <Sparks width={16} height={16} className="text-blue-500" />
          <h1 className="text-[15px] font-medium text-gray-900">{t("insights")}</h1>
        </div>
        {completedSessions.length > 1 && selectedId && (
          <label className="flex items-center gap-2 text-xs text-gray-500">
            <span>{t("sessionPickerLabel")}</span>
            <select
              value={selectedId}
              onChange={(e) => setSelectedId(e.target.value)}
              className="border border-gray-200 rounded px-2 py-1 text-xs text-gray-700 bg-white focus:outline-none focus:border-blue-400"
            >
              {completedSessions.map((s) => (
                <option key={s.id} value={s.id}>
                  {formatSessionLabel(s)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      {loadingDetail || !coaching ? (
        <BentoGrid>
          <BentoCard colSpan={12}>
            <div className="space-y-3">
              <Skeleton className="h-6 w-1/3" />
              <Skeleton className="h-24 w-full" />
            </div>
          </BentoCard>
        </BentoGrid>
      ) : (
        <>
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
                <ScorePill
                  label={tCallDetail("objectionHandling")}
                  score={coaching.objection_handling_score}
                />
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

          {selectedId && (
            <div className="flex gap-3">
              <Link
                href={`/practice/${selectedId}`}
                className="text-sm border border-gray-200 text-gray-600 hover:bg-gray-50 px-4 py-2 rounded transition-colors"
              >
                {t("viewSessionDetail")}
              </Link>
              <Link
                href="/practice/new"
                className="text-sm bg-blue-500 hover:bg-blue-600 text-white px-4 py-2 rounded transition-colors"
              >
                {t("startNewSession")}
              </Link>
            </div>
          )}
        </>
      )}
    </div>
  );
}
