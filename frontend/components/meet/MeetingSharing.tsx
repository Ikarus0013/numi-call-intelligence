"use client";

/**
 * components/meet/MeetingSharing.tsx — NUM-1363 (NUM-1290 C5).
 *
 * The owner's control surface for who can see a recording, plus the badge that
 * states the current access everywhere a meeting is listed.
 *
 * The confidentiality model (Ruben's ask, NUM-1290) is owner-only by default:
 * a meeting is `private` and only its uploader can read it until the uploader
 * deliberately widens that, either to a named group (`meeting_shares`) or to the
 * whole workspace (`Meeting.visibility = "workspace"`). This component is the
 * only place in the webapp that widens access, and it never *infers* state:
 * every badge and every toggle is rendered from a real server response.
 *
 * Wiring (all NUM-1361 / C3):
 *   GET    /meetings/{id}/shares              owner-only; the share list
 *   POST   /meetings/{id}/shares              { group_id }
 *   DELETE /meetings/{id}/shares/{group_id}
 *   PUT    /meetings/{id}/visibility          { visibility: private|workspace }
 *   GET    /meeting-groups                    groups + their members
 *   POST   /meeting-groups                    { name }
 *   POST   /meeting-groups/{id}/members       { user_id }
 *   GET    /meeting-share-candidates          workspace roster for the picker
 *
 * No mock fallbacks (feedback: never .catch -> mockData). A failed load renders
 * an explicit error with a retry, never an empty picker that reads as "you have
 * no groups" — the exact lie that would make an owner think a share succeeded.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { apiFetch } from "@/app/lib/api";
import { Check, Globe, Group, Lock, Plus, ShareIos } from "iconoir-react";

export type MeetingVisibility = "private" | "workspace";

/** The three access states the UI distinguishes. */
export type AccessState = "private" | "shared" | "workspace";

export interface ShareInfo {
  group_id: string;
  group_name: string | null;
  created_at: string | null;
}

export interface GroupMemberInfo {
  user_id: string;
  name: string | null;
  email: string | null;
}

export interface GroupInfo {
  id: string;
  name: string;
  created_by_user_id: string | null;
  created_at: string | null;
  members: GroupMemberInfo[];
}

/**
 * Derive the badge state from what the server told us.
 *
 * `workspace` always wins — it is the widest grant, regardless of group shares.
 * Past that, an owner's row carries a real share count, while a *non-owner* is
 * never given one (the backend withholds it so nobody learns the size of
 * someone else's share list). A non-owner does not need it: C2 only lists a
 * meeting they can actually read, so a listed, non-workspace meeting they do not
 * own is by construction one shared to a group they are in.
 */
export function accessState(args: {
  visibility: string;
  isOwner: boolean;
  sharedGroupCount: number;
}): AccessState {
  if (args.visibility === "workspace") return "workspace";
  if (args.isOwner) return args.sharedGroupCount > 0 ? "shared" : "private";
  return "shared";
}

const BADGE_STYLES: Record<AccessState, string> = {
  private: "border-gray-200 bg-gray-50 text-gray-600",
  shared: "border-bronze/40 bg-surface text-bronze-deep",
  workspace: "border-blue-200 bg-blue-50 text-blue-700",
};

function BadgeIcon({ state }: { state: AccessState }) {
  if (state === "workspace") return <Globe width={11} height={11} />;
  if (state === "shared") return <Group width={11} height={11} />;
  return <Lock width={11} height={11} />;
}

/**
 * The private / shared / workspace pill. Rendered on every meeting row and in
 * the detail header, so a user can always tell at a glance whether a recording
 * is still owner-only.
 */
