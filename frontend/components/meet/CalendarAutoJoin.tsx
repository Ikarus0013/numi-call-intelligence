"use client";

// NUM-1252 (child of NUM-1245): the user-facing surface to connect Google
// Calendar and control auto-join. Sits beside InviteNumi.tsx (manual invite)
// and renders inside the (meet) /meet/integrations shell.
//
// What is WIRED to a shipped backend (NUM-1248, PR #431):
//   - "Connect Google Calendar" -> GET /auth/google/calendar/start returns a
//     signed Google auth_url; we navigate the browser there. Google redirects
//     back to /meet/integrations?connected=google (success) or
//     ?calendar_error=<code> (failure) — we read those params on mount.
//
// What is NOT shipped yet (the scheduler backend is a later NUM-1245 subtask):
//   - GET /calendar/status  -> { connected, provider, email, connected_at }
//   - GET/PUT /calendar/rules -> { enabled, scope }
//   - GET /calendar/events + PUT /calendar/events/{id} -> upcoming + per-event join
// These paths are the contract this surface expects. Until they land they 404,
// and we degrade HONESTLY: no fabricated meetings, no faked "connected" — the
// rules/events controls render in a clearly-labelled preview state. When the
// backend ships, the same fetches light them up with zero UI changes.
//
// SOVEREIGNTY (NUM-1040 accuracy gate): the connect card states EXACTLY why we
// read the calendar and what stays in the EU. It must NOT claim "no Google
// anywhere" — reading the calendar IS a Google API call. Do not soften or
// overclaim this copy.

import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "@/app/lib/api";
import { capture } from "@/app/lib/posthog";
import { useAuth } from "@/app/context/AuthContext";
import {
  Calendar,
  Shield,
  Check,
  WarningTriangle,
  RefreshDouble,
  Clock,
  Group,
  Link as LinkIcon,
  User,
  ArrowRight,
  Xmark,
} from "iconoir-react";

// ---------------------------------------------------------------------------
// Types — the contract this surface consumes (see header note on what ships).
// ---------------------------------------------------------------------------
type Scope = "all" | "only_external" | "only_owned" | "only_with_video_link";

interface CalendarStatus {
  connected: boolean;
  provider: string | null;
  email: string | null;
  connected_at: string | null;
}

interface AutoJoinRules {
  enabled: boolean;
  scope: Scope;
}

interface UpcomingEvent {
  id: string;
  title: string | null;
  start: string | null;
  end: string | null;
  is_external: boolean;
  is_owned: boolean;
  has_meet_link: boolean;
  join: boolean;
}

// Must stay aligned with the backend's DEFAULT_AUTO_JOIN_SCOPE
// (app/services/calendar_autojoin.py). NUM-1337: this file used to default to
// "only_external", which the backend never chooses — a scope an attacker
// satisfies by definition, just by inviting from an outside domain.
const DEFAULT_RULES: AutoJoinRules = { enabled: false, scope: "only_owned" };

const SCOPE_OPTIONS: {
  value: Scope;
  label: string;
  hint: string;
  icon: React.ReactNode;
}[] = [
  {
    value: "all",
    label: "Every meeting",
    hint: "Numi joins every event on your calendar that has a video link, once you have accepted it.",
    icon: <Calendar width={15} height={15} />,
  },
  {
    value: "only_external",
    label: "Only external meetings",
    hint: "Join when at least one guest is outside your organization.",
    icon: <Group width={15} height={15} />,
  },
  {
    value: "only_owned",
    label: "Only meetings I organize",
    hint: "Join events where you are the organizer.",
    icon: <User width={15} height={15} />,
  },
  {
    value: "only_with_video_link",
    label: "Only meetings with a video link",
    hint: "Join any event that carries a Meet or Teams link, internal or not.",
    icon: <LinkIcon width={15} height={15} />,
  },
];

// Google callback error codes (app/api/auth_google_calendar.py) mapped to plain
// language. Anything unrecognized falls back to the raw code so we never hide a
// real failure behind a generic message.
const ERROR_COPY: Record<string, string> = {
  access_denied: "You declined the calendar permission. Nothing was connected.",
  scope_not_granted:
    "The calendar read permission wasn't granted. Numi needs it to know when to join. Please retry and keep the calendar box checked.",
  no_refresh_token:
    "Google didn't return a durable token. Try again. If it recurs, remove Numi from your Google account's third-party access and reconnect.",
  token_exchange_failed:
    "We couldn't complete the handshake with Google. Please try connecting again.",
  missing_code: "The connection was interrupted before Google returned. Please retry.",
  unavailable: "Calendar connect isn't available in this environment yet.",
};

