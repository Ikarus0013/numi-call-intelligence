"use client";

// NUM-1329: pilot observability mini-dashboard. "When testers hit a failure we
// should see it before they tell us." Reads the workspace-scoped
// /meetings-metrics rollup (manager/owner-only on the backend too) and shows,
// at a glance: meetings processed/day, outcome mix by terminal status, language
// mix, diarization degradation, processing latency, and the most recent
// failures with their reasons.
//
// Scope note: this board is the caller's OWN workspace only — the same scoping
// every other meeting surface uses. Cross-workspace "before they tell us"
// alerting is Sentry's job (wired into the meeting pipeline error path, same
// ticket), not a cross-tenant data endpoint.

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";
import {
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from "recharts";

interface Metrics {
  window_days: number;
  generated_at: string;
  totals: {
    meetings: number;
    terminal: number;
    in_flight: number;
    failures: number;
    diarization_degraded: number;
    failure_rate: number | null;
    degraded_rate: number | null;
  };
  meetings_per_day: { date: string; count: number }[];
  status_breakdown: Record<string, number>;
  language_mix: Record<string, number>;
  latency_seconds: {
    count: number;
    median: number | null;
    p95: number | null;
    max: number | null;
  };
  recent_failures: {
    meeting_id: string;
    title: string | null;
    status: string;
    error_reason: string | null;
    language: string | null;
    created_at: string | null;
  }[];
}

const STATUS_META: Record<string, { label: string; color: string }> = {
  done: { label: "Ready", color: "#3F6B4F" },
  error: { label: "Failed", color: "#9B3D2E" },
  no_speech: { label: "No speech", color: "#9A6B2F" },
  transcribing: { label: "Transcribing", color: "#B07540" },
  summarizing: { label: "Summarizing", color: "#B07540" },
  pending: { label: "Queued", color: "#8A8175" },
};

const WINDOWS = [7, 14, 30];

function pct(v: number | null): string {
  if (v == null) return "—";
  return `${Math.round(v * 100)}%`;
}

function secs(v: number | null): string {
  if (v == null) return "—";
  if (v < 60) return `${Math.round(v)}s`;
  return `${Math.floor(v / 60)}m ${Math.round(v % 60)}s`;
}

function relTime(iso: string | null): string {
  if (!iso) return "—";
  const then = new Date(iso).getTime();
  const mins = Math.round((Date.now() - then) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.round(hrs / 24)}d ago`;
}

function StatTile({
  label,
  value,
  sub,
  tone = "ink",
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: "ink" | "bad" | "warn";
}) {
  const valueColor =
    tone === "bad" ? "text-[#9B3D2E]" : tone === "warn" ? "text-[#9A6B2F]" : "text-ink";
  return (
    <div className="rounded-lg border border-line bg-white px-4 py-3">
      <div className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">
        {label}
      </div>
      <div className={`mt-1 text-2xl font-semibold tabular-nums ${valueColor}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-ink-soft">{sub}</div>}
    </div>
  );
}

