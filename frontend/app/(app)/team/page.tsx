"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  FormEvent,
  MouseEvent as ReactMouseEvent,
} from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  Plus,
  Xmark,
  Refresh,
  Trash,
  WarningTriangle,
  Search,
  Check,
} from "iconoir-react";
import { useAuth } from "@/app/context/AuthContext";
import { Skeleton } from "@/components/ui/Skeleton";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type InviteStatus = "active" | "expired" | "accepted" | "revoked";

interface RepUser {
  id: string;
  name: string;
  email: string;
  is_active: boolean;
  call_count?: number;
  last_active?: string | null;
  created_at?: string | null;
}

interface RepMetric {
  rep_id: string;
  avg_score: number | null;
  top_weakness: string | null;
}

interface WeekPoint {
  week: string;
  calls: number;
  avg_score: number | null;
}

interface Invite {
  id: string;
  email: string;
  role: "rep" | "manager";
  status: InviteStatus;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

type SortKey =
  | "name_asc"
  | "name_desc"
  | "calls_desc"
  | "calls_asc"
  | "score_desc"
  | "score_asc"
  | "last_active";

type FilterKey = "all" | "active" | "inactive" | "pending";

interface DerivedRep extends RepUser {
  calls7d: number;
  avgScore4w: number | null;
  topWeakness: string | null;
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function TeamPage() {
  const t = useTranslations("team");
  const tCommon = useTranslations("common");
  const router = useRouter();
  const { isManager, authFetch, initializing } = useAuth();

  const [reps, setReps] = useState<RepUser[]>([]);
  const [metricsById, setMetricsById] = useState<Record<string, RepMetric>>({});
  const [trendById, setTrendById] = useState<Record<string, WeekPoint[]>>({});
  const [invites, setInvites] = useState<Invite[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  // Controls
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<FilterKey>("all");
  const [sort, setSort] = useState<SortKey>("name_asc");

  // Invite modal
  const [showModal, setShowModal] = useState(false);
  const [formEmail, setFormEmail] = useState("");
  const [formRole, setFormRole] = useState<"rep" | "manager">("rep");
  const [formError, setFormError] = useState("");
  const [formSubmitting, setFormSubmitting] = useState(false);

  // Per-row busy state
  const [busyInviteId, setBusyInviteId] = useState<string | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  // -------- Manager-only guard --------
  useEffect(() => {
    if (initializing) return;
    if (!isManager) router.replace("/dashboard");
  }, [initializing, isManager, router]);

  // -------- Fetch all four sources in parallel --------
  const fetchAll = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [usersSettled, repsSettled, trendSettled, invitesSettled] =
        await Promise.allSettled([
          authFetch(`${API}/users`),
          authFetch(`${API}/reps`),
          authFetch(`${API}/reps/score-trend?weeks=4`),
          authFetch(`${API}/api/invites?status=all`),
        ]);

      // Primary endpoints — failure means we can't render the table at all.
      if (usersSettled.status !== "fulfilled" || invitesSettled.status !== "fulfilled") {
        throw new Error("load_failed");
      }
      const usersRes = usersSettled.value;
      const invitesRes = invitesSettled.value;
      const repsRes = repsSettled.status === "fulfilled" ? repsSettled.value : null;
      const trendRes = trendSettled.status === "fulfilled" ? trendSettled.value : null;

      if (
        usersRes.status === 403 ||
        invitesRes.status === 403 ||
        repsRes?.status === 403
      ) {
        router.replace("/dashboard");
        return;
      }
      if (!usersRes.ok || !invitesRes.ok) throw new Error("load_failed");

      const usersData = (await usersRes.json()) as RepUser[];
      const repsData =
        repsRes && repsRes.ok ? ((await repsRes.json()) as RepMetric[]) : [];
      const trendData =
        trendRes && trendRes.ok
          ? ((await trendRes.json()) as {
              reps?: Array<{ rep_id: string; weekly: WeekPoint[] }>;
            })
          : { reps: [] };
      const invitesData = (await invitesRes.json()) as Invite[];

      const mById: Record<string, RepMetric> = {};
      for (const m of repsData) mById[m.rep_id] = m;
      const tById: Record<string, WeekPoint[]> = {};
      for (const r of trendData.reps ?? []) tById[r.rep_id] = r.weekly;

      setReps(usersData);
      setMetricsById(mById);
      setTrendById(tById);
      setInvites(invitesData);
    } catch {
      setLoadError(tCommon("genericError"));
    } finally {
      setLoading(false);
    }
  }, [authFetch, router, tCommon]);

