"use client";

// NUM-1364: the Discover tab on /meet/integrations — a demand-capture catalog.
// Buttons say Request, never Connect: none of these integrations exist yet and
// we build them in request order. Every workspace member sees the same counts
// (GET /integrations/requests) and can toggle their own request (POST /
// DELETE). The "Other" card posts a free-form other_url for tools we missed.
//
// Cards are deliberately logo-less (no trademark lifts): name + one line of
// what the integration would do. Counts come only from the backend — a fetch
// failure renders a real error state with retry, never fabricated numbers
// (no-mock rule).

import { useCallback, useEffect, useState } from "react";
import {
  Check,
  Group,
  Plus,
  RefreshDouble,
  Search,
  WarningTriangle,
} from "iconoir-react";
import { apiFetch } from "@/app/lib/api";
import { useAuth } from "@/app/context/AuthContext";

// Display-side copy of the catalog. The backend keeps the authoritative key
// list (app/api/integration_requests.py TOOL_KEYS) and rejects unknown keys —
// keep the two in sync when adding a tool.
const CATALOG: { key: string; name: string; blurb: string }[] = [
  {
    key: "outline",
    name: "Outline",
    blurb: "Publish meeting summaries to your team's Outline wiki.",
  },
  {
    key: "google_docs",
    name: "Google Docs",
    blurb: "Export summaries and transcripts as Google Docs.",
  },
  {
    key: "google_drive",
    name: "Google Drive",
    blurb: "Save recordings and transcripts to a Drive folder you choose.",
  },
  {
    key: "slack",
    name: "Slack",
    blurb: "Post the recap to a channel right after the call ends.",
  },
  {
    key: "hubspot",
    name: "HubSpot",
    blurb: "Log meetings and next steps on your contacts and deals.",
  },
  {
    key: "salesforce",
    name: "Salesforce",
    blurb: "Sync meeting outcomes straight to opportunities.",
  },
  {
    key: "zoom_capture",
    name: "Zoom capture",
    blurb: "Let Numi join and capture your Zoom meetings.",
  },
  {
    key: "outlook_calendar",
    name: "Microsoft Outlook Calendar",
    blurb: "Auto-join meetings from your Outlook calendar.",
  },
  {
    key: "teams_delivery",
    name: "Microsoft Teams delivery",
    blurb: "Deliver recaps into Microsoft Teams channels.",
  },
  {
    key: "notion",
    name: "Notion",
    blurb: "File meeting notes into a Notion database.",
  },
];

interface ToolRequestState {
  count: number;
  requested_by_me: boolean;
}