// ---------------------------------------------------------------------------
// Small presentational helpers
// ---------------------------------------------------------------------------
function Toggle({
  on,
  onChange,
  disabled,
  label,
}: {
  on: boolean;
  onChange: (next: boolean) => void;
  disabled?: boolean;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
        disabled
          ? "cursor-not-allowed bg-gray-200"
          : on
            ? "bg-bronze-deep"
            : "bg-gray-300"
      }`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
          on ? "translate-x-4" : "translate-x-0.5"
        }`}
      />
    </button>
  );
}

function PreviewTag({ children }: { children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-amber-700 ring-1 ring-inset ring-amber-200">
      {children}
    </span>
  );
}

// A response probe that never throws: distinguishes "not landed yet" (404) from
// a real error so the UI can degrade honestly instead of faking data.
async function probe<T>(
  path: string,
  token: string | null,
  init?: RequestInit,
): Promise<{ ok: boolean; status: number; data: T | null }> {
  if (!token) return { ok: false, status: 0, data: null };
  try {
    const res = await apiFetch(path, { token, ...init });
    let data: T | null = null;
    if (res.ok) {
      try {
        data = (await res.json()) as T;
      } catch {
        data = null;
      }
    }
    return { ok: res.ok, status: res.status, data };
  } catch {
    return { ok: false, status: 0, data: null };
  }
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------
export default function CalendarAutoJoin() {
  const { token } = useAuth();

  // Connection ----------------------------------------------------------------
  const [connected, setConnected] = useState(false);
  const [email, setEmail] = useState<string | null>(null);
  // Whether a live backend confirmed the status (vs. session-local param truth).
  const [statusLive, setStatusLive] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);
  // Set when /start reports the connect surface is off in this environment
  // (404 flag-off / 503 no-key / 403 pilot-allowlist). Honest, not silent.
  const [envNote, setEnvNote] = useState<string | null>(null);
  const [connecting, setConnecting] = useState(false);
  // Two-step disconnect: click Disconnect -> confirm -> DELETE the connection.
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);

  // Rules ---------------------------------------------------------------------
  const [rules, setRules] = useState<AutoJoinRules>(DEFAULT_RULES);
  const [rulesLive, setRulesLive] = useState(false); // persisted to a real API

  // Upcoming events -----------------------------------------------------------
  const [events, setEvents] = useState<UpcomingEvent[]>([]);
  const [eventsLive, setEventsLive] = useState(false);

  // --- 1. Read the OAuth callback params, then probe live status -------------
  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    const err = params.get("calendar_error");
    const justConnected = params.get("connected") === "google";
    if (err) setConnectError(ERROR_COPY[err] ?? `Connection failed (${err}).`);
    if (justConnected) setConnected(true);
    // Clean the query so a refresh doesn't re-trigger the banner.
    if (err || justConnected) {
      const clean = window.location.pathname + window.location.hash;
      window.history.replaceState({}, "", clean);
    }
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      const s = await probe<CalendarStatus>("/calendar/status", token);
      if (!alive) return;
      if (s.ok && s.data) {
        setConnected(s.data.connected);
        setEmail(s.data.email);
        setStatusLive(true);
      }
      // 404 / not-landed: keep the session-local `connected` from the param.
    })();
    return () => {
      alive = false;
    };
  }, [token]);

  // --- 2. Load rules + events once we believe we're connected ----------------
  useEffect(() => {
    if (!connected) return;
    let alive = true;
    (async () => {
      const r = await probe<AutoJoinRules>("/calendar/rules", token);
      if (alive && r.ok && r.data) {
        setRules(r.data);
        setRulesLive(true);
      }
      const e = await probe<{ events: UpcomingEvent[] }>(
        "/calendar/events",
        token,
      );
      if (alive && e.ok && e.data) {
        setEvents(e.data.events ?? []);
        setEventsLive(true);
      }
    })();
    return () => {
      alive = false;
    };
  }, [connected, token]);

  // --- Connect ---------------------------------------------------------------
  const handleConnect = useCallback(async () => {
    if (!token || connecting) return;
    setConnecting(true);
    setEnvNote(null);
    // NUM-1444: the other half of the capture-path fork. Fires on intent; a
    // non-whitelisted user is then gated server-side (calendar_connect_gated).
    capture("capture_path_selected", { path: "connect_calendar" });
    try {
      // credentials:"include" so the browser stores the HttpOnly state-binding
      // cookie /start sets; the OAuth callback requires it to match the state
      // nonce (NUM-1340 CSRF fix).
      const res = await apiFetch("/auth/google/calendar/start", {
        token,
        credentials: "include",
      });
      if (res.ok) {
        const body = (await res.json()) as { auth_url: string };
        window.location.href = body.auth_url;
        return; // navigating away
      }
      if (res.status === 404) {
        setEnvNote(
          "Calendar connect isn't enabled in this environment yet. It's live for pilot workspaces.",
        );
      } else if (res.status === 503) {
        setEnvNote(
          "Calendar connect isn't available in this environment yet (encryption key not configured).",
        );
      } else if (res.status === 403) {
        setEnvNote(
          "Calendar connect is limited to pilot users right now. Ask us to add your workspace.",
        );
      } else {
        setEnvNote("Couldn't start the connect flow. Please try again.");
      }
    } catch {
      setEnvNote("Couldn't reach the server to start the connect flow.");
    } finally {
      setConnecting(false);
    }
  }, [token, connecting]);

  // --- Disconnect (NUM-1261) -------------------------------------------------
  // DELETE /calendar/connection: the backend best-effort revokes the grant at
  // Google, then deletes the stored row. On success we return the panel to the
  // Connect state and drop any loaded rules/events.
  const handleDisconnect = useCallback(async () => {
    if (!token || disconnecting) return;
    setDisconnecting(true);
    setConnectError(null);
    try {
      const res = await apiFetch("/calendar/connection", {
        token,
        method: "DELETE",
      });
      if (res.ok) {
        setConnected(false);
        setEmail(null);
        setStatusLive(false);
        setRules(DEFAULT_RULES);
        setRulesLive(false);
        setEvents([]);
        setEventsLive(false);
        setConfirmDisconnect(false);
      } else {
        setConnectError("Couldn't disconnect the calendar. Please try again.");
      }
    } catch {
      setConnectError("Couldn't reach the server to disconnect. Please try again.");
    } finally {
      setDisconnecting(false);
    }
  }, [token, disconnecting]);

  // --- Rules mutations (optimistic; persist when the API is live) -------------
  const persistRules = useCallback(
    async (next: AutoJoinRules) => {
      setRules(next);
      const r = await probe<AutoJoinRules>("/calendar/rules", token, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(next),
      });
      setRulesLive(r.ok);
    },
    [token],
  );

  const toggleEvent = useCallback(
    async (id: string, join: boolean) => {
      setEvents((prev) =>
        prev.map((e) => (e.id === id ? { ...e, join } : e)),
      );
      await probe(`/calendar/events/${id}`, token, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ join }),
      });
    },
    [token],
  );

  // ---------------------------------------------------------------------------
  return (
    <div className="mx-auto max-w-3xl">
      {/* Header */}
      <div className="mb-2 flex items-center gap-2">
        <Calendar width={20} height={20} className="text-bronze-deep" />
        <h1 className="text-xl font-semibold text-gray-900">
          Calendar auto-join
        </h1>
      </div>
      <p className="mb-8 text-sm leading-relaxed text-gray-600">
        Connect Google Calendar so Numi knows when to join, no more pasting
        links. You stay in control of exactly which meetings it joins.
      </p>

      {/* Callback error banner */}
      {connectError && (
        <div className="mb-6 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3">
          <WarningTriangle
            width={16}
            height={16}
            className="mt-0.5 shrink-0 text-red-500"
          />
          <p className="text-sm text-red-700">{connectError}</p>
        </div>
      )}

      {/* 1. Connection card */}
      <section className="mb-8 rounded-xl border border-gray-200/80 bg-white p-5">
        {connected ? (
          <div>
            <div className="flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-full bg-green-100">
                <Check width={13} height={13} className="text-green-700" />
              </span>
              <span className="text-sm font-semibold text-gray-900">
                Google Calendar connected
              </span>
            </div>
            <p className="mt-2 pl-8 text-sm text-gray-600">
              {email ? (
                <>
                  Reading availability from{" "}
                  <span className="font-medium text-gray-800">{email}</span>.
                </>
              ) : (
                <>Numi is reading your calendar to know when to join.</>
              )}
              {!statusLive && (
                <span className="text-gray-400">
                  {" "}
                  Confirmed for this session; the live status view ships with
                  the scheduler.
                </span>
              )}
            </p>
            {confirmDisconnect ? (
              <div className="mt-3 ml-8 flex flex-col gap-2 rounded-lg border border-gray-200 bg-surface/60 px-3 py-2.5">
                <p className="text-xs leading-relaxed text-gray-600">
                  Disconnect Google Calendar? Numi will stop auto-joining and
                  delete the stored calendar access. You can reconnect anytime.
                </p>
                <div className="flex items-center gap-4">
                  <button
                    type="button"
                    onClick={handleDisconnect}
                    disabled={disconnecting}
                    className="inline-flex items-center gap-1.5 rounded-md bg-red-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-red-700 disabled:opacity-50"
                  >
                    {disconnecting ? "Disconnecting…" : "Disconnect"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmDisconnect(false)}
                    disabled={disconnecting}
                    className="text-xs font-medium text-gray-500 hover:text-gray-700 disabled:opacity-50"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <div className="mt-3 ml-8 flex items-center gap-4">
                <button
                  type="button"
                  onClick={handleConnect}
                  disabled={connecting}
                  className="inline-flex items-center gap-1.5 text-sm font-medium text-bronze-deep hover:text-bronze disabled:opacity-50"
                >
                  <RefreshDouble width={14} height={14} />
                  Reconnect
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDisconnect(true)}
                  className="inline-flex items-center gap-1.5 text-sm font-medium text-gray-500 hover:text-red-600"
                >
                  <Xmark width={14} height={14} />
                  Disconnect
                </button>
              </div>
            )}
          </div>
        ) : (
          <div>
            <h2 className="text-sm font-semibold text-gray-900">
              Connect Google Calendar
            </h2>
            {/* SOVEREIGNTY COPY — rendered at connect time. Do not soften. */}
            <div className="mt-3 flex items-start gap-2 rounded-lg bg-surface/70 px-3 py-2.5">
              <Shield
                width={15}
                height={15}
                className="mt-0.5 shrink-0 text-bronze-deep"
              />
              <p className="text-[13px] leading-relaxed text-gray-700">
                Connecting reads your calendar metadata (event titles, times, and
                meeting links) through Google&apos;s US API so Numi knows when to
                join. Your meeting content, the audio, transcript, and summary,
                never leaves the EU.
              </p>
            </div>
            <button
              type="button"
              onClick={handleConnect}
              disabled={connecting || !token}
              className="mt-4 inline-flex items-center gap-2 rounded-lg bg-gray-900 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-gray-800 disabled:opacity-50"
            >
              <Calendar width={15} height={15} />
              {connecting ? "Opening Google…" : "Connect Google Calendar"}
              {!connecting && <ArrowRight width={14} height={14} />}
            </button>

            <p className="mt-3 text-xs leading-relaxed text-gray-500">
              Numi only gets read-only access to your calendar.
            </p>

            {envNote && (
              <p className="mt-3 flex items-start gap-1.5 text-xs text-amber-700">
                <WarningTriangle
                  width={13}
                  height={13}
                  className="mt-0.5 shrink-0"
                />
                {envNote}
              </p>
            )}
          </div>
        )}
      </section>

      {/* 2. Auto-join rules */}
      <section className="mb-8">
        <div className="mb-1 flex items-center gap-2">
          <h2 className="text-sm font-semibold text-gray-900">
            Auto-join rules
          </h2>
          {connected && !rulesLive && <PreviewTag>Preview</PreviewTag>}
        </div>
        <p className="mb-3 text-xs leading-relaxed text-gray-500">
          {connected
            ? rulesLive
              ? "Numi joins meetings that match this rule. Changes save automatically."
              : "Set your preference now. Auto-join starts dispatching when the scheduler backend ships. Nothing joins automatically until then."
            : "Connect your calendar above to choose which meetings Numi joins."}
        </p>

        <div
          className={`rounded-xl border border-gray-200/80 bg-white ${
            connected ? "" : "pointer-events-none opacity-50"
          }`}
          aria-disabled={!connected}
        >
          {/* Master toggle */}
          <div className="flex items-center justify-between border-b border-gray-100 px-5 py-3.5">
            <div>
              <p className="text-sm font-medium text-gray-900">
                Auto-join my meetings
              </p>
              <p className="text-xs text-gray-500">
                Master switch. Off means Numi only joins when you invite it
                manually.
              </p>
            </div>
            <Toggle
              on={rules.enabled}
              disabled={!connected}
              label="Auto-join my meetings"
              onChange={(next) => persistRules({ ...rules, enabled: next })}
            />
          </div>

          {/* Scope */}
          <div
            className={`px-5 py-3.5 ${
              rules.enabled ? "" : "opacity-50"
            }`}
          >
            <p className="mb-2.5 text-xs font-medium uppercase tracking-wide text-gray-400">
              Which meetings
            </p>
            <div className="space-y-1.5">
              {SCOPE_OPTIONS.map((opt) => {
                const active = rules.scope === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    disabled={!connected || !rules.enabled}
                    onClick={() =>
                      persistRules({ ...rules, scope: opt.value })
                    }
                    className={`flex w-full items-start gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors ${
                      active
                        ? "border-bronze-deep/40 bg-bronze-deep/5"
                        : "border-gray-200 hover:border-gray-300 hover:bg-gray-50"
                    } ${!rules.enabled ? "cursor-not-allowed" : ""}`}
                  >
                    <span
                      className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                        active
                          ? "border-bronze-deep bg-bronze-deep"
                          : "border-gray-300"
                      }`}
                    >
                      {active && (
                        <span className="h-1.5 w-1.5 rounded-full bg-white" />
                      )}
                    </span>
                    <span className="flex-1">
                      <span className="flex items-center gap-1.5 text-sm font-medium text-gray-900">
                        <span className="text-gray-400">{opt.icon}</span>
                        {opt.label}
                      </span>
                      <span className="mt-0.5 block text-xs text-gray-500">
                        {opt.hint}
                      </span>
                    </span>
                  </button>
                );
              })}
            </div>
            <p className="mt-2.5 text-xs text-gray-500">
              Whatever you pick, Numi only joins meetings you organize, meetings
              a colleague organizes, or meetings you have accepted. An invite
              from a stranger you never responded to is never joined. You can
              still send Numi to any single meeting from the list above.
            </p>
          </div>
        </div>
      </section>

      {/* 3. Upcoming meetings */}
      <section className="mb-4">
        <div className="mb-1 flex items-center gap-2">
          <h2 className="text-sm font-semibold text-gray-900">
            Upcoming meetings
          </h2>
          {connected && !eventsLive && <PreviewTag>Preview</PreviewTag>}
        </div>
        <p className="mb-3 text-xs leading-relaxed text-gray-500">
          Override the rule for any single meeting.
        </p>

        <div className="rounded-xl border border-gray-200/80 bg-white">
          {!connected ? (
            <div className="flex flex-col items-center gap-2 px-5 py-10 text-center">
              <Clock width={20} height={20} className="text-gray-300" />
              <p className="text-sm text-gray-500">
                Connect your calendar to see upcoming meetings.
              </p>
            </div>
          ) : events.length === 0 ? (
            <div className="flex flex-col items-center gap-2 px-5 py-10 text-center">
              <Clock width={20} height={20} className="text-gray-300" />
              <p className="text-sm text-gray-500">
                {eventsLive
                  ? "No upcoming meetings on your calendar."
                  : "Your upcoming meetings will appear here once the scheduler backend ships."}
              </p>
            </div>
          ) : (
            <ul className="divide-y divide-gray-100">
              {events.map((ev) => (
                <li
                  key={ev.id}
                  className="flex items-center justify-between gap-3 px-5 py-3"
                >
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-gray-900">
                      {ev.title ?? "Untitled meeting"}
                    </p>
                    <p className="mt-0.5 flex items-center gap-2 text-xs text-gray-500">
                      {ev.start && (
                        <span className="inline-flex items-center gap-1">
                          <Clock width={11} height={11} />
                          {formatWhen(ev.start)}
                        </span>
                      )}
                      {ev.is_external && (
                        <span className="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-600">
                          External
                        </span>
                      )}
                      {ev.has_meet_link && (
                        <span className="inline-flex items-center gap-0.5 text-[10px] text-gray-500">
                          <LinkIcon width={10} height={10} />
                          Video link
                        </span>
                      )}
                    </p>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <span
                      className={`text-xs font-medium ${
                        ev.join ? "text-green-700" : "text-gray-400"
                      }`}
                    >
                      {ev.join ? "Joining" : "Skip"}
                    </span>
                    <Toggle
                      on={ev.join}
                      label={`Join ${ev.title ?? "meeting"}`}
                      onChange={(next) => toggleEvent(ev.id, next)}
                    />
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </div>
  );
}

// Compact local-time label for an event start. Falls back to the raw value if
// it isn't a parseable date, so we never render "Invalid Date".
function formatWhen(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}
