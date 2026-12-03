"use client";

// NUM-1121 (Phase C of NUM-1117): "Invite Numi" to a live Teams or Google Meet
// meeting from the (meet) shell, with an HONEST live join-status. Consumes the
// backend proxy (app/api/bot_invite.py) in front of the NUM-1119 orchestrator
// status channel. Google Meet surfaced here per NUM-1122 (verified admission +
// EU egress); the orchestrator routes Meet links to Vexa's google_meet path.
//
// Honesty is the whole point (NUM-1117 §3): the states below are exactly what the
// orchestrator reports (joining / in_lobby / admitted / capturing / processing /
// done / failed / unknown). We never invent success and we never silently drop —
// a lobby timeout, an admission denial, or a lost bot all render as a visible,
// reasoned failure the user can act on.

import { useCallback, useEffect, useRef, useState } from "react";
import { apiFetch } from "@/app/lib/api";
import { capture } from "@/app/lib/posthog";
import Link from "next/link";
import { Xmark, MediaVideo, WarningTriangle, Check, Shield, NavArrowRight } from "iconoir-react";

export interface BotInvite {
  invite_id: string;
  session_id: string;
  meeting_url: string;
  platform: string;
  title: string | null;
  state: string;
  raw_status: string | null;
  error_reason: string | null;
  announce_posted: boolean;
  announce_method: string | null;
  status_stale: boolean;
  // NUM-1601: set once this invite's capture has landed in a meeting row, so the
  // card can link straight to it instead of leaving the user staring at a
  // spinner next to a transcript that already exists.
  meeting_id: string | null;
  created_at: string | null;
  updated_at: string | null;
}

const TERMINAL = new Set(["done", "failed"]);

// NUM-1601: states where "Stop & save" is a real action. Once the meeting has
// ended (`processing`) there is no bot left to stop, so offering it was worse
// than useless — it invited the user to cancel a meeting that was already over.
// `unknown` is excluded too: we don't know what we'd be stopping.
const STOPPABLE = new Set(["joining", "in_lobby", "admitted", "capturing"]);

// Detect the platform from the pasted URL so the stored invite + status card
// reflect reality (Teams vs Google Meet). The orchestrator also derives this
// server-side from the URL (NUM-1122), but sending the right platform keeps the
// bot_invites row honest. Anything we don't recognize falls back to Teams.
function detectPlatform(url: string): string {
  return /meet\.google\.com\//i.test(url) ? "google_meet" : "teams";
}

function platformLabel(platform: string): string {
  return platform === "google_meet" ? "Google Meet" : "Teams";
}

// The honest happy-path, in order, for the stepper. `failed`/`unknown` sit off
// this track and get their own rendering.
const STEPS: { key: string; label: string }[] = [
  { key: "joining", label: "Joining" },
  { key: "in_lobby", label: "In lobby" },
  { key: "admitted", label: "Admitted" },
  { key: "capturing", label: "Recording" },
  { key: "processing", label: "Processing" },
  { key: "done", label: "Ready" },
];

const STATE_HEADLINE: Record<string, string> = {
  joining: "Numi is joining the meeting…",
  in_lobby: "Waiting to be admitted from the lobby…",
  admitted: "Admitted — starting to capture",
  capturing: "Recording and transcribing the meeting",
  processing: "Meeting ended — processing the transcript",
  done: "Captured — it's in your Meetings list below",
  failed: "Numi couldn't complete this meeting",
  unknown: "Unexpected status from the meeting service",
};

// Friendly fallbacks when the orchestrator gives no explicit reason. These
// never override a real reason — they only fill a blank so a failure is never
// a bare word.
const FAILURE_HINT =
  "The bot was not admitted, was removed, or lost its connection. Nothing was captured.";

function stepIndex(state: string): number {
  const i = STEPS.findIndex((s) => s.key === state);
  return i;
}

// NUM-1607: dismissing a terminal card is a per-user-per-device UI preference,
// so it persists in localStorage (namespaced per workspace, so two accounts
// sharing a browser never hide each other's cards) rather than in a backend
// column. The honesty invariant from NUM-1117/1121 is unchanged: an id only
// ever lands here because the user clicked the X on that exact invite. Nothing
// is auto-suppressed, and a NEW failed invite carries a NEW invite_id, so it
// still surfaces even if a previous failure was dismissed.
const DISMISSED_KEY_PREFIX = "numi_meet_dismissed_invites_v1";

// The FE targets ES5, where spreading a Set needs --downlevelIteration.
function toArray(set: Set<string>): string[] {
  const out: string[] = [];
  set.forEach((v) => out.push(v));
  return out;
}