function CategoryBars({
  title,
  data,
  colorFor,
  labelFor,
}: {
  title: string;
  data: [string, number][];
  colorFor: (key: string) => string;
  labelFor: (key: string) => string;
}) {
  const total = data.reduce((s, [, n]) => s + n, 0);
  const max = Math.max(1, ...data.map(([, n]) => n));
  return (
    <div className="rounded-lg border border-line bg-white p-4">
      <h2 className="text-sm font-semibold text-ink">{title}</h2>
      {data.length === 0 ? (
        <p className="mt-3 text-xs text-ink-faint">No data in this window.</p>
      ) : (
        <div className="mt-3 space-y-2">
          {data.map(([key, n]) => (
            <div key={key} className="flex items-center gap-3">
              <div className="w-24 shrink-0 truncate text-xs text-ink-soft" title={labelFor(key)}>
                {labelFor(key)}
              </div>
              <div className="h-3 flex-1 overflow-hidden rounded-full bg-surface">
                <div
                  className="h-full rounded-full"
                  style={{ width: `${(n / max) * 100}%`, backgroundColor: colorFor(key) }}
                />
              </div>
              <div className="w-16 shrink-0 text-right text-xs tabular-nums text-ink-soft">
                {n}
                {total > 0 && (
                  <span className="ml-1 text-ink-faint">({Math.round((n / total) * 100)}%)</span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function PilotDashboardPage() {
  const { token, isManager } = useAuth();
  const [days, setDays] = useState(14);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const res = await apiFetch(`/meetings-metrics?days=${days}`, { token });
      if (res.status === 403) {
        setError("forbidden");
        return;
      }
      if (!res.ok) {
        setError(`Failed to load metrics (${res.status}).`);
        return;
      }
      setMetrics(await res.json());
      setError(null);
    } catch {
      setError("Network error loading metrics.");
    } finally {
      setLoading(false);
    }
  }, [token, days]);

  // Initial load + 30s auto-refresh so a failure surfaces without a manual
  // reload. Cleared on unmount / window change.
  useEffect(() => {
    setLoading(true);
    load();
    const id = setInterval(load, 30_000);
    return () => clearInterval(id);
  }, [load]);

  if (!isManager) {
    return (
      <div className="mx-auto max-w-2xl py-16 text-center">
        <h1 className="text-lg font-semibold text-ink">Pilot health</h1>
        <p className="mt-2 text-sm text-ink-soft">
          This board aggregates the whole workspace and is limited to managers.
        </p>
        <Link href="/meetings" className="mt-4 inline-block text-sm text-bronze-deep underline">
          Back to meetings
        </Link>
      </div>
    );
  }

  const t = metrics?.totals;

  return (
    <div className="mx-auto max-w-5xl">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-ink">Pilot health</h1>
          <p className="mt-0.5 text-sm text-ink-soft">
            Meeting pipeline observability for this workspace.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-md border border-line bg-white p-0.5">
            {WINDOWS.map((w) => (
              <button
                key={w}
                onClick={() => setDays(w)}
                className={`rounded px-2.5 py-1 text-xs font-medium transition ${
                  days === w ? "bg-surface text-ink" : "text-ink-faint hover:text-ink-soft"
                }`}
              >
                {w}d
              </button>
            ))}
          </div>
        </div>
      </div>

      {error === "forbidden" ? (
        <p className="mt-8 text-sm text-ink-soft">Manager access required.</p>
      ) : error ? (
        <div className="mt-8 rounded-lg border border-[#9B3D2E]/30 bg-[#9B3D2E]/5 p-4 text-sm text-[#9B3D2E]">
          {error}
        </div>
      ) : loading && !metrics ? (
        <p className="mt-8 text-sm text-ink-faint">Loading metrics…</p>
      ) : metrics && t ? (
        <div className="mt-5 space-y-5">
          {/* KPI row */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <StatTile label="Meetings" value={String(t.meetings)} sub={`last ${metrics.window_days}d`} />
            <StatTile
              label="Failures"
              value={String(t.failures)}
              sub={`${pct(t.failure_rate)} of finished`}
              tone={t.failures > 0 ? "bad" : "ink"}
            />
            <StatTile label="In flight" value={String(t.in_flight)} sub="still processing" />
            <StatTile
              label="Diarization degraded"
              value={String(t.diarization_degraded)}
              sub={`${pct(t.degraded_rate)} of finished`}
              tone={t.diarization_degraded > 0 ? "warn" : "ink"}
            />
          </div>

          {/* Meetings per day */}
          <div className="rounded-lg border border-line bg-white p-4">
            <h2 className="text-sm font-semibold text-ink">Meetings processed / day</h2>
            <div className="mt-3">
              <ResponsiveContainer width="100%" height={180}>
                <BarChart data={metrics.meetings_per_day} margin={{ top: 4, right: 8, left: -20, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#EFEBE3" vertical={false} />
                  <XAxis
                    dataKey="date"
                    tick={{ fontSize: 10, fill: "#8A8175" }}
                    tickFormatter={(d: string) => d.slice(5)}
                    interval="preserveStartEnd"
                  />
                  <YAxis allowDecimals={false} tick={{ fontSize: 10, fill: "#8A8175" }} />
                  <Tooltip
                    contentStyle={{ fontSize: 12, borderRadius: 8, border: "1px solid #E5E0D8" }}
                    labelStyle={{ color: "#1B1814" }}
                  />
                  <Bar dataKey="count" fill="#B07540" radius={[3, 3, 0, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Breakdowns */}
          <div className="grid gap-3 md:grid-cols-2">
            <CategoryBars
              title="Outcomes by status"
              data={Object.entries(metrics.status_breakdown).sort((a, b) => b[1] - a[1])}
              colorFor={(k) => STATUS_META[k]?.color ?? "#8A8175"}
              labelFor={(k) => STATUS_META[k]?.label ?? k}
            />
            <CategoryBars
              title="Language mix"
              data={Object.entries(metrics.language_mix).sort((a, b) => b[1] - a[1])}
              colorFor={() => "#B07540"}
              labelFor={(k) => (k === "unknown" ? "Unknown" : k.toUpperCase())}
            />
          </div>

          {/* Latency */}
          <div className="rounded-lg border border-line bg-white p-4">
            <h2 className="text-sm font-semibold text-ink">Processing latency</h2>
            <p className="mt-0.5 text-xs text-ink-faint">
              Upload → done, across {metrics.latency_seconds.count} completed meeting
              {metrics.latency_seconds.count === 1 ? "" : "s"}.
            </p>
            <div className="mt-3 grid grid-cols-3 gap-3">
              <StatTile label="Median" value={secs(metrics.latency_seconds.median)} />
              <StatTile label="p95" value={secs(metrics.latency_seconds.p95)} />
              <StatTile label="Max" value={secs(metrics.latency_seconds.max)} />
            </div>
          </div>

          {/* Recent failures */}
          <div className="rounded-lg border border-line bg-white p-4">
            <h2 className="text-sm font-semibold text-ink">Recent failures</h2>
            {metrics.recent_failures.length === 0 ? (
              <p className="mt-3 text-xs text-ink-faint">
                No failures in this window. 🎉
              </p>
            ) : (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="text-ink-faint">
                    <tr className="border-b border-line">
                      <th className="pb-2 pr-3 font-medium">Meeting</th>
                      <th className="pb-2 pr-3 font-medium">Status</th>
                      <th className="pb-2 pr-3 font-medium">Reason</th>
                      <th className="pb-2 pr-3 font-medium">Lang</th>
                      <th className="pb-2 font-medium">When</th>
                    </tr>
                  </thead>
                  <tbody>
                    {metrics.recent_failures.map((f) => (
                      <tr key={f.meeting_id} className="border-b border-line/60 last:border-0">
                        <td className="py-2 pr-3">
                          <Link
                            href={`/meetings/${f.meeting_id}`}
                            className="text-bronze-deep underline decoration-transparent hover:decoration-inherit"
                          >
                            {f.title || "Untitled"}
                          </Link>
                        </td>
                        <td className="py-2 pr-3">
                          <span
                            className="inline-block rounded-full px-2 py-0.5 text-[11px] font-medium"
                            style={{
                              color: STATUS_META[f.status]?.color ?? "#8A8175",
                              backgroundColor: `${STATUS_META[f.status]?.color ?? "#8A8175"}14`,
                            }}
                          >
                            {STATUS_META[f.status]?.label ?? f.status}
                          </span>
                        </td>
                        <td className="max-w-[16rem] truncate py-2 pr-3 text-ink-soft" title={f.error_reason ?? ""}>
                          {f.error_reason || "—"}
                        </td>
                        <td className="py-2 pr-3 text-ink-soft">
                          {f.language ? f.language.toUpperCase() : "—"}
                        </td>
                        <td className="py-2 text-ink-faint">{relTime(f.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <p className="pt-1 text-[11px] text-ink-faint">
            Auto-refreshes every 30s · generated {relTime(metrics.generated_at)}. Global failure
            alerting runs through Sentry on the meeting pipeline.
          </p>
        </div>
      ) : null}
    </div>
  );
}
