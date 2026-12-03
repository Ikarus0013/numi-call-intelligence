"use client";

import { useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/app/context/AuthContext";
import { capture } from "@/app/lib/posthog";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { KpiCard } from "@/components/ui/KpiCard";
import { ScoreBadge } from "@/components/ui/ScoreBadge";
import { IssuePill } from "@/components/ui/IssuePill";
import { Skeleton } from "@/components/ui/Skeleton";
import { SortUp, SortDown, Sort, NavArrowUp, NavArrowDown } from "iconoir-react";
import { useTranslations, useLocale, useMessages } from "next-intl";

interface DashboardData {
  total_calls_this_week: number;
  avg_score: number | null;
  top_issue_tag: string | null;
  active_rep_count: number;
}

interface RepRow {
  rep_id: string;
  name: string;
  calls_this_week: number;
  avg_score: number | null;
  top_weakness: string | null;
  trend: number;
}

type SortKey = "name" | "calls_this_week" | "avg_score";

const EMPTY_DASHBOARD: DashboardData = {
  total_calls_this_week: 0,
  avg_score: null,
  top_issue_tag: null,
  active_rep_count: 0,
};

export default function DashboardPage() {
  const { isManager, token } = useAuth();
  const router = useRouter();
  const t = useTranslations("dashboard");
  const locale = useLocale();
  const messages = useMessages();
  const issueLabels = (messages?.issues ?? {}) as Record<string, string>;
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [reps, setReps] = useState<RepRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [sortBy, setSortBy] = useState<SortKey>("avg_score");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  const dashboardViewedRef = useRef(false);
  useEffect(() => {
    if (!isManager || !token) return;
    const apiUrl = process.env.NEXT_PUBLIC_API_URL;
    const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {};

    Promise.all([
      fetch(`${apiUrl}/dashboard`, { headers }),
      fetch(`${apiUrl}/reps`, { headers }),
    ])
      .then(async ([dr, rr]) => {
        if (!dr.ok || !rr.ok) throw new Error("API error");
        return Promise.all([dr.json(), rr.json()]);
      })
      .then(([d, r]) => {
        setDashboard(d);
        setReps((r as RepRow[]).map((rep) => ({ ...rep, trend: 0 })));
        if (!dashboardViewedRef.current) {
          dashboardViewedRef.current = true;
          capture("dashboard_viewed", {
            rep_count: (r as RepRow[]).length,
            total_calls_this_week: (d as DashboardData).total_calls_this_week,
          });
        }
      })
      .catch(() => {
        setDashboard(EMPTY_DASHBOARD);
        setReps([]);
      })
      .finally(() => setLoading(false));
  }, [isManager, token]);

  if (!isManager) return null;

  const handleSort = (col: SortKey) => {
    if (sortBy === col) setSortDir((d) => (d === "desc" ? "asc" : "desc"));
    else { setSortBy(col); setSortDir("desc"); }
  };

  const sortedReps = [...reps].sort((a, b) => {
    const val =
      sortBy === "name" ? a.name.localeCompare(b.name)
      : sortBy === "calls_this_week" ? a.calls_this_week - b.calls_this_week
      : (a.avg_score ?? 0) - (b.avg_score ?? 0);
    return sortDir === "desc" ? -val : val;
  });

  const colDefs: { key: SortKey; label: string }[] = [
    { key: "name", label: t("repName") },
    { key: "calls_this_week", label: t("callsThisWeek") },
    { key: "avg_score", label: t("avgScore") },
  ];

  const today = new Date().toLocaleDateString(locale === "de" ? "de-DE" : "en-US", {
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric",
  });

  if (error) {
    return (
      <div className="flex items-center justify-center h-64 text-gray-400 text-sm">
        {error}
      </div>
    );
  }

  return (
    <div className="animate-fade-in">
      <div className="mb-6 flex items-start justify-between">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
            <span className="text-xs px-2 py-0.5 rounded-full bg-blue-500/20 text-blue-600 font-mono">
              {t("managerView")}
            </span>
          </div>
          <p className="text-gray-500 text-sm mt-1">{today}</p>
        </div>
      </div>

      {/* KPI Cards */}
      <BentoGrid className="mb-4">
        {loading ? (
          <>
            {[0, 1, 2, 3].map((i) => (
              <BentoCard key={i} colSpan={3}>
                <Skeleton className="h-3 w-24 mb-3" />
                <Skeleton className="h-8 w-16" />
              </BentoCard>
            ))}
          </>
        ) : (
          <>
            <KpiCard
              title={t("totalCallsThisWeek")}
              value={dashboard?.total_calls_this_week ?? 0}
              subtitle={t("callsThisWeek")}
              colSpan={3}
            />
            <KpiCard
              title={t("avgTeamScore")}
              value={dashboard?.avg_score != null ? `${dashboard.avg_score}/100` : "—"}
              colSpan={3}
            />
            <KpiCard
              title={t("topIssue")}
              value={
                dashboard?.top_issue_tag
                  ? (issueLabels[dashboard.top_issue_tag] ?? dashboard.top_issue_tag)
                  : "—"
              }
              colSpan={3}
            />
            <KpiCard
              title={t("activeReps")}
              value={dashboard?.active_rep_count ?? 0}
              subtitle={t("withCallsThisWeek")}
              colSpan={3}
            />
          </>
        )}
      </BentoGrid>

      {/* Rep Performance Table */}
      <BentoGrid>
        <BentoCard colSpan={12}>
          <div className="text-xs text-gray-400 font-semibold uppercase tracking-wider mb-4">
            {t("repPerformance")}
          </div>

          {loading ? (
            <div className="space-y-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : reps.length === 0 ? (
            <div className="flex items-center justify-center py-16 text-gray-400 text-sm">
              {t("noCallsThisWeek")}
            </div>
          ) : (
            <table className="w-full">
              <thead>
                <tr className="text-left text-xs text-gray-400 border-b border-gray-200">
                  {colDefs.map(({ key, label }) => (
                    <th
                      key={key}
                      className="pb-3 font-semibold cursor-pointer select-none hover:text-gray-700 transition-colors"
                      onClick={() => handleSort(key)}
                    >
                      {label}{" "}
                      <span className="inline-flex text-gray-300 align-middle">
                        {sortBy === key
                          ? sortDir === "desc"
                            ? <SortDown width={12} height={12} />
                            : <SortUp width={12} height={12} />
                          : <Sort width={12} height={12} />}
                      </span>
                    </th>
                  ))}
                  <th className="pb-3 font-semibold">{t("topWeakness")}</th>
                  <th className="pb-3 font-semibold">{t("trend")}</th>
                </tr>
              </thead>
              <tbody>
                {sortedReps.map((rep) => (
                  <tr
                    key={rep.rep_id}
                    className="border-b border-gray-100 hover:bg-gray-50 cursor-pointer transition-colors"
                    onClick={() => router.push(`/calls?rep_id=${rep.rep_id}`)}
                  >
                    <td className="py-3 text-sm text-gray-900">{rep.name}</td>
                    <td className="py-3 text-sm font-mono text-gray-600">
                      {rep.calls_this_week}
                    </td>
                    <td className="py-3">
                      {rep.avg_score != null ? <ScoreBadge score={rep.avg_score} /> : <span className="text-gray-400 font-mono text-xs">—</span>}
                    </td>
                    <td className="py-3">
                      <IssuePill issue={rep.top_weakness} />
                    </td>
                    <td className="py-3">
                      <span
                        className={`text-sm font-mono ${
                          rep.trend > 0
                            ? "text-score-green"
                            : rep.trend < 0
                            ? "text-score-red"
                            : "text-gray-400"
                        }`}
                      >
                        {rep.trend > 0
                          ? <span className="inline-flex items-center gap-0.5"><NavArrowUp width={12} height={12} /> +{rep.trend}</span>
                          : rep.trend < 0
                          ? <span className="inline-flex items-center gap-0.5"><NavArrowDown width={12} height={12} /> {rep.trend}</span>
                          : "—"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </BentoCard>
      </BentoGrid>
    </div>
  );
}