export default function IntegrationsDiscover() {
  const { token } = useAuth();

  // null = not loaded yet (loading or error); counts are never invented.
  const [requests, setRequests] = useState<Record<string, ToolRequestState> | null>(
    null,
  );
  const [loadError, setLoadError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const [otherUrl, setOtherUrl] = useState("");
  const [otherState, setOtherState] = useState<
    "idle" | "sending" | "sent" | "invalid" | "failed"
  >("idle");

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setLoadError(false);
    try {
      const res = await apiFetch("/integrations/requests", { token });
      if (!res.ok) throw new Error(`GET /integrations/requests ${res.status}`);
      const body: {
        requests: { tool_key: string; count: number; requested_by_me: boolean }[];
      } = await res.json();
      const map: Record<string, ToolRequestState> = {};
      for (const r of body.requests) {
        map[r.tool_key] = { count: r.count, requested_by_me: r.requested_by_me };
      }
      setRequests(map);
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = useCallback(
    async (key: string) => {
      if (!token || requests === null) return;
      const mine = requests[key]?.requested_by_me ?? false;
      setBusyKey(key);
      try {
        if (mine) {
          const res = await apiFetch(`/integrations/requests/${key}`, {
            token,
            method: "DELETE",
          });
          if (!res.ok) throw new Error(`DELETE ${res.status}`);
          setRequests((prev) => {
            if (!prev) return prev;
            const cur = prev[key] ?? { count: 1, requested_by_me: true };
            return {
              ...prev,
              [key]: {
                count: Math.max(0, cur.count - 1),
                requested_by_me: false,
              },
            };
          });
        } else {
          const res = await apiFetch("/integrations/requests", {
            token,
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ tool_key: key }),
          });
          if (!res.ok) throw new Error(`POST ${res.status}`);
          const body: ToolRequestState & { tool_key: string } = await res.json();
          setRequests((prev) =>
            prev
              ? {
                  ...prev,
                  [key]: {
                    count: body.count,
                    requested_by_me: body.requested_by_me,
                  },
                }
              : prev,
          );
        }
      } catch {
        // A failed toggle leaves state untouched; the retry path is the
        // button itself. Refresh counts so we do not drift from the server.
        void load();
      } finally {
        setBusyKey(null);
      }
    },
    [token, requests, load],
  );

  const submitOther = useCallback(async () => {
    if (!token) return;
    const url = otherUrl.trim();
    if (!/^https?:\/\/.+/.test(url)) {
      setOtherState("invalid");
      return;
    }
    setOtherState("sending");
    try {
      const res = await apiFetch("/integrations/requests", {
        token,
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ other_url: url }),
      });
      if (res.status === 422) {
        setOtherState("invalid");
        return;
      }
      if (!res.ok) throw new Error(`POST ${res.status}`);
      setOtherUrl("");
      setOtherState("sent");
    } catch {
      setOtherState("failed");
    }
  }, [token, otherUrl]);

  return (
    <div className="mx-auto max-w-3xl">
      <div className="mb-2 flex items-center gap-2">
        <Search width={20} height={20} className="text-bronze-deep" />
        <h1 className="text-xl font-semibold text-gray-900">Discover</h1>
      </div>
      <p className="mb-6 text-sm leading-relaxed text-gray-600">
        These integrations do not exist yet. We build them in request order, so
        hit Request on what your team needs. Everyone in your workspace sees the
        tally.
      </p>

      {loadError && (
        <div className="mb-4 flex items-center justify-between rounded-lg border border-amber-300 bg-amber-50 px-3 py-2">
          <p className="flex items-center gap-1.5 text-xs text-amber-800">
            <WarningTriangle width={13} height={13} />
            Request counts could not be loaded.
          </p>
          <button
            type="button"
            onClick={() => void load()}
            className="inline-flex items-center gap-1 text-xs font-medium text-amber-800 hover:text-amber-900"
          >
            <RefreshDouble width={12} height={12} /> Retry
          </button>
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        {CATALOG.map((tool) => {
          const state = requests?.[tool.key];
          const mine = state?.requested_by_me ?? false;
          const count = state?.count ?? 0;
          const busy = busyKey === tool.key;
          return (
            <div
              key={tool.key}
              className="flex flex-col rounded-xl border border-gray-200/70 bg-paper p-4"
            >
              <div className="mb-1 flex items-start justify-between gap-2">
                <span className="text-sm font-semibold text-gray-900">
                  {tool.name}
                </span>
                {count > 0 && (
                  <span
                    className="inline-flex shrink-0 items-center gap-1 rounded-full bg-surface px-2 py-0.5 text-[11px] font-medium text-gray-600"
                    title={`${count} ${count === 1 ? "request" : "requests"} in your workspace`}
                  >
                    <Group width={11} height={11} className="text-bronze-deep" />
                    {count}
                  </span>
                )}
              </div>
              <p className="mb-3 flex-1 text-xs leading-relaxed text-gray-600">
                {tool.blurb}
              </p>
              <button
                type="button"
                onClick={() => void toggle(tool.key)}
                disabled={busy || loading || requests === null}
                className={`inline-flex w-fit items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                  mine
                    ? "border-bronze-deep/40 bg-bronze-wash text-bronze-deep"
                    : "border-gray-200/70 bg-paper text-gray-700 hover:border-bronze-deep/40 hover:text-bronze-deep"
                }`}
              >
                {mine ? (
                  <>
                    <Check width={13} height={13} /> Requested
                  </>
                ) : (
                  <>
                    <Plus width={13} height={13} /> Request
                  </>
                )}
              </button>
            </div>
          );
        })}

        {/* "Other" card: free-form URL for tools we missed. The URL is sent
            as data only; it is never rendered back as a link anywhere. */}
        <div className="flex flex-col rounded-xl border border-dashed border-gray-300 bg-paper p-4">
          <span className="mb-1 text-sm font-semibold text-gray-900">Other</span>
          <p className="mb-3 text-xs leading-relaxed text-gray-600">
            Tool we missed? Paste its link and we will size the demand.
          </p>
          {otherState === "sent" ? (
            <div className="flex items-center justify-between">
              <p className="flex items-center gap-1.5 text-xs font-medium text-bronze-deep">
                <Check width={13} height={13} /> Noted. Thanks for the pointer.
              </p>
              <button
                type="button"
                onClick={() => setOtherState("idle")}
                className="text-xs text-gray-500 hover:text-bronze-deep"
              >
                Add another
              </button>
            </div>
          ) : (
            <>
              <div className="flex gap-2">
                <input
                  type="url"
                  value={otherUrl}
                  onChange={(e) => {
                    setOtherUrl(e.target.value);
                    if (otherState === "invalid" || otherState === "failed") {
                      setOtherState("idle");
                    }
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void submitOther();
                  }}
                  placeholder="https://tool-you-need.example"
                  className="min-w-0 flex-1 rounded-lg border border-gray-200/70 bg-white px-2.5 py-1.5 text-xs text-gray-900 placeholder:text-gray-400 focus:border-bronze-deep/50 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => void submitOther()}
                  disabled={otherState === "sending" || !token}
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-gray-200/70 bg-paper px-3 py-1.5 text-xs font-medium text-gray-700 hover:border-bronze-deep/40 hover:text-bronze-deep disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {otherState === "sending" ? "Sending" : "Request"}
                </button>
              </div>
              {otherState === "invalid" && (
                <p className="mt-1.5 text-[11px] text-amber-700">
                  That does not look like a link. It needs to start with http://
                  or https://.
                </p>
              )}
              {otherState === "failed" && (
                <p className="mt-1.5 text-[11px] text-amber-700">
                  Could not send the request. Please try again.
                </p>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