export function VisibilityBadge({
  visibility,
  isOwner,
  sharedGroupCount,
  className = "",
}: {
  visibility: string;
  isOwner: boolean;
  sharedGroupCount: number;
  className?: string;
}) {
  const tv = useTranslations("meetView");
  const state = accessState({ visibility, isOwner, sharedGroupCount });
  // The owner gets the count ("Shared - 2 groups"); a non-owner gets the plain
  // label, because they were never sent a count to render.
  const label =
    state === "shared" && isOwner && sharedGroupCount > 0
      ? tv("sharing.badge.sharedCount", { count: sharedGroupCount })
      : tv(`sharing.badge.${state}`);
  return (
    <span
      title={tv(`sharing.badgeHint.${state}`)}
      className={`inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${BADGE_STYLES[state]} ${className}`}
    >
      <BadgeIcon state={state} />
      {label}
    </span>
  );
}

type LoadState = "loading" | "ready" | "error";

/**
 * Owner-only sharing panel.
 *
 * Mount this only when the server said `is_owner` — the routes it drives are
 * owner-gated and would 403 for anyone else. It loads the current share list,
 * the workspace's groups, and (lazily) the roster used to populate a new group.
 */
export function SharePanel({
  token,
  meetingId,
  visibility,
  onVisibilityChange,
  onSharesChange,
}: {
  token: string | null;
  meetingId: string;
  visibility: string;
  /** Called with the server-confirmed visibility after a successful PUT. */
  onVisibilityChange: (v: MeetingVisibility) => void;
  /** Called with the server-confirmed share count after a share/unshare. */
  onSharesChange?: (count: number) => void;
}) {
  const tv = useTranslations("meetView");
  const [state, setState] = useState<LoadState>("loading");
  const [shares, setShares] = useState<ShareInfo[]>([]);
  const [groups, setGroups] = useState<GroupInfo[]>([]);
  // Per-group in-flight marker, so one row's spinner never blocks another.
  const [busyGroupId, setBusyGroupId] = useState<string | null>(null);
  const [visBusy, setVisBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);

  // `load` must depend on (token, meetingId) and nothing else: it runs from an
  // effect, and the parent passes `onSharesChange` as an inline arrow whose
  // identity changes on every parent render. Closing over it directly would
  // rebuild `load`, re-fire the effect, setState, re-render the parent, and
  // loop forever. `tv` from useTranslations is the same hazard. Both go through
  // a ref that is kept current on each render instead.
  const latest = useRef({ tv, onSharesChange });
  latest.current = { tv, onSharesChange };

  const load = useCallback(async () => {
    if (!token) return;
    const { tv: t, onSharesChange: notify } = latest.current;
    setState("loading");
    setError(null);
    try {
      const [sharesRes, groupsRes] = await Promise.all([
        apiFetch(`/meetings/${meetingId}/shares`, { token }),
        apiFetch("/meeting-groups", { token }),
      ]);
      if (!sharesRes.ok || !groupsRes.ok) {
        // Say which call failed rather than rendering an empty, reassuring
        // picker. A 403 here means the caller is not the owner after all.
        setError(
          t("sharing.errLoad", {
            status: !sharesRes.ok ? sharesRes.status : groupsRes.status,
          }),
        );
        setState("error");
        return;
      }
      const loadedShares: ShareInfo[] = await sharesRes.json();
      setShares(loadedShares);
      setGroups(await groupsRes.json());
      setState("ready");
      notify?.(loadedShares.length);
    } catch {
      setError(t("sharing.errLoadNetwork"));
      setState("error");
    }
  }, [token, meetingId]);

  useEffect(() => {
    load();
    // Re-runs only when the meeting or the token changes — which is the intent
    // (a different meeting reloads its own share list).
  }, [load]);

  const sharedGroupIds = new Set(shares.map((s) => s.group_id));

  async function toggleShare(group: GroupInfo) {
    if (!token || busyGroupId) return;
    const isShared = sharedGroupIds.has(group.id);
    setBusyGroupId(group.id);
    setError(null);
    try {
      const res = isShared
        ? await apiFetch(`/meetings/${meetingId}/shares/${group.id}`, {
            method: "DELETE",
            token,
          })
        : await apiFetch(`/meetings/${meetingId}/shares`, {
            method: "POST",
            token,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ group_id: group.id }),
          });
      if (!res.ok) {
        setError(
          tv(isShared ? "sharing.errUnshare" : "sharing.errShare", {
            status: res.status,
          }),
        );
        return;
      }
      // Re-read the authoritative list instead of guessing locally: a share is
      // an access change, and the panel must show what the server actually has.
      const confirmRes = await apiFetch(`/meetings/${meetingId}/shares`, { token });
      if (confirmRes.ok) {
        const next: ShareInfo[] = await confirmRes.json();
        setShares(next);
        onSharesChange?.(next.length);
      }
    } catch {
      setError(tv("sharing.errShareNetwork"));
    } finally {
      setBusyGroupId(null);
    }
  }

  async function setVisibility(next: MeetingVisibility) {
    if (!token || visBusy) return;
    setVisBusy(true);
    setError(null);
    try {
      const res = await apiFetch(`/meetings/${meetingId}/visibility`, {
        method: "PUT",
        token,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ visibility: next }),
      });
      if (!res.ok) {
        setError(tv("sharing.errVisibility", { status: res.status }));
        return;
      }
      const body = await res.json();
      // Trust the server's echo, not the requested value.
      onVisibilityChange(
        body.visibility === "workspace" ? "workspace" : "private",
      );
    } catch {
      setError(tv("sharing.errVisibilityNetwork"));
    } finally {
      setVisBusy(false);
    }
  }

  const isWorkspace = visibility === "workspace";

  return (
    <section className="mb-8 rounded-xl border border-gray-200/70 bg-paper p-5">
      <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
        <ShareIos width={15} height={15} className="text-bronze-deep" />
        {tv("sharing.title")}
      </h2>
      {/* The owner-only default claim is only true while the meeting really is
          owner-only. Once it is shared (to a group or the whole workspace) that
          sentence would be a lie sitting directly above the control that made
          it one, so the copy switches with the state. */}
      <p className="mb-4 text-xs text-gray-500">
        {tv(
          visibility === "workspace" || shares.length > 0
            ? "sharing.descOpen"
            : "sharing.desc",
        )}
      </p>

      {/* Whole-workspace grant. Deliberately first and visually distinct: it is
          the widest thing an owner can do, and it overrides every group share
          while it is on. */}
      <div className="flex items-start justify-between gap-4 rounded-lg border border-gray-200/70 bg-white px-3.5 py-3">
        <div className="min-w-0">
          <p className="flex items-center gap-1.5 text-xs font-medium text-gray-900">
            <Globe width={13} height={13} className="text-blue-600" />
            {tv("sharing.workspaceToggle")}
          </p>
          <p className="mt-0.5 text-[11px] text-gray-500">
            {tv("sharing.workspaceToggleHint")}
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={isWorkspace}
          aria-label={tv("sharing.workspaceToggle")}
          disabled={visBusy}
          onClick={() => setVisibility(isWorkspace ? "private" : "workspace")}
          className={`relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition disabled:opacity-50 ${
            isWorkspace ? "bg-bronze-deep" : "bg-gray-300"
          }`}
        >
          <span
            className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-all ${
              isWorkspace ? "left-[1.125rem]" : "left-0.5"
            }`}
          />
        </button>
      </div>

      {/* Group shares. Still listed while the workspace grant is on — turning
          that off must return the meeting to exactly the groups it was shared
          to, so the owner needs to see them (dimmed, as they are not what is
          granting access right now). */}
      <div className={`mt-4 ${isWorkspace ? "opacity-60" : ""}`}>
        <p className="mb-2 flex items-center gap-1.5 text-xs font-medium text-gray-900">
          <Group width={13} height={13} className="text-bronze-deep" />
          {tv("sharing.groupsTitle")}
        </p>

        {isWorkspace && (
          <p className="mb-2 text-[11px] text-blue-700">
            {tv("sharing.workspaceOverrides")}
          </p>
        )}

        {state === "loading" ? (
          <p className="py-3 text-xs text-gray-400">{tv("sharing.loading")}</p>
        ) : state === "error" ? (
          <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2.5">
            <p className="text-xs text-red-700">{error}</p>
            <button
              type="button"
              onClick={load}
              className="mt-1.5 text-xs font-medium text-red-700 underline hover:no-underline"
            >
              {tv("detail.retry")}
            </button>
          </div>
        ) : groups.length === 0 ? (
          // Honest empty state: no groups exist yet, so there is nothing to
          // share to. The create affordance below is the way out.
          <p className="py-1 text-xs text-gray-500">{tv("sharing.noGroups")}</p>
        ) : (
          <ul className="space-y-1.5">
            {groups.map((g) => {
              const shared = sharedGroupIds.has(g.id);
              const busy = busyGroupId === g.id;
              return (
                <li key={g.id}>
                  <button
                    type="button"
                    onClick={() => toggleShare(g)}
                    disabled={busy || busyGroupId !== null}
                    aria-pressed={shared}
                    className={`flex w-full items-center gap-2.5 rounded-lg border px-3 py-2 text-left transition disabled:opacity-60 ${
                      shared
                        ? "border-bronze/40 bg-surface"
                        : "border-gray-200/70 bg-white hover:border-bronze-deep/40"
                    }`}
                  >
                    <span
                      className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border ${
                        shared
                          ? "border-bronze-deep bg-bronze-deep text-white"
                          : "border-gray-300 bg-white"
                      }`}
                    >
                      {busy ? (
                        <span className="h-2.5 w-2.5 animate-spin rounded-full border-2 border-bronze-deep border-t-transparent" />
                      ) : shared ? (
                        <Check width={11} height={11} />
                      ) : null}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs font-medium text-gray-900">
                        {g.name}
                      </span>
                      <span className="block truncate text-[11px] text-gray-500">
                        {g.members.length === 0
                          ? tv("sharing.groupEmpty")
                          : tv("sharing.groupMembers", { count: g.members.length })}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {state !== "loading" && state !== "error" && (
          <>
            {showCreate ? (
              <CreateGroupForm
                token={token}
                onCancel={() => setShowCreate(false)}
                onCreated={() => {
                  setShowCreate(false);
                  load();
                }}
              />
            ) : (
              <button
                type="button"
                onClick={() => setShowCreate(true)}
                className="mt-2.5 inline-flex items-center gap-1.5 text-xs font-medium text-gray-500 transition hover:text-bronze-deep"
              >
                <Plus width={13} height={13} />
                {tv("sharing.newGroup")}
              </button>
            )}
          </>
        )}
      </div>

      {error && state === "ready" && (
        <p className="mt-3 text-xs text-red-600">{error}</p>
      )}
    </section>
  );
}