  useEffect(() => {
    if (initializing || !isManager) return;
    fetchAll();
  }, [initializing, isManager, fetchAll]);

  // -------- Derive per-rep metrics --------
  const derivedReps: DerivedRep[] = useMemo(() => {
    return reps.map((rep) => {
      const trend = trendById[rep.id] ?? [];
      const last = trend.length > 0 ? trend[trend.length - 1] : null;
      const calls7d = last?.calls ?? 0;
      const scores = trend
        .map((w) => w.avg_score)
        .filter((s): s is number => s !== null);
      const avgScore4w =
        scores.length > 0
          ? Math.round(scores.reduce((a, b) => a + b, 0) / scores.length)
          : metricsById[rep.id]?.avg_score ?? null;
      const topWeakness = metricsById[rep.id]?.top_weakness ?? null;
      return { ...rep, calls7d, avgScore4w, topWeakness };
    });
  }, [reps, trendById, metricsById]);

  // -------- Filter + search reps --------
  const filteredReps: DerivedRep[] = useMemo(() => {
    if (filter === "pending") return [];
    let list = derivedReps;
    if (filter === "active") list = list.filter((r) => r.is_active);
    if (filter === "inactive") list = list.filter((r) => !r.is_active);
    const q = search.trim().toLowerCase();
    if (q)
      list = list.filter(
        (r) => r.name.toLowerCase().includes(q) || r.email.toLowerCase().includes(q),
      );
    return [...list].sort((a, b) => compareReps(a, b, sort));
  }, [derivedReps, filter, search, sort]);

  // -------- Filter + search pending invites --------
  const pendingInvites: Invite[] = useMemo(() => {
    if (filter === "active" || filter === "inactive") return [];
    let list = invites.filter((i) => i.status !== "accepted");
    const q = search.trim().toLowerCase();
    if (q) list = list.filter((i) => i.email.toLowerCase().includes(q));
    return [...list].sort((a, b) => a.email.localeCompare(b.email));
  }, [invites, filter, search]);

  const repCount = derivedReps.length;
  const pendingCount = invites.filter((i) => i.status !== "accepted").length;
  const visibleRows = filteredReps.length + pendingInvites.length;