function dismissedKey(workspaceId: string | null | undefined): string {
  return `${DISMISSED_KEY_PREFIX}:${workspaceId ?? "anon"}`;
}

function readDismissed(workspaceId: string | null | undefined): Set<string> {
  if (typeof window === "undefined") return new Set();
  try {
    const raw = window.localStorage.getItem(dismissedKey(workspaceId));
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((v): v is string => typeof v === "string"));
  } catch {
    // unreadable or disabled storage — worst case a dismissed card comes back.
    return new Set();
  }
}

function writeDismissed(workspaceId: string | null | undefined, ids: Set<string>) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(dismissedKey(workspaceId), JSON.stringify(toArray(ids)));
  } catch {
    // storage disabled/full — the dismiss still holds for this session.
  }
}

export function InviteModal({
  token,
  onClose,
  onStarted,
}: {
  token: string | null;
  onClose: () => void;
  onStarted: (invite: BotInvite) => void;
}) {
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const link = url.trim();
    if (!link) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiFetch("/meetings/invite", {
        method: "POST",
        token,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          meeting_url: link,
          platform: detectPlatform(link),
          title: title.trim() || undefined,
        }),
      });
      if (res.status === 503) {
        // Honest: the orchestrator isn't wired up in this environment. Do not
        // pretend a bot joined — tell the user and point them at upload/record.
        setUnavailable(true);
        setSubmitting(false);
        return;
      }
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        setError(body.detail || `Couldn't start the bot (${res.status}).`);
        setSubmitting(false);
        return;
      }
      const invite: BotInvite = await res.json();
      // NUM-1444: the v1 capture-path fork — invite-Numi vs connect-calendar.
      capture("capture_path_selected", { path: "invite_numi" });
      onStarted(invite);
    } catch {
      setError("Network error while inviting Numi. Please try again.");
      setSubmitting(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold text-gray-900">Invite Numi to a meeting</h2>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600">
            <Xmark width={18} height={18} />
          </button>
        </div>

        {unavailable ? (
          <div className="space-y-3">
            <p className="text-sm text-gray-600">
              Inviting Numi to a live meeting isn&rsquo;t switched on in this
              environment yet. You can still <span className="font-medium">record</span> the
              meeting from your browser tab or <span className="font-medium">upload</span> a
              recording — both land in Meetings the same way.
            </p>
            <div className="flex justify-end">
              <button
                onClick={onClose}
                className="rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
              >
                Got it
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSubmit}>
            <p className="text-sm text-gray-600">
              Paste a Microsoft Teams or Google Meet meeting link. Numi joins as a
              visible participant named <span className="font-medium">&ldquo;Numi Notetaker&rdquo;</span>,
              waits to be admitted, and records the call. The meeting runs on your
              Teams or Meet platform; Numi&rsquo;s recording, transcript, and summary
              are processed and stored on our EU infrastructure. The organizer stays
              in control: admit or remove Numi like any guest.
            </p>

            <label className="mt-4 block text-xs font-medium text-gray-600">Meeting link</label>
            <input
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://teams.microsoft.com/… or https://meet.google.com/…"
              className="mt-1.5 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:border-bronze-deep focus:outline-none"
              autoFocus
            />

            <label className="mt-3 block text-xs font-medium text-gray-600">Title (optional)</label>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Acme discovery call"
              className="mt-1.5 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:border-bronze-deep focus:outline-none"
            />

            <div className="mt-4 flex items-start gap-2.5 rounded-lg border border-bronze/40 bg-surface/70 px-3.5 py-3">
              <Shield width={16} height={16} className="mt-0.5 shrink-0 text-bronze-deep" />
              <p className="text-[13px] leading-relaxed text-gray-700">
                <span className="font-semibold text-gray-900">Recording consent.</span>{" "}
                Everyone sees Numi in the participant list, and it announces in the
                chat that it is recording. Only invite meetings you are entitled to
                record.
              </p>
            </div>

            {error && <p className="mt-3 text-sm text-red-600">{error}</p>}

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={!url.trim() || submitting}
                className="inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white disabled:opacity-50"
              >
                {submitting && (
                  <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent" />
                )}
                {submitting ? "Inviting…" : "Invite Numi"}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}

function ConsentNote({ invite }: { invite: BotInvite }) {
  if (invite.announce_posted) {
    return (
      <p className="text-xs text-gray-500">
        Announced in the meeting chat that Numi is recording.
      </p>
    );
  }
  if (invite.announce_method === "name_only") {
    return (
      <p className="text-xs text-gray-500">
        Joined visibly as &ldquo;Numi Notetaker&rdquo; (name-only consent — the chat
        announcement isn&rsquo;t available on this meeting).
      </p>
    );
  }
  return null;
}

export function InviteStatusCard({
  invite,
  onStop,
  onDismiss,
  onUseTabRecorder,
}: {
  invite: BotInvite;
  onStop: (invite: BotInvite) => void;
  onDismiss: (invite: BotInvite) => void;
  // NUM-1587 AC3: when a bot join fails (e.g. a consumer teams.live.com meeting
  // the bot can't join, or a lobby it's never admitted from), offer the honest
  // fallback — record the meeting straight from the browser tab (NUM-1104).
  onUseTabRecorder?: () => void;
}) {
  const failed = invite.state === "failed";
  const unknown = invite.state === "unknown";
  const done = invite.state === "done";
  const idx = stepIndex(invite.state);
  // NUM-1601: once the capture has landed we can say something truer than
  // "processing the transcript" — the recording is safe and the meeting exists.
  const headline =
    invite.state === "processing" && invite.meeting_id
      ? "Recording saved — transcribing it now"
      : (STATE_HEADLINE[invite.state] ?? invite.state);
  const canStop = STOPPABLE.has(invite.state);
  const meetingHref = invite.meeting_id ? `/meetings/${invite.meeting_id}` : null;

  const border = failed
    ? "border-red-200 bg-red-50/40"
    : done
      ? "border-green-200 bg-green-50/40"
      : "border-bronze/30 bg-surface/40";

  return (
    <div className={`rounded-xl border px-4 py-3 ${border}`}>
      <div className="flex items-start gap-3">
        <div className="mt-0.5">
          {failed || unknown ? (
            <WarningTriangle width={18} height={18} className="text-red-500" />
          ) : done ? (
            <Check width={18} height={18} className="text-green-600" />
          ) : (
            <MediaVideo width={18} height={18} className="text-bronze-deep" />
          )}
        </div>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-gray-900">
            {invite.title || `${platformLabel(invite.platform)} meeting`}
          </p>
          <p className="mt-0.5 text-sm text-gray-700">{headline}</p>

          {invite.status_stale && !TERMINAL.has(invite.state) && (
            <p className="mt-0.5 text-xs text-amber-600">
              Reconnecting to the meeting bot… (status may be a few seconds behind)
            </p>
          )}

          {(failed || unknown) && (
            <p className="mt-1 text-xs text-red-600">
              {invite.error_reason || FAILURE_HINT}
              {unknown && invite.raw_status ? ` (service reported: ${invite.raw_status})` : ""}
            </p>
          )}

          {(failed || unknown) && onUseTabRecorder && (
            <button
              onClick={onUseTabRecorder}
              className="mt-2.5 inline-flex items-center gap-1.5 rounded-lg border border-bronze/40 bg-white px-2.5 py-1 text-xs font-medium text-bronze-deep hover:bg-bronze-wash"
            >
              <MediaVideo width={14} height={14} />
              Record this meeting from your browser tab instead
            </button>
          )}

          {(invite.state === "capturing" || invite.state === "admitted") && (
            <div className="mt-1.5">
              <ConsentNote invite={invite} />
            </div>
          )}

          {/* NUM-1601: the card's whole job is to get the user to the meeting.
              Once the capture has landed, link there — including while it is
              still transcribing, so a slow pipeline is watchable instead of a
              dead spinner. */}
          {meetingHref && (
            <Link
              href={meetingHref}
              className="mt-2 inline-flex items-center gap-1.5 text-xs font-medium text-bronze-deep hover:underline"
            >
              {done ? "Open the meeting" : "Open the meeting to follow along"}
              <NavArrowRight width={13} height={13} />
            </Link>
          )}

          {!failed && !unknown && (
            <div className="mt-2.5 flex items-center gap-1.5">
              {STEPS.map((s, i) => {
                const reached = idx >= 0 && i <= idx;
                const current = i === idx && !done;
                return (
                  <div key={s.key} className="flex items-center gap-1.5">
                    <span
                      className={`inline-flex h-1.5 rounded-full transition-all ${
                        reached ? "bg-bronze-deep" : "bg-gray-200"
                      } ${current ? "w-6 animate-pulse" : "w-4"}`}
                      title={s.label}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="flex shrink-0 flex-col items-end gap-1.5">
          {canStop && (
            <button
              onClick={() => onStop(invite)}
              className="rounded-lg border border-gray-300 bg-white px-2.5 py-1 text-xs font-medium text-gray-700 hover:bg-gray-50"
            >
              Stop &amp; save
            </button>
          )}
          {TERMINAL.has(invite.state) && (
            <button
              onClick={() => onDismiss(invite)}
              className="text-gray-400 hover:text-gray-600"
              aria-label="Dismiss"
            >
              <Xmark width={16} height={16} />
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

/**
 * Live-status manager for the workspace's in-flight invites. Polls the backend
 * proxy while any invite is non-terminal, and calls `onCaptured` once when an
 * invite reaches `done` so the parent can refetch /meetings and reveal the row.
 */
export function useBotInvites(
  token: string | null,
  onCaptured: () => void,
  // NUM-1607: namespaces the persisted dismiss list. Undefined until auth
  // resolves, which is why the seed effect re-runs when it arrives.
  workspaceId?: string | null,
) {
  const [invites, setInvites] = useState<BotInvite[]>([]);
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const notifiedDone = useRef<Set<string>>(new Set());
  // Mirrors `dismissed` so persistence never reads a stale render's value.
  const dismissedRef = useRef<Set<string>>(new Set());
  // Gates the prune below on a successful list fetch, so a transient failure
  // (or the empty pre-fetch state) can never wipe stored dismissals.
  const listLoadedRef = useRef(false);
  const onCapturedRef = useRef(onCaptured);
  onCapturedRef.current = onCaptured;

  const fetchInvites = useCallback(async () => {
    if (!token) return;
    try {
      const res = await apiFetch("/meetings/invite", { token });
      if (!res.ok) return;
      const rows: BotInvite[] = await res.json();
      // Fire onCaptured exactly once per invite that newly reached done.
      for (const inv of rows) {
        if (inv.state === "done" && !notifiedDone.current.has(inv.invite_id)) {
          notifiedDone.current.add(inv.invite_id);
          onCapturedRef.current();
        }
      }
      listLoadedRef.current = true;
      setInvites(rows);
    } catch {
      // transient — keep last-known list, next poll retries
    }
  }, [token]);

  useEffect(() => {
    fetchInvites();
  }, [fetchInvites]);

  // AC1/AC2: seed the in-memory set from storage so a card dismissed before a
  // refresh stays dismissed. Re-runs when the workspace resolves or changes.
  useEffect(() => {
    const seed = readDismissed(workspaceId);
    dismissedRef.current = seed;
    listLoadedRef.current = false;
    setDismissed(seed);
  }, [workspaceId]);

  // AC3: keep the stored set bounded — drop ids the backend no longer returns.
  // Runs only after a successful fetch for the current workspace, and a
  // just-dismissed invite is still in that list, so it is never pruned early.
  useEffect(() => {
    if (!listLoadedRef.current || dismissedRef.current.size === 0) return;
    const live = new Set(invites.map((i) => i.invite_id));
    const kept = toArray(dismissedRef.current).filter((id) => live.has(id));
    if (kept.length === dismissedRef.current.size) return;
    const next = new Set(kept);
    dismissedRef.current = next;
    writeDismissed(workspaceId, next);
    setDismissed(next);
  }, [invites, workspaceId]);

  // Poll every 4s while any non-dismissed invite is still live.
  useEffect(() => {
    const anyLive = invites.some(
      (i) => !TERMINAL.has(i.state) && !dismissed.has(i.invite_id),
    );
    if (anyLive && !pollRef.current) {
      pollRef.current = setInterval(fetchInvites, 4000);
    } else if (!anyLive && pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [invites, dismissed, fetchInvites]);

  const addInvite = useCallback((inv: BotInvite) => {
    setInvites((prev) => [inv, ...prev.filter((p) => p.invite_id !== inv.invite_id)]);
  }, []);

  const stopInvite = useCallback(
    async (inv: BotInvite) => {
      if (!token) return;
      try {
        const res = await apiFetch(`/meetings/invite/${inv.invite_id}`, {
          method: "DELETE",
          token,
        });
        if (res.ok) {
          const updated: BotInvite = await res.json();
          setInvites((prev) =>
            prev.map((p) => (p.invite_id === updated.invite_id ? updated : p)),
          );
        }
      } catch {
        // ignore; the poll will reflect the real state
      }
    },
    [token],
  );

  const dismissInvite = useCallback(
    (inv: BotInvite) => {
      if (dismissedRef.current.has(inv.invite_id)) return;
      const next = new Set(dismissedRef.current).add(inv.invite_id);
      dismissedRef.current = next;
      writeDismissed(workspaceId, next);
      setDismissed(next);
    },
    [workspaceId],
  );

  const visible = invites.filter((i) => !dismissed.has(i.invite_id));
  return { invites: visible, addInvite, stopInvite, dismissInvite };
}