/**
 * Create a group and pick its members in one step.
 *
 * A group with no members grants nothing, so creating one without a member
 * picker would be a dead end — hence the roster read (`/meeting-share-candidates`).
 * The two calls are sequential by necessity: `add_group_member` needs the group
 * id that `POST /meeting-groups` returns. If a member add fails, the group still
 * exists and is reported as partially populated rather than silently wrong.
 */
function CreateGroupForm({
  token,
  onCancel,
  onCreated,
}: {
  token: string | null;
  onCancel: () => void;
  onCreated: () => void;
}) {
  const tv = useTranslations("meetView");
  const [name, setName] = useState("");
  const [candidates, setCandidates] = useState<GroupMemberInfo[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Same effect-loop guard as SharePanel: keep `tv` out of the dep list.
  const tvRef = useRef(tv);
  tvRef.current = tv;

  const loadCandidates = useCallback(async () => {
    if (!token) return;
    const t = tvRef.current;
    setLoadError(null);
    try {
      const res = await apiFetch("/meeting-share-candidates", { token });
      if (!res.ok) {
        setLoadError(t("sharing.errRoster", { status: res.status }));
        return;
      }
      setCandidates(await res.json());
    } catch {
      setLoadError(t("sharing.errRosterNetwork"));
    }
  }, [token]);

  useEffect(() => {
    loadCandidates();
  }, [loadCandidates]);

  async function submit() {
    if (!token || saving || !name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      const res = await apiFetch("/meeting-groups", {
        method: "POST",
        token,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim() }),
      });
      if (!res.ok) {
        setError(tv("sharing.errCreateGroup", { status: res.status }));
        setSaving(false);
        return;
      }
      const group: GroupInfo = await res.json();
      const failed: string[] = [];
      // Array.from, not `for..of` over the Set — the tsconfig target predates
      // Set iteration (TS2802).
      for (const userId of Array.from(selected)) {
        const addRes = await apiFetch(`/meeting-groups/${group.id}/members`, {
          method: "POST",
          token,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ user_id: userId }),
        });
        if (!addRes.ok) failed.push(userId);
      }
      if (failed.length > 0) {
        // The group was created; some members were not added. Say so — the
        // owner must not assume everyone selected can see a later share.
        setError(tv("sharing.errPartialMembers", { count: failed.length }));
        setSaving(false);
        return;
      }
      onCreated();
    } catch {
      setError(tv("sharing.errCreateGroupNetwork"));
      setSaving(false);
    }
  }

  return (
    <div className="mt-3 rounded-lg border border-gray-200/70 bg-white p-3.5">
      <label className="block text-[11px] font-medium text-gray-700">
        {tv("sharing.groupNameLabel")}
        <input
          type="text"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={tv("sharing.groupNamePlaceholder")}
          className="mt-1 w-full rounded-lg border border-gray-300 px-2.5 py-1.5 text-xs text-gray-900 focus:border-bronze-deep focus:outline-none"
        />
      </label>

      <p className="mt-3 text-[11px] font-medium text-gray-700">
        {tv("sharing.membersLabel")}
      </p>
      {loadError ? (
        <div className="mt-1.5 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2">
          <p className="text-[11px] text-red-700">{loadError}</p>
          <button
            type="button"
            onClick={loadCandidates}
            className="mt-1 text-[11px] font-medium text-red-700 underline hover:no-underline"
          >
            {tv("detail.retry")}
          </button>
        </div>
      ) : candidates === null ? (
        <p className="mt-1.5 text-[11px] text-gray-400">{tv("sharing.loading")}</p>
      ) : candidates.length === 0 ? (
        <p className="mt-1.5 text-[11px] text-gray-500">{tv("sharing.noCandidates")}</p>
      ) : (
        <div className="mt-1.5 max-h-40 space-y-1 overflow-y-auto">
          {candidates.map((c) => (
            <label
              key={c.user_id}
              className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 hover:bg-surface/60"
            >
              <input
                type="checkbox"
                checked={selected.has(c.user_id)}
                onChange={(e) => {
                  setSelected((prev) => {
                    const next = new Set(prev);
                    if (e.target.checked) next.add(c.user_id);
                    else next.delete(c.user_id);
                    return next;
                  });
                }}
                className="h-3.5 w-3.5 accent-[#b07540]"
              />
              <span className="min-w-0 truncate text-[11px] text-gray-700">
                {c.name || c.email || c.user_id}
              </span>
            </label>
          ))}
        </div>
      )}

      {error && <p className="mt-2 text-[11px] text-red-600">{error}</p>}

      <div className="mt-3 flex justify-end gap-2">
        <button
          type="button"
          onClick={onCancel}
          disabled={saving}
          className="rounded-lg px-2.5 py-1.5 text-[11px] font-medium text-gray-500 hover:text-gray-900 disabled:opacity-50"
        >
          {tv("cancel")}
        </button>
        <button
          type="button"
          onClick={submit}
          disabled={saving || !name.trim()}
          className="inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3 py-1.5 text-[11px] font-semibold text-white transition hover:bg-bronze-deep/90 disabled:opacity-50"
        >
          {saving && (
            <span className="h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent" />
          )}
          {saving ? tv("sharing.creating") : tv("sharing.createGroup")}
        </button>
      </div>
    </div>
  );
}