  // -------- Invite flow --------
  function openInviteModal() {
    setFormEmail("");
    setFormRole("rep");
    setFormError("");
    setShowModal(true);
  }
  function closeInviteModal() {
    setShowModal(false);
    setFormError("");
  }
  async function handleInviteSubmit(e: FormEvent) {
    e.preventDefault();
    const email = formEmail.trim().toLowerCase();
    if (!email) {
      setFormError(t("emailRequired"));
      return;
    }
    setFormSubmitting(true);
    setFormError("");
    try {
      const res = await authFetch(`${API}/api/invites`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email, role: formRole }),
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        setFormError(data.detail || tCommon("genericError"));
        return;
      }
      closeInviteModal();
      await fetchAll();
    } catch {
      setFormError(tCommon("genericError"));
    } finally {
      setFormSubmitting(false);
    }
  }
  async function handleResend(invite: Invite) {
    setBusyInviteId(invite.id);
    try {
      const res = await authFetch(`${API}/api/invites`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: invite.email, role: invite.role }),
      });
      if (res.ok) await fetchAll();
    } finally {
      setBusyInviteId(null);
    }
  }
  async function handleRevoke(invite: Invite) {
    if (!confirm(t("confirmRevoke", { email: invite.email }))) return;
    setBusyInviteId(invite.id);
    try {
      const res = await authFetch(`${API}/api/invites/${invite.id}`, {
        method: "DELETE",
      });
      if (res.ok) await fetchAll();
    } finally {
      setBusyInviteId(null);
    }
  }
  async function handleToggleActive(rep: RepUser) {
    setTogglingId(rep.id);
    try {
      const res = await authFetch(`${API}/users/${rep.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: !rep.is_active }),
      });
      if (res.ok) {
        const updated = (await res.json()) as RepUser;
        setReps((prev) =>
          prev.map((u) => (u.id === updated.id ? { ...u, ...updated } : u)),
        );
      }
    } finally {
      setTogglingId(null);
    }
  }

  // -------- Render --------
  if (initializing || !isManager) return null;

  const showEmpty = !loading && !loadError && repCount === 0 && pendingCount === 0;
  const showNoResults =
    !loading && !loadError && (repCount > 0 || pendingCount > 0) && visibleRows === 0;

  return (
    <div className="animate-fade-in">
      {/* Header */}
      <div className="mb-6 flex items-start justify-between">
        <div>
          <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
          <p className="text-gray-500 text-sm mt-1">{t("subtitle")}</p>
        </div>
        <button
          onClick={openInviteModal}
          className="flex items-center gap-2 bg-blue-600 hover:bg-blue-500 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium"
        >
          <Plus width={14} height={14} />
          {t("inviteRep")}
        </button>
      </div>

      {/* Controls (hidden while loading / on empty / on error) */}
      {!loading && !loadError && !showEmpty && (
        <div className="flex flex-wrap items-center gap-3 mb-4">
          <div className="relative flex-1 min-w-48">
            <Search
              className="absolute left-3 top-1/2 -translate-y-1/2 text-gray-400"
              width={14}
              height={14}
            />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={t("searchPlaceholder")}
              className="w-full pl-8 pr-3 py-1.5 text-sm border border-gray-200 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500 transition"
            />
          </div>

          <div
            role="tablist"
            aria-label={t("filterAll")}
            className="flex items-center gap-1 bg-gray-100 rounded-md p-0.5"
          >
            {(
              [
                { key: "all", label: t("filterAll") },
                { key: "active", label: t("filterActive") },
                { key: "inactive", label: t("filterInactive") },
                { key: "pending", label: t("filterPending") },
              ] as Array<{ key: FilterKey; label: string }>
            ).map((f) => (
              <button
                key={f.key}
                role="tab"
                aria-selected={filter === f.key}
                onClick={() => setFilter(f.key)}
                className={`text-xs px-3 py-1 rounded transition-colors ${
                  filter === f.key
                    ? "bg-white text-gray-900 shadow-sm font-medium"
                    : "text-gray-500 hover:text-gray-700"
                }`}
              >
                {f.label}
              </button>
            ))}
          </div>

          <label className="sr-only" htmlFor="team-sort">
            {t("sortLabel")}
          </label>
          <select
            id="team-sort"
            value={sort}
            onChange={(e) => setSort(e.target.value as SortKey)}
            className="text-sm border border-gray-200 rounded-md px-2.5 py-1.5 text-gray-600 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500 transition bg-white"
          >
            <option value="name_asc">{t("sortNameAsc")}</option>
            <option value="name_desc">{t("sortNameDesc")}</option>
            <option value="calls_desc">{t("sortCallsDesc")}</option>
            <option value="calls_asc">{t("sortCallsAsc")}</option>
            <option value="score_desc">{t("sortScoreDesc")}</option>
            <option value="score_asc">{t("sortScoreAsc")}</option>
            <option value="last_active">{t("sortLastActive")}</option>
          </select>

          <span className="text-xs text-gray-400 ml-auto tabular-nums">
            {t("countReps", { count: repCount })}
            {pendingCount > 0 && ` · ${t("countPending", { count: pendingCount })}`}
          </span>
        </div>
      )}

      {/* Body */}
      {loading ? (
        <div className="space-y-2">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-12 w-full rounded-md" />
          ))}
        </div>
      ) : loadError ? (
        <ErrorState message={loadError} onRetry={fetchAll} />
      ) : showEmpty ? (
        <EmptyState onInvite={openInviteModal} />
      ) : showNoResults ? (
        <NoResultsState
          onReset={() => {
            setSearch("");
            setFilter("all");
          }}
        />
      ) : (
        <TeamTable
          reps={filteredReps}
          invites={pendingInvites}
          busyInviteId={busyInviteId}
          togglingId={togglingId}
          onResend={handleResend}
          onRevoke={handleRevoke}
          onToggleActive={handleToggleActive}
        />
      )}

      {showModal && (
        <InviteModal
          email={formEmail}
          role={formRole}
          submitting={formSubmitting}
          error={formError}
          onEmailChange={setFormEmail}
          onRoleChange={setFormRole}
          onSubmit={handleInviteSubmit}
          onClose={closeInviteModal}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sort comparator
// ---------------------------------------------------------------------------

function compareReps(a: DerivedRep, b: DerivedRep, sort: SortKey): number {
  switch (sort) {
    case "name_asc":
      return a.name.localeCompare(b.name);
    case "name_desc":
      return b.name.localeCompare(a.name);
    case "calls_desc":
      return b.calls7d - a.calls7d;
    case "calls_asc":
      return a.calls7d - b.calls7d;
    case "score_desc": {
      const sa = a.avgScore4w ?? -1;
      const sb = b.avgScore4w ?? -1;
      return sb - sa;
    }
    case "score_asc": {
      const sa = a.avgScore4w ?? 101;
      const sb = b.avgScore4w ?? 101;
      return sa - sb;
    }
    case "last_active": {
      const da = a.last_active ? new Date(a.last_active).getTime() : 0;
      const db = b.last_active ? new Date(b.last_active).getTime() : 0;
      return db - da;
    }
    default:
      return 0;
  }
}

// ---------------------------------------------------------------------------
// Table
// ---------------------------------------------------------------------------

function TeamTable({
  reps,
  invites,
  busyInviteId,
  togglingId,
  onResend,
  onRevoke,
  onToggleActive,
}: {
  reps: DerivedRep[];
  invites: Invite[];
  busyInviteId: string | null;
  togglingId: string | null;
  onResend: (invite: Invite) => void;
  onRevoke: (invite: Invite) => void;
  onToggleActive: (rep: RepUser) => void;
}) {
  const t = useTranslations("team");
  return (
    <div className="border border-gray-200 rounded-lg overflow-hidden bg-white">
      <div className="max-h-[calc(100vh-220px)] overflow-y-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase tracking-wider sticky top-0 z-10">
            <tr>
              <th className="text-left px-4 py-2.5 font-medium">{t("colName")}</th>
              <th className="text-left px-4 py-2.5 font-medium">{t("colEmail")}</th>
              <th className="text-left px-4 py-2.5 font-medium">{t("colStatus")}</th>
              <th className="text-right px-4 py-2.5 font-medium">
                {t("colCalls7d")}
              </th>
              <th className="text-right px-4 py-2.5 font-medium">
                {t("colAvgScore4w")}
              </th>
              <th className="text-left px-4 py-2.5 font-medium">
                {t("colTopWeakness")}
              </th>
              <th className="text-left px-4 py-2.5 font-medium">
                {t("colLastActive")}
              </th>
              <th className="text-right px-4 py-2.5 font-medium">
                {t("colActions")}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {reps.map((rep) => (
              <RepRow
                key={`rep-${rep.id}`}
                rep={rep}
                toggling={togglingId === rep.id}
                onToggleActive={() => onToggleActive(rep)}
              />
            ))}
            {invites.map((invite) => (
              <InviteRow
                key={`inv-${invite.id}`}
                invite={invite}
                busy={busyInviteId === invite.id}
                onResend={() => onResend(invite)}
                onRevoke={() => onRevoke(invite)}
              />
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function RepRow({
  rep,
  toggling,
  onToggleActive,
}: {
  rep: DerivedRep;
  toggling: boolean;
  onToggleActive: () => void;
}) {
  const t = useTranslations("team");
  const router = useRouter();
  const open = () => router.push(`/calls?rep_id=${rep.id}`);
  const onKeyDown = (e: React.KeyboardEvent<HTMLTableRowElement>) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open();
    }
  };
  const stop = (e: ReactMouseEvent) => e.stopPropagation();

  return (
    <tr
      tabIndex={0}
      onClick={open}
      onKeyDown={onKeyDown}
      aria-label={t("openRepAria", { name: rep.name })}
      className="cursor-pointer hover:bg-gray-50 focus:outline-none focus:bg-gray-50 transition-colors"
    >
      <td className="px-4 py-3 text-gray-900 whitespace-nowrap">{rep.name}</td>
      <td className="px-4 py-3 text-gray-600">{rep.email}</td>
      <td className="px-4 py-3">
        <StatusPill
          label={rep.is_active ? t("pillActive") : t("pillInactive")}
          tone={rep.is_active ? "green" : "gray"}
        />
      </td>
      <td className="px-4 py-3 text-right text-gray-900 tabular-nums">
        {rep.calls7d}
      </td>
      <td className="px-4 py-3 text-right tabular-nums">
        <ScoreCell score={rep.avgScore4w} />
      </td>
      <td className="px-4 py-3 text-gray-600 max-w-[200px] truncate" title={rep.topWeakness ?? undefined}>
        {rep.topWeakness ?? "—"}
      </td>
      <td className="px-4 py-3 text-gray-500 whitespace-nowrap">
        <RelativeTime iso={rep.last_active ?? null} />
      </td>
      <td className="px-4 py-3 text-right" onClick={stop}>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onToggleActive();
          }}
          disabled={toggling}
          aria-label={t("toggleActiveAria", { name: rep.name })}
          className={`text-xs px-2 py-1 rounded transition-colors disabled:opacity-50 ${
            rep.is_active
              ? "text-gray-600 hover:text-red-600 hover:bg-red-50"
              : "text-gray-600 hover:text-green-600 hover:bg-green-50"
          }`}
        >
          {rep.is_active ? t("pillInactive") : t("pillActive")}
        </button>
      </td>
    </tr>
  );
}

function InviteRow({
  invite,
  busy,
  onResend,
  onRevoke,
}: {
  invite: Invite;
  busy: boolean;
  onResend: () => void;
  onRevoke: () => void;
}) {
  const t = useTranslations("team");
  const pending = invite.status === "active" || invite.status === "expired";
  return (
    <tr className="text-gray-500">
      <td className="px-4 py-3 italic whitespace-nowrap">{t("pendingInvite")}</td>
      <td className="px-4 py-3">{invite.email}</td>
      <td className="px-4 py-3">
        <InviteStatusPill status={invite.status} />
      </td>
      <td className="px-4 py-3 text-right tabular-nums text-gray-300">—</td>
      <td className="px-4 py-3 text-right tabular-nums text-gray-300">—</td>
      <td className="px-4 py-3 text-gray-300">—</td>
      <td className="px-4 py-3 text-gray-300">—</td>
      <td className="px-4 py-3 text-right">
        {pending && (
          <div className="flex items-center justify-end gap-1">
            <button
              type="button"
              onClick={onResend}
              disabled={busy}
              className="flex items-center gap-1 text-xs text-gray-600 hover:text-blue-600 px-2 py-1 rounded transition-colors disabled:opacity-50"
              aria-label={t("resendAria", { email: invite.email })}
            >
              <Refresh width={12} height={12} />
              {t("resend")}
            </button>
            <button
              type="button"
              onClick={onRevoke}
              disabled={busy}
              className="flex items-center gap-1 text-xs text-gray-600 hover:text-red-600 px-2 py-1 rounded transition-colors disabled:opacity-50"
              aria-label={t("revokeAria", { email: invite.email })}
            >
              <Trash width={12} height={12} />
              {t("revoke")}
            </button>
          </div>
        )}
      </td>
    </tr>
  );
}

// ---------------------------------------------------------------------------
// Cells
// ---------------------------------------------------------------------------

function ScoreCell({ score }: { score: number | null }) {
  if (score === null) return <span className="text-gray-300">—</span>;
  let cls = "text-score-red";
  if (score >= 80) cls = "text-score-green";
  else if (score >= 60) cls = "text-score-amber";
  return <span className={`font-medium ${cls}`}>{score}</span>;
}

function RelativeTime({ iso }: { iso: string | null }) {
  const t = useTranslations("team");
  if (!iso) return <span className="text-gray-300">{t("relNever")}</span>;
  const then = new Date(iso).getTime();
  const days = Math.round((Date.now() - then) / (1000 * 60 * 60 * 24));
  let label: string;
  if (days <= 0) label = t("relToday");
  else if (days === 1) label = t("relYesterday");
  else if (days < 7) label = t("relDaysAgo", { n: days });
  else if (days < 14) label = t("relWeekAgo");
  else if (days < 60) label = t("relWeeksAgo", { n: Math.round(days / 7) });
  else label = t("relMonthsAgo", { n: Math.round(days / 30) });
  return <span title={new Date(iso).toLocaleString()}>{label}</span>;
}

function InviteStatusPill({ status }: { status: InviteStatus }) {
  const t = useTranslations("team");
  switch (status) {
    case "active":
      return <StatusPill label={t("pillPending")} tone="blue" />;
    case "expired":
      return <StatusPill label={t("pillExpired")} tone="amber" />;
    case "accepted":
      return <StatusPill label={t("pillConsumed")} tone="green" />;
    case "revoked":
      return <StatusPill label={t("pillRevoked")} tone="gray" />;
  }
}

function StatusPill({
  label,
  tone,
}: {
  label: string;
  tone: "green" | "gray" | "blue" | "amber";
}) {
  const toneClass = {
    green: "bg-green-50 text-green-700",
    gray: "bg-gray-100 text-gray-600",
    blue: "bg-blue-50 text-blue-700",
    amber: "bg-amber-50 text-amber-700",
  }[tone];
  return (
    <span
      className={`inline-block text-xs px-2 py-0.5 rounded-full font-medium ${toneClass}`}
    >
      {label}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Empty / Error / No-results
// ---------------------------------------------------------------------------

function EmptyState({ onInvite }: { onInvite: () => void }) {
  const t = useTranslations("team");
  return (
    <div className="flex flex-col items-center justify-center py-24 gap-3 border border-dashed border-gray-200 rounded-lg">
      <p className="text-gray-500 text-sm">{t("emptyTitle")}</p>
      <button
        onClick={onInvite}
        className="flex items-center gap-2 bg-blue-600 hover:bg-blue-500 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium"
      >
        <Plus width={14} height={14} />
        {t("inviteFirst")}
      </button>
    </div>
  );
}

function NoResultsState({ onReset }: { onReset: () => void }) {
  const t = useTranslations("team");
  return (
    <div className="flex flex-col items-center justify-center py-16 gap-2 border border-dashed border-gray-200 rounded-lg">
      <p className="text-gray-400 text-sm">{t("noRepsFound")}</p>
      <button onClick={onReset} className="text-blue-600 text-xs hover:underline">
        {t("resetFilters")}
      </button>
    </div>
  );
}

function ErrorState({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  const t = useTranslations("team");
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center py-24 gap-3 border border-dashed border-red-200 bg-red-50/30 rounded-lg"
    >
      <WarningTriangle width={20} height={20} className="text-red-500" />
      <p className="text-sm text-red-700">{message}</p>
      <button onClick={onRetry} className="text-xs text-blue-600 hover:underline">
        {t("retry")}
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Invite modal
// ---------------------------------------------------------------------------

function InviteModal({
  email,
  role,
  submitting,
  error,
  onEmailChange,
  onRoleChange,
  onSubmit,
  onClose,
}: {
  email: string;
  role: "rep" | "manager";
  submitting: boolean;
  error: string;
  onEmailChange: (v: string) => void;
  onRoleChange: (v: "rep" | "manager") => void;
  onSubmit: (e: FormEvent) => void;
  onClose: () => void;
}) {
  const t = useTranslations("team");
  return (
    <div
      className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="invite-modal-title"
    >
      <div className="bg-white rounded-xl shadow-xl w-full max-w-md">
        <div className="flex items-center justify-between px-6 py-4 border-b border-gray-200">
          <h2
            id="invite-modal-title"
            className="text-sm font-semibold text-gray-900"
          >
            {t("modalTitle")}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("close")}
            className="text-gray-400 hover:text-gray-600 transition-colors"
          >
            <Xmark width={16} height={16} />
          </button>
        </div>
        <form onSubmit={onSubmit} className="px-6 py-5 space-y-4">
          <div>
            <label
              htmlFor="invite-email"
              className="block text-xs text-gray-500 mb-1.5"
            >
              {t("emailLabel")}
            </label>
            <input
              id="invite-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => onEmailChange(e.target.value)}
              placeholder="rep@company.com"
              className="w-full border border-gray-200 rounded-md px-3 py-2 text-sm text-gray-900 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500 transition"
            />
          </div>
          <div>
            <label
              htmlFor="invite-role"
              className="block text-xs text-gray-500 mb-1.5"
            >
              {t("roleLabel")}
            </label>
            <select
              id="invite-role"
              value={role}
              onChange={(e) => onRoleChange(e.target.value as "rep" | "manager")}
              className="w-full border border-gray-200 rounded-md px-3 py-2 text-sm text-gray-900 bg-white focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500 transition"
            >
              <option value="rep">{t("roleRep")}</option>
              <option value="manager">{t("roleManager")}</option>
            </select>
          </div>
          {error && (
            <p role="alert" className="text-xs text-red-600">
              {error}
            </p>
          )}
          <div className="flex gap-3 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="flex-1 border border-gray-200 text-gray-600 text-sm px-4 py-2 rounded-md hover:bg-gray-50 transition-colors"
            >
              {t("cancel")}
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="flex-1 flex items-center justify-center gap-2 bg-blue-600 hover:bg-blue-500 text-white text-sm px-4 py-2 rounded-md transition-colors font-medium disabled:opacity-60"
            >
              {submitting ? (
                t("sending")
              ) : (
                <>
                  <Check width={14} height={14} />
                  {t("sendInvite")}
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
