"use client";

import { useState, useEffect } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { BentoGrid } from "@/components/layout/BentoGrid";
import { BentoCard } from "@/components/layout/BentoCard";
import { KpiCard } from "@/components/ui/KpiCard";
import { IssuePill } from "@/components/ui/IssuePill";
import { ScoreBadge } from "@/components/ui/ScoreBadge";
import { Skeleton } from "@/components/ui/Skeleton";
import {
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from "recharts";

interface TrendPoint {
  date: string;
  overall: number;
  discovery: number;
  objection_handling: number;
}

interface WeakTag {
  tag: string;
  count: number;
}

interface SkillAverages {
  overall: number | null;
  discovery: number | null;
  objection_handling: number | null;
}

interface PerformanceData {
  rep_id: string;
  rep_name: string;
  score_trend: TrendPoint[];
  skill_averages: SkillAverages;
  weak_tags: WeakTag[];
  streak_weeks: number;
  total_calls: number;
  calls_this_week: number;
}

type FilterPeriod = "week" | "month" | "all";

function filterTrend(trend: TrendPoint[], period: FilterPeriod): TrendPoint[] {
  if (period === "all") return trend;
  const now = new Date();
  const cutoff = new Date(now);
  if (period === "week") cutoff.setDate(now.getDate() - 7);
  else cutoff.setMonth(now.getMonth() - 1);
  return trend.filter((p) => new Date(p.date) >= cutoff);
}

export default function PerformancePage() {
  const t = useTranslations("performance");
  const { isManager, token } = useAuth();
  const router = useRouter();
  const [data, setData] = useState<PerformanceData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [period, setPeriod] = useState<FilterPeriod>("month");

  useEffect(() => {
    if (isManager) {
      router.replace("/dashboard");
      return;
    }
    if (!token) return;
    fetch(`${process.env.NEXT_PUBLIC_API_URL}/performance`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then(setData)
      .catch(() => setError(true))
      .finally(() => setLoading(false));
  }, [token, isManager, router]);

  if (isManager) return null;

  const trend = data ? filterTrend(data.score_trend, period) : [];
  const avgOverall = data?.skill_averages.overall;

  function trendLabel(trend: TrendPoint[]): string {
    if (trend.length < 2) return "";
    const last = trend[trend.length - 1].overall;
    const prev = trend[trend.length - 2].overall;
    const diff = last - prev;
    if (diff > 0) return t("trendUp", { diff });
    if (diff < 0) return t("trendDown", { diff });
    return t("trendFlat");
  }

  function trendLabelColor(trend: TrendPoint[]): string {
    if (trend.length < 2) return "text-gray-400";
    const diff = trend[trend.length - 1].overall - trend[trend.length - 2].overall;
    if (diff > 0) return "text-score-green";
    if (diff < 0) return "text-score-red";
    return "text-gray-400";
  }

  return (
    <div className="animate-fade-in">
      <div className="mb-6 flex items-center justify-between">
        <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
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
              {p === "week" ? t("thisWeek") : p === "month" ? t("thisMonth") : t("all")}
            </button>
          ))}
        </div>
      </div>

      {error && (
        <div className="mb-4 px-4 py-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-600">
          {t("loadError")}
        </div>
      )}

      {/* KPI Row */}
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
            <KpiCard title={t("totalCalls")} value={data?.total_calls ?? 0} colSpan={4} />
            <KpiCard title={t("callsThisWeek")} value={data?.calls_this_week ?? 0} colSpan={4} />
            <KpiCard
              title={t("uploadStreak")}
              value={
                data
                  ? `${data.streak_weeks} ${data.streak_weeks !== 1 ? t("weeks") : t("week")}`
                  : "—"
              }
              colSpan={4}
            />
          </>
        )}
      </BentoGrid>

      {/* Score + Skill Row */}
      <BentoGrid className="mb-4">
        {loading ? (
          <>
            <BentoCard colSpan={8}>
              <Skeleton className="h-3 w-24 mb-3" />
              <Skeleton className="h-16 w-24" />
            </BentoCard>
            <BentoCard colSpan={4}>
              <Skeleton className="h-3 w-24 mb-3" />
              <Skeleton className="h-8 w-16 mb-2" />
              <Skeleton className="h-8 w-16" />
            </BentoCard>
          </>
        ) : (
          <>
            <BentoCard colSpan={8}>
              <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-3">
                {t("overallAvgScore")}
              </p>
              {avgOverall !== null && avgOverall !== undefined ? (
                <div className="flex items-end gap-3">
                  <span className="text-5xl font-semibold text-gray-900 font-mono">
                    {avgOverall}
                  </span>
                  <span className="text-sm text-gray-400 mb-1.5">/ 100</span>
                  {trend.length >= 2 && (
                    <span className={`text-sm mb-1.5 font-medium ${trendLabelColor(trend)}`}>
                      {trendLabel(trend)}
                    </span>
                  )}
                </div>
              ) : (
                <p className="text-gray-400 text-sm">{t("noScoredCalls")}</p>
              )}
            </BentoCard>
            <BentoCard colSpan={4}>
              <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-3">
                {t("skillBreakdown")}
              </p>
              <div className="space-y-3">
                <div>
                  <p className="text-xs text-gray-400 mb-1">{t("avgDiscovery")}</p>
                  {data?.skill_averages.discovery != null ? (
                    <ScoreBadge score={data.skill_averages.discovery} size="md" />
                  ) : (
                    <span className="text-gray-400 font-mono text-xs">—</span>
                  )}
                </div>
                <div>
                  <p className="text-xs text-gray-400 mb-1">{t("avgObjectionHandling")}</p>
                  {data?.skill_averages.objection_handling != null ? (
                    <ScoreBadge score={data.skill_averages.objection_handling} size="md" />
                  ) : (
                    <span className="text-gray-400 font-mono text-xs">—</span>
                  )}
                </div>
              </div>
            </BentoCard>
          </>
        )}
      </BentoGrid>

      {/* Score Trend Chart */}
      <BentoGrid className="mb-4">
        <BentoCard colSpan={12}>
          <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-4">
            {t("scoreTrend")}
          </p>
          {loading ? (
            <Skeleton className="h-48 w-full" />
          ) : trend.length === 0 ? (
            <div className="flex items-center justify-center h-48 text-gray-400 text-sm">
              {t("noScoredCallsInPeriod")}
            </div>
          ) : (
            <ResponsiveContainer width="100%" height={200}>
              <LineChart
                data={trend}
                margin={{ top: 4, right: 16, left: -16, bottom: 0 }}
                accessibilityLayer={false}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="#f0f0f0" />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 11, fill: "#9ca3af" }}
                  tickFormatter={(v: string) => {
                    const d = new Date(v);
                    return `${d.getMonth() + 1}/${d.getDate()}`;
                  }}
                />
                <YAxis domain={[0, 100]} tick={{ fontSize: 11, fill: "#9ca3af" }} />
                <Tooltip
                  contentStyle={{
                    fontSize: 12,
                    borderRadius: 8,
                    border: "1px solid #e5e7eb",
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="overall"
                  stroke="#3b82f6"
                  strokeWidth={2}
                  dot={{ r: 3, fill: "#3b82f6" }}
                  activeDot={{ r: 5 }}
                  name={t("trendOverall")}
                />
                <Line
                  type="monotone"
                  dataKey="discovery"
                  stroke="#10b981"
                  strokeWidth={1.5}
                  dot={false}
                  name={t("trendDiscovery")}
                  strokeDasharray="4 2"
                />
                <Line
                  type="monotone"
                  dataKey="objection_handling"
                  stroke="#f59e0b"
                  strokeWidth={1.5}
                  dot={false}
                  name={t("trendObjectionHandling")}
                  strokeDasharray="4 2"
                />
              </LineChart>
            </ResponsiveContainer>
          )}
        </BentoCard>
      </BentoGrid>

      {/* Weaknesses + Recent Calls */}
      <BentoGrid>
        {/* Top Weaknesses */}
        <BentoCard colSpan={6}>
          <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-4">
            {t("topWeaknesses")}
          </p>
          {loading ? (
            <div className="space-y-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-6 w-full" />
              ))}
            </div>
          ) : !data || data.weak_tags.length === 0 ? (
            <p className="text-gray-400 text-sm">{t("noIssues")}</p>
          ) : (
            <div className="space-y-2.5">
              {data.weak_tags.map(({ tag, count }) => {
                const maxCount = data.weak_tags[0]?.count ?? 1;
                const pct = Math.round((count / maxCount) * 100);
                return (
                  <div key={tag} className="flex items-center gap-3">
                    <IssuePill issue={tag} />
                    <div className="flex-1 bg-gray-100 rounded-full h-1.5 overflow-hidden">
                      <div
                        className="bg-score-red h-1.5 rounded-full"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                    <span className="text-xs text-gray-400 font-mono w-4 text-right">{count}</span>
                  </div>
                );
              })}
            </div>
          )}
        </BentoCard>

        {/* Recent Calls */}
        <BentoCard colSpan={6}>
          <p className="text-xs text-gray-400 font-medium uppercase tracking-wider mb-4">
            {t("recentCalls")}
          </p>
          {loading ? (
            <div className="space-y-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-8 w-full" />
              ))}
            </div>
          ) : !data || data.score_trend.length === 0 ? (
            <p className="text-gray-400 text-sm">{t("noScoredCalls")}</p>
          ) : (
            <div className="space-y-1">
              {[...data.score_trend]
                .reverse()
                .slice(0, 5)
                .map((point, i) => (
                  <div
                    key={i}
                    className="flex items-center justify-between py-2 border-b border-gray-100 last:border-0"
                  >
                    <span className="text-sm font-mono text-gray-600">{point.date}</span>
                    <ScoreBadge score={point.overall} size="sm" />
                  </div>
                ))}
            </div>
          )}
        </BentoCard>
      </BentoGrid>
    </div>
  );
}
