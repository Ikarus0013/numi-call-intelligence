"use client";

// NUM-1079 (child of NUM-1064): meeting detail — diarized transcript +
// grounded summary. Polls while the meeting is still processing, then renders
// the summarize_meeting() payload (summary, key topics, action items with
// neutral Speaker owners, decisions) and the Speaker 1..N transcript.
//
// NUM-1102 (workstream C): the "do-something" layer on top of that data —
// copy/download export, a discoverable Integrations panel that mints a
// read-only MCP/API token (NUM-1066 surface) with a runnable example, and a
// "what's possible" card row of REAL capabilities.

import { useState, useEffect, useCallback, useRef, type ReactNode } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";
import { capture } from "@/app/lib/posthog";
import { useMeetOnboarding } from "@/app/hooks/useMeetOnboarding";
import { useApiTokens } from "@/app/hooks/useApiTokens";
import {
  SharePanel,
  VisibilityBadge,
  type MeetingVisibility,
} from "@/components/meet/MeetingSharing";
import {
  NavArrowLeft,
  NavArrowDown,
  Check,
  WarningTriangle,
  Message,
  Copy,
  ClipboardCheck,
  Download,
  Terminal,
  Sparks,
  Code,
  Key,
  Trash,
  Plus,
  Refresh,
} from "iconoir-react";

interface ActionItem {
  text: string;
  owner_speaker?: string;
  verbatim_quote?: string;
}
interface Decision {
  text: string;
  verbatim_quote?: string;
}
interface MeetingSummary {
  summary: string;
  key_topics?: string[];
  action_items?: ActionItem[];
  decisions?: Decision[];
}
// NUM-1443: first-class Doer objects returned alongside the summary. Richer than
// the summary-blob items (a durable id + best-effort `owner` already resolved
// server-side via the speaker-name overlay, an optional due-date, a source
// timestamp for "jump to this moment", and an open/done status). Empty until
// DOER_EXTRACTION_ENABLED is on, so the view falls back to the summary blob.
interface DoerActionItem {
  id: string;
  title: string;
  owner_speaker?: string | null;
  owner?: string | null;
  due_date?: string | null;
  source_quote?: string;
  source_timestamp?: number | null;
  status: "open" | "done";
}
interface DoerDecision {
  id: string;
  title: string;
  source_quote?: string;
  source_timestamp?: number | null;
}
interface Segment {
  start?: number;
  end?: number;
  text: string;
  speaker?: string;
}
// NUM-1275: one row of the manual speaker-naming roster — an acoustic label
// with the name (if any) the user assigned, plus how many turns it spoke.
interface SpeakerRosterRow {
  label: string;
  name?: string | null;
  turns: number;
}
interface MeetingDetail {
  meeting_id: string;
  title: string | null;
  status: string;
  language: string | null;
  language_confidence: number | null;
  uploaded_by: string | null;
  created_at: string | null;
  error_reason: string | null;
  // NUM-1551: machine-readable error class. "transcription_capacity" means the
  // recording is longer than we can process on current hardware, so a re-run
  // deterministically hits the same wall — the view hides the re-run control
  // (but keeps delete/retention). null for every other error.
  error_kind?: string | null;
  segments: Segment[] | null;
  summary: MeetingSummary | null;
  is_sample?: boolean;
  // NUM-1193: speaker separation fell open on the last pipeline pass, so every
  // segment is "Speaker 1" no matter how many people actually spoke. The view
  // must say so instead of presenting the transcript as a one-speaker meeting.
  diarization_degraded?: boolean;
  // NUM-1275: manual speaker-name overlay ({"Speaker 1": "Ruben"}) + the
  // derived roster driving the rename editor. `segments`/`summary` come back
  // RAW ("Speaker N") — the overlay is applied for display client-side so the
  // colour key stays on the stable label.
  speaker_names?: Record<string, string> | null;
  speakers?: SpeakerRosterRow[];
  // NUM-1443: first-class Doer objects (ACL-inherited from the meeting). Present
  // only once the meeting has been processed with DOER_EXTRACTION_ENABLED on.
  action_items?: DoerActionItem[];
  decisions?: DoerDecision[];
  // NUM-1363 (NUM-1290 C5): per-recording access state. `is_owner` is the
  // server's verdict on whether this caller would pass the owner-only sharing
  // guard, so it — not a client-side comparison of `uploaded_by` — decides
  // whether the share control is mounted at all.
  visibility?: string;
  is_owner?: boolean;
}

// Statuses the pipeline never advances past — stop polling and stop showing the
// "processing…" spinner. `no_speech` (NUM-1157) is terminal but NOT a failure:
// a silent/wrong-source capture whose transcript was a Whisper hallucination.
const TERMINAL_STATUSES = new Set(["done", "error", "no_speech"]);

// NUM-1159: below this constrained-detector confidence we surface a "detected X
// — not sure, change?" prompt instead of silently trusting the pick. A low
// value means either the true language is outside en/de/nl or it was close to a
// coin-flip between two of them; the fix is a one-click re-run forcing the right
// language (the Re-analyze control below).
const LANG_LOW_CONFIDENCE_THRESHOLD = 0.6;

// NUM-1332: language display names + all view copy now come from i18n
// (meetView.langNames.* / meetView.detail.*). Only en/de/nl are localised; any
// other detected code falls back to its uppercase form.
const LOCALISED_LANGS = new Set(["en", "de", "nl"]);

// Rich-text chunk renderer for i18n strings that emphasise a word via a <b> tag.
const bold = (chunks: ReactNode) => <span className="font-medium">{chunks}</span>;

// NUM-1332 (S9): compact mm:ss (or h:mm:ss past an hour) for the processing
// banner's elapsed clock, so a long upload reads as "working", not "hung".
function formatElapsed(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  const mm = mins.toString().padStart(hrs > 0 ? 2 : 1, "0");
  const ss = secs.toString().padStart(2, "0");
  return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`;
}

// NUM-1102 / NUM-1156: the read-only MCP/API token types now live with the
// shared useApiTokens hook (ApiTokenInfo / MintTokenResponse).

// ---------------------------------------------------------------------------
// NUM-1102 export helpers — turn a processed meeting's grounded outputs into
// copy/download payloads. Deliberately plain text / Markdown so the result
// pastes cleanly into Notion, a CRM note, an email, or a ticket.
// ---------------------------------------------------------------------------

// NUM-1275: resolve an acoustic label ("Speaker 1") to its assigned name, if
// the user named it; otherwise the label stands.
function displaySpeaker(
  label: string | undefined,
  names?: Record<string, string> | null,
): string {
  if (!label) return "Speaker";
  const mapped = names?.[label];
  return mapped && mapped.trim() ? mapped : label;
}

// Substitute whole-label mentions ("Speaker 2") inside prose with the assigned
// name. Longest label first + a right boundary that forbids a trailing word
// char, so replacing "Speaker 1" never mangles "Speaker 12". Mirrors the
// backend overlay used on the read-only API.
function applyNamesToText(
  text: string,
  names?: Record<string, string> | null,
): string {
  if (!text || !names) return text;
  let out = text;
  for (const label of Object.keys(names).sort((a, b) => b.length - a.length)) {
    const name = names[label];
    if (!name || !name.trim()) continue;
    const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    out = out.replace(new RegExp(`\\b${escaped}\\b(?!\\w)`, "g"), () => name);
  }
  return out;
}

function summaryToText(m: MeetingDetail): string {
  const s = m.summary;
  if (!s) return "";
  const names = m.speaker_names;
  const lines: string[] = [];
  if (m.title) lines.push(m.title, "");
  if (s.summary) lines.push(applyNamesToText(s.summary, names), "");
  if (s.key_topics && s.key_topics.length > 0) {
    lines.push(
      "Key topics: " + s.key_topics.map((t) => applyNamesToText(t, names)).join(", "),
      "",
    );
  }
  return lines.join("\n").trim();
}

function actionItemsToText(m: MeetingDetail): string {
  const items = m.summary?.action_items;
  if (!items || items.length === 0) return "";
  return items
    .map((a) => {
      const owner =
        a.owner_speaker && a.owner_speaker !== "unassigned"
          ? ` (${displaySpeaker(a.owner_speaker, m.speaker_names)})`
          : "";
      return `- ${a.text}${owner}`;
    })
    .join("\n");
}

// Full Markdown document: summary + topics + action items + decisions +
// diarized transcript. This is the "download" artifact.
function meetingToMarkdown(m: MeetingDetail): string {
  const out: string[] = [];
  out.push(`# ${m.title || "Meeting"}`);
  const meta: string[] = [];
  if (m.language) meta.push(m.language.toUpperCase());
  if (m.created_at) meta.push(new Date(m.created_at).toLocaleString());
  if (meta.length) out.push(`_${meta.join(" · ")}_`);
  const names = m.speaker_names;
  const s = m.summary;
  if (s?.summary) {
    out.push("", "## Summary", "", applyNamesToText(s.summary, names));
  }
  if (s?.key_topics && s.key_topics.length > 0) {
    out.push(
      "", "## Key topics", "",
      s.key_topics.map((t) => `- ${applyNamesToText(t, names)}`).join("\n"),
    );
  }
  const ai = actionItemsToText(m);
  if (ai) out.push("", "## Action items", "", ai);
  if (s?.decisions && s.decisions.length > 0) {
    out.push(
      "", "## Decisions", "",
      s.decisions.map((d) => `- ${applyNamesToText(d.text, names)}`).join("\n"),
    );
  }
  if (m.segments && m.segments.length > 0) {
    out.push("", "## Transcript", "");
    if (m.diarization_degraded) {
      out.push(
        "_Speaker separation was unavailable for this recording; all lines are labelled Speaker 1._",
        "",
      );
    }
    for (const seg of m.segments) {
      out.push(`**${displaySpeaker(seg.speaker, m.speaker_names)}:** ${seg.text}`);
    }
  }
  return out.join("\n") + "\n";
}

function downloadFile(filename: string, content: string, type = "text/markdown") {
  const blob = new Blob([content], { type: `${type};charset=utf-8` });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

// Stable pastel per neutral speaker label so the transcript reads at a glance.
const SPEAKER_COLORS = [
  "bg-bronze-deep",
  "bg-blue-500",
  "bg-emerald-500",
  "bg-purple-500",
  "bg-amber-500",
  "bg-rose-500",
];
function speakerColor(label: string): string {
  const n = parseInt(label.replace(/\D/g, ""), 10);
  if (!Number.isNaN(n) && n > 0) return SPEAKER_COLORS[(n - 1) % SPEAKER_COLORS.length];
  return "bg-gray-400";
}

export default function MeetingDetailPage() {
  const { token, currentUser } = useAuth();
  const t = useTranslations("meetOnboarding");
  const tv = useTranslations("meetView");
  const onboarding = useMeetOnboarding(currentUser?.user_id);
  const { markViewedSummary, markTriedAction } = onboarding;
  const router = useRouter();
  const params = useParams<{ meetingId: string }>();
  const meetingId = params?.meetingId;
  const [meeting, setMeeting] = useState<MeetingDetail | null>(null);
  const [loading, setLoading] = useState(true);
  // NUM-1332 (S2): distinguish a real 404 from a transient/auth blip so we stop
  // rendering "Meeting not found." for a 500 or a network hiccup, and can offer
  // a retry. Only consulted while `meeting` is still null (a blip mid-poll never
  // blows away an already-loaded meeting).
  const [loadError, setLoadError] = useState<"notfound" | "transient" | null>(null);
  // Transient "Copied" affordance, keyed so multiple copy buttons are independent.
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  // NUM-1160: re-run (force-language) + hard-delete controls.
  const [rerunLang, setRerunLang] = useState<string>("");
  const [rerunning, setRerunning] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [retentionPolicy, setRetentionPolicy] = useState<string>("");
  // NUM-1275: manual speaker-naming editor. Draft is seeded from the roster and
  // sent whole on save (the PATCH replaces the stored overlay).
  const [nameDraft, setNameDraft] = useState<Record<string, string>>({});
  const [savingNames, setSavingNames] = useState(false);
  const [namesSaved, setNamesSaved] = useState(false);
  // NUM-1363: how many groups this meeting is shared to. The detail response
  // deliberately does not carry it (the owner-only GET /shares is the authority),
  // so it stays null until the share panel has actually read that list — and the
  // header badge holds off rather than flashing a wrong "Private" at an owner
  // whose meeting is in fact shared.
  const [shareCount, setShareCount] = useState<number | null>(null);
  // NUM-1368: Chat sources deep-link into a transcript position via ?t=<sec>.
  // Read from window.location (not useSearchParams) to avoid the Suspense
  // boundary requirement; applied once, after segments are available.
  const [highlightIdx, setHighlightIdx] = useState<number | null>(null);
  const deepLinkAppliedRef = useRef(false);

  const copy = useCallback(async (text: string, key: string) => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Fallback for browsers/contexts without the async clipboard API.
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch {
        /* give up silently — nothing to surface usefully */
      }
      ta.remove();
    }
    setCopiedKey(key);
    // NUM-1101: using any copy/export completes the "try one action" step.
    markTriedAction();
    setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1500);
  }, [markTriedAction]);

  const fetchMeeting = useCallback(async () => {
    if (!token || !meetingId) return;
    try {
      const res = await apiFetch(`/meetings/${meetingId}`, { token });
      if (res.status === 404) {
        setLoadError("notfound");
        return;
      }
      if (!res.ok) {
        // 401/403/5xx or anything else: honest, retryable "could not load",
        // NOT "not found". Keep any meeting we already have on screen.
        setLoadError("transient");
        return;
      }
      setLoadError(null);
      setMeeting(await res.json());
    } catch {
      // Network error — transient and retryable.
      setLoadError("transient");
    } finally {
      setLoading(false);
    }
  }, [token, meetingId]);

  useEffect(() => {
    fetchMeeting();
  }, [fetchMeeting]);

  // NUM-1443 instrumentation: `action_items_viewed` fires once per meeting
  // visit, only when first-class Doer objects were actually materialised
  // (flag-on path) — the summary-blob fallback is not the Doer surface.
  // Counts/ids only, never titles or quote text.
  const viewedDoerRef = useRef<string | null>(null);
  useEffect(() => {
    if (!meeting?.meeting_id) return;
    if (!meeting.action_items?.length && !meeting.decisions?.length) return;
    if (viewedDoerRef.current === meeting.meeting_id) return;
    viewedDoerRef.current = meeting.meeting_id;
    capture("action_items_viewed", {
      meeting_id: meeting.meeting_id,
      action_item_count: meeting.action_items?.length ?? 0,
      decision_count: meeting.decisions?.length ?? 0,
    });
  }, [meeting?.meeting_id, meeting?.action_items, meeting?.decisions]);

  // NUM-1443: toggle an action item open/done. Optimistic flip, rolled back on
  // failure; `action_item_status_changed` is the Doer engagement event.
  const [togglingItemId, setTogglingItemId] = useState<string | null>(null);
  const toggleActionItem = useCallback(
    async (item: DoerActionItem) => {
      if (!token || !meetingId || togglingItemId) return;
      const newStatus = item.status === "done" ? "open" : "done";
      setTogglingItemId(item.id);
      setMeeting((m) =>
        m
          ? {
              ...m,
              action_items: m.action_items?.map((a) =>
                a.id === item.id ? { ...a, status: newStatus } : a,
              ),
            }
          : m,
      );
      try {
        const res = await apiFetch(
          `/meetings/${meetingId}/action-items/${item.id}`,
          {
            token,
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status: newStatus }),
          },
        );
        if (!res.ok) throw new Error(String(res.status));
        capture("action_item_status_changed", {
          action_item_id: item.id,
          new_status: newStatus,
        });
        markTriedAction();
      } catch {
        setMeeting((m) =>
          m
            ? {
                ...m,
                action_items: m.action_items?.map((a) =>
                  a.id === item.id ? { ...a, status: item.status } : a,
                ),
              }
            : m,
        );
      } finally {
        setTogglingItemId(null);
      }
    },
    [token, meetingId, togglingItemId, markTriedAction],
  );

  // NUM-1332 (S2): explicit retry from the error state.
  const retryLoad = useCallback(() => {
    setLoading(true);
    setLoadError(null);
    fetchMeeting();
  }, [fetchMeeting]);

  // NUM-1275: (re)seed the name editor from the roster whenever the meeting or
  // its overlay changes (e.g. after a save round-trips the canonical names).
  useEffect(() => {
    const roster = meeting?.speakers;
    if (!roster) return;
    const seed: Record<string, string> = {};
    for (const row of roster) seed[row.label] = row.name || "";
    setNameDraft(seed);
  }, [meeting?.meeting_id, meeting?.speaker_names, meeting?.speakers]);

  // NUM-1275: persist the manual speaker names. Sends the whole draft; the
  // backend sanitises, drops blanks, and returns the canonical overlay + roster
  // which we fold back into local state so the transcript/summary re-render with
  // the new names (no full refetch, no lost scroll).
  const saveNames = useCallback(async () => {
    if (!token || !meetingId || savingNames) return;
    setSavingNames(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/meetings/${meetingId}/speakers`, {
        token,
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ speaker_names: nameDraft }),
      });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        setActionError(b.detail || tv("detail.speakers.errSave", { status: res.status }));
        return;
      }
      const data = await res.json();
      setMeeting((m) =>
        m
          ? { ...m, speaker_names: data.speaker_names || null, speakers: data.speakers || [] }
          : m,
      );
      setNamesSaved(true);
      markTriedAction();
      setTimeout(() => setNamesSaved(false), 1800);
    } catch {
      setActionError(tv("detail.speakers.errSaveNetwork"));
    } finally {
      setSavingNames(false);
    }
  }, [token, meetingId, nameDraft, savingNames, markTriedAction]);

  // NUM-1160: retention policy shown next to the delete control, so retaining
  // the raw recording (to enable re-runs) is stated, not silent.
  useEffect(() => {
    if (!token) return;
    apiFetch("/meetings-config", { token })
      .then((r) => (r.ok ? r.json() : null))
      .then((c) => c?.retention_policy && setRetentionPolicy(c.retention_policy))
      .catch(() => {});
  }, [token]);

  // Re-run the pipeline on the stored recording, optionally forcing a language.
  // The backend flips status to `transcribing` and keeps the prior transcript/
  // summary until the new run lands; refetching resumes the processing poll.
  const rerun = useCallback(async () => {
    if (!token || !meetingId || rerunning) return;
    setRerunning(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/meetings/${meetingId}/rerun`, {
        token,
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: rerunLang || null }),
      });
      if (!res.ok) {
        const b = await res.json().catch(() => ({}));
        setActionError(b.detail || tv("detail.reanalyze.errRerun", { status: res.status }));
        return;
      }
      await fetchMeeting();
    } catch {
      setActionError(tv("detail.reanalyze.errRerunNetwork"));
    } finally {
      setRerunning(false);
    }
  }, [token, meetingId, rerunLang, rerunning, fetchMeeting]);

  // Hard-delete: removes the recording from MinIO + the transcript/summary row,
  // then returns to the list. Guarded behind an explicit confirm.
  const doDelete = useCallback(async () => {
    if (!token || !meetingId || deleting) return;
    setDeleting(true);
    setActionError(null);
    try {
      const res = await apiFetch(`/meetings/${meetingId}`, {
        token,
        method: "DELETE",
      });
      if (res.ok || res.status === 204) {
        router.push("/meetings");
        return;
      }
      const b = await res.json().catch(() => ({}));
      setActionError(b.detail || tv("detail.delete.err", { status: res.status }));
      setDeleting(false);
    } catch {
      setActionError(tv("detail.delete.errNetwork"));
      setDeleting(false);
    }
  }, [token, meetingId, deleting, router]);

  // NUM-1101: reading a grounded summary completes the "view summary"
  // onboarding step. Idempotent, so re-render churn is harmless.
  const hasSummary =
    meeting?.status === "done" && !!meeting.summary;
  useEffect(() => {
    if (hasSummary) markViewedSummary();
  }, [hasSummary, markViewedSummary]);

  // NUM-1368: scroll to and pulse the segment nearest the ?t= timestamp. The
  // target row exists in the same render that delivers `segments`, so the
  // rAF scroll below always finds its element.
  useEffect(() => {
    if (deepLinkAppliedRef.current) return;
    const segments = meeting?.segments;
    if (!segments || segments.length === 0) return;
    const raw = new URLSearchParams(window.location.search).get("t");
    if (raw == null) return;
    const target = Number(raw);
    if (!Number.isFinite(target) || target < 0) return;
    deepLinkAppliedRef.current = true;
    // Last segment starting at or before the target time (starts ascending).
    let idx = 0;
    for (let i = 0; i < segments.length; i++) {
      const start = segments[i].start;
      if (typeof start !== "number") continue;
      if (start <= target) idx = i;
      else break;
    }
    setHighlightIdx(idx);
    requestAnimationFrame(() => {
      const el = document.getElementById(`transcript-segment-${idx}`);
      if (!el) return;
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      el.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" });
    });
  }, [meeting?.segments]);

  // Poll until the meeting reaches a terminal state.
  useEffect(() => {
    if (!meeting) return;
    if (TERMINAL_STATUSES.has(meeting.status)) return;
    const poll = setInterval(fetchMeeting, 5000);
    return () => clearInterval(poll);
  }, [meeting, fetchMeeting]);

  // NUM-1332 (S9): tick a 1s clock only while processing so the banner can show
  // elapsed time since upload. Stops the moment we reach a terminal state.
  const [nowTs, setNowTs] = useState<number>(() => Date.now());
  useEffect(() => {
    if (!meeting || TERMINAL_STATUSES.has(meeting.status)) return;
    setNowTs(Date.now());
    const tick = setInterval(() => setNowTs(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [meeting]);

  if (loading) {
    return <div className="max-w-3xl mx-auto px-6 py-8 text-sm text-gray-400">{tv("loading")}</div>;
  }
  if (!meeting) {
    // NUM-1332 (S2): a real 404 is terminal ("not found"); anything else is an
    // honest, retryable "could not load" with a Retry button.
    const notFound = loadError === "notfound";
    return (
      <div className="max-w-3xl mx-auto px-6 py-8">
        <BackLink />
        <div className="mt-6 flex items-start gap-3 rounded-lg border border-gray-200/70 bg-paper px-4 py-3">
          <WarningTriangle
            width={16}
            height={16}
            className={`mt-0.5 shrink-0 ${notFound ? "text-gray-400" : "text-amber-600"}`}
          />
          <div className="text-sm text-gray-900">
            <p className="font-medium">
              {notFound ? tv("detail.notFoundTitle") : tv("detail.loadErrorTitle")}
            </p>
            <p className="mt-0.5 text-xs text-gray-500">
              {notFound ? tv("detail.notFoundBody") : tv("detail.loadErrorBody")}
            </p>
            {!notFound && (
              <button
                type="button"
                onClick={retryLoad}
                className="mt-3 inline-flex items-center gap-1.5 rounded-lg border border-gray-200/70 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:border-bronze-deep/40 hover:text-bronze-deep"
              >
                <Refresh width={13} height={13} />
                {tv("detail.retry")}
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  const processing = !TERMINAL_STATUSES.has(meeting.status);

  return (
    <div className="max-w-3xl mx-auto px-6 py-8">
      <BackLink />

      <div className="mt-4 mb-6">
        <h1 className="flex items-center gap-2 text-xl font-semibold text-gray-900">
          <span>{meeting.title || tv("untitled")}</span>
          {meeting.is_sample && (
            <span className="rounded-full border border-bronze/40 bg-surface px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-bronze-deep">
              {t("sample.badge")}
            </span>
          )}
          {/* NUM-1363: current access, stated next to the title. A non-owner's
              badge is derivable immediately; an owner's "private vs shared"
              needs the share count, so it waits for the panel's read (above). */}
          {(!meeting.is_owner ||
            meeting.visibility === "workspace" ||
            shareCount !== null) && (
            <VisibilityBadge
              visibility={meeting.visibility ?? "private"}
              isOwner={!!meeting.is_owner}
              sharedGroupCount={shareCount ?? 0}
            />
          )}
        </h1>
        <p className="mt-1 text-xs text-gray-400">
          {meeting.language ? meeting.language.toUpperCase() : "—"}
          {meeting.uploaded_by ? ` · ${meeting.uploaded_by}` : ""}
          {meeting.created_at ? ` · ${new Date(meeting.created_at).toLocaleString()}` : ""}
        </p>
      </div>

      {meeting.is_sample && (
        <div className="mb-6 flex items-start gap-3 rounded-lg border border-bronze/30 bg-surface px-4 py-3">
          <Sparks width={16} height={16} className="mt-0.5 shrink-0 text-bronze-deep" />
          <p className="text-sm text-gray-700">{t("sample.banner")}</p>
        </div>
      )}

      {/* NUM-1159: low-confidence language surfacing. Detection is constrained
          to en/de/nl so the pick is never wildly wrong, but a low confidence
          means the model was unsure (true language may be outside the set, or a
          near coin-flip between two). Say so and point at the one-click re-run
          rather than silently trusting it. */}
      {meeting.status === "done" &&
        meeting.language_confidence != null &&
        meeting.language_confidence < LANG_LOW_CONFIDENCE_THRESHOLD && (
          <div className="mb-6 flex items-start gap-3 rounded-lg border border-amber-300/60 bg-amber-50 px-4 py-3">
            <p className="text-sm text-amber-900">
              {tv.rich("detail.lowConfidence", {
                language: meeting.language
                  ? LOCALISED_LANGS.has(meeting.language)
                    ? tv(`langNames.${meeting.language}`)
                    : meeting.language.toUpperCase()
                  : tv("detail.unknownLanguage"),
                b: (chunks) => <strong>{chunks}</strong>,
                a: (chunks) => (
                  <a href="#reanalyze" className="font-medium underline">
                    {chunks}
                  </a>
                ),
              })}
            </p>
          </div>
        )}

      {meeting.summary && (
        <div className="mb-6 flex flex-wrap gap-2">
          <ExportButton
            label={tv("detail.copySummary")}
            copiedLabel={tv("copied")}
            done={copiedKey === "summary"}
            icon={<Copy width={14} height={14} />}
            onClick={() => copy(summaryToText(meeting), "summary")}
          />
          <ExportButton
            label={tv("detail.copyActions")}
            copiedLabel={tv("copied")}
            done={copiedKey === "actions"}
            disabled={!meeting.summary.action_items || meeting.summary.action_items.length === 0}
            icon={<Copy width={14} height={14} />}
            onClick={() => copy(actionItemsToText(meeting), "actions")}
          />
          <ExportButton
            label={tv("detail.download")}
            copiedLabel={tv("copied")}
            icon={<Download width={14} height={14} />}
            onClick={() =>
              downloadFile(
                `${(meeting.title || "meeting").replace(/[^\w.-]+/g, "-").slice(0, 60)}.md`,
                meetingToMarkdown(meeting),
              )
            }
          />
        </div>
      )}

      {processing && (
        <div className="mb-6 flex items-center gap-3 rounded-lg border border-blue-200 bg-blue-50 px-4 py-3">
          <span className="w-4 h-4 border-2 border-blue-500 border-t-transparent rounded-full animate-spin" />
          <span className="text-sm text-gray-900">
            {meeting.status === "summarizing"
              ? tv("detail.processing.summarizing")
              : tv("detail.processing.transcribing")}{" "}
            {tv("detail.processing.note")}
            {/* NUM-1332 (S9): elapsed clock so a long upload reads as progress. */}
            {meeting.created_at &&
              Number.isFinite(Date.parse(meeting.created_at)) && (
                <span className="ml-1 tabular-nums text-gray-500">
                  {" · "}
                  {tv("detail.processing.elapsed", {
                    time: formatElapsed((nowTs - Date.parse(meeting.created_at)) / 1000),
                  })}
                </span>
              )}
          </span>
        </div>
      )}

      {meeting.status === "error" && (
        <div className="mb-6 flex items-start gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3">
          <WarningTriangle width={16} height={16} className="mt-0.5 shrink-0 text-red-600" />
          <div className="text-sm text-gray-900">
            <p className="font-medium">{tv("detail.errorTitle")}</p>
            {meeting.error_reason && (
              <p className="mt-0.5 text-xs text-red-700">{meeting.error_reason}</p>
            )}
          </div>
        </div>
      )}

      {/* NUM-1157: honest "no speech detected" state. Not a failure (amber, not
          red) — the capture ran, but the audio was silent so there is nothing to
          summarise. We never fabricate a summary from a silence hallucination. */}
      {meeting.status === "no_speech" && (
        <div className="mb-6 flex items-start gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3">
          <WarningTriangle width={16} height={16} className="mt-0.5 shrink-0 text-amber-600" />
          <div className="text-sm text-gray-900">
            <p className="font-medium">{tv("detail.noSpeechTitle")}</p>
            <p className="mt-0.5 text-xs text-amber-800">
              {meeting.error_reason || tv("detail.noSpeechBody")}
            </p>
          </div>
        </div>
      )}

      {meeting.summary && (
        <section className="mb-8 space-y-6">
          <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
            <h2 className="mb-2 text-sm font-semibold text-gray-900">{tv("detail.summary")}</h2>
            <p className="whitespace-pre-wrap text-sm leading-relaxed text-gray-700">
              {meeting.summary.summary
                ? applyNamesToText(meeting.summary.summary, meeting.speaker_names)
                : "—"}
            </p>
            {meeting.summary.key_topics && meeting.summary.key_topics.length > 0 && (
              <div className="mt-4 flex flex-wrap gap-1.5">
                {meeting.summary.key_topics.map((topic, i) => (
                  <span
                    key={i}
                    className="rounded-full bg-surface px-2.5 py-0.5 text-xs text-bronze-deep border border-gray-200/70"
                  >
                    {applyNamesToText(topic, meeting.speaker_names)}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
              <h2 className="mb-3 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
                <Check width={15} height={15} className="text-bronze-deep" />
                {tv("detail.actionItems")}
              </h2>
              {/* NUM-1443: prefer the first-class Doer objects (owner + due-date
                  + open/done status) when present; fall back to the summary-blob
                  items when the flag is off and no objects were materialised. */}
              {meeting.action_items && meeting.action_items.length > 0 ? (
                <ul className="space-y-2.5">
                  {meeting.action_items.map((a) => (
                    <li key={a.id} className="flex items-start gap-2 text-sm text-gray-700">
                      <button
                        type="button"
                        onClick={() => toggleActionItem(a)}
                        disabled={togglingItemId === a.id}
                        aria-pressed={a.status === "done"}
                        aria-label={a.title}
                        className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                          a.status === "done"
                            ? "border-bronze-deep bg-bronze-deep text-white"
                            : "border-gray-300 bg-paper hover:border-bronze-deep"
                        }`}
                      >
                        {a.status === "done" && <Check width={11} height={11} />}
                      </button>
                      <span className="min-w-0">
                        <span className={a.status === "done" ? "line-through text-gray-400" : ""}>
                          {a.title}
                        </span>
                        {a.owner && (
                          <span className="ml-1.5 rounded bg-surface px-1.5 py-0.5 text-[11px] text-gray-500">
                            {a.owner}
                          </span>
                        )}
                        {a.due_date && (
                          <span className="ml-1.5 rounded bg-surface px-1.5 py-0.5 text-[11px] text-bronze-deep">
                            {a.due_date}
                          </span>
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              ) : meeting.summary.action_items && meeting.summary.action_items.length > 0 ? (
                <ul className="space-y-2.5">
                  {meeting.summary.action_items.map((a, i) => (
                    <li key={i} className="text-sm text-gray-700">
                      <span>{a.text}</span>
                      {a.owner_speaker && a.owner_speaker !== "unassigned" && (
                        <span className="ml-1.5 rounded bg-surface px-1.5 py-0.5 text-[11px] text-gray-500">
                          {displaySpeaker(a.owner_speaker, meeting.speaker_names)}
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-gray-400">{tv("detail.noneIdentified")}</p>
              )}
            </div>

            <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
              <h2 className="mb-3 text-sm font-semibold text-gray-900">{tv("detail.decisions")}</h2>
              {meeting.decisions && meeting.decisions.length > 0 ? (
                <ul className="space-y-2.5">
                  {meeting.decisions.map((d) => (
                    <li key={d.id} className="text-sm text-gray-700">
                      {d.title}
                    </li>
                  ))}
                </ul>
              ) : meeting.summary.decisions && meeting.summary.decisions.length > 0 ? (
                <ul className="space-y-2.5">
                  {meeting.summary.decisions.map((d, i) => (
                    <li key={i} className="text-sm text-gray-700">
                      {d.text}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-gray-400">{tv("detail.noneRecorded")}</p>
              )}
            </div>
          </div>
        </section>
      )}

      {/* NUM-1363 (NUM-1290 C5): the owner's sharing control. Mounted strictly
          on the server's `is_owner` verdict — the share/unshare/visibility
          routes are owner-gated and 403 for anyone else, so showing this to a
          non-owner would only offer buttons that cannot work. Available while
          the meeting is still processing (an owner may decide who sees it
          before the transcript lands); excluded for the per-user sample
          fixture, which has no one to share with. */}
      {meeting.is_owner && !meeting.is_sample && (
        <SharePanel
          token={token}
          meetingId={meeting.meeting_id}
          visibility={meeting.visibility ?? "private"}
          onVisibilityChange={(v: MeetingVisibility) =>
            setMeeting((m) => (m ? { ...m, visibility: v } : m))
          }
          onSharesChange={setShareCount}
        />
      )}

      {/* NUM-1160: re-analyze (force language) + hard-delete + retention. Shown
          for real meetings in a terminal state — the sample fixture has no
          stored recording to re-run and is auto-reprovisioned, so it is
          excluded. Re-run is the manual escape hatch for a mis-detected
          language (pairs with NUM-1159's up-front constrained detection). */}
      {!meeting.is_sample && TERMINAL_STATUSES.has(meeting.status) && (
        <section id="reanalyze" className="mb-8 rounded-xl border border-gray-200/70 bg-paper p-5">
          <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
            <Refresh width={15} height={15} className="text-bronze-deep" />
            {tv("detail.reanalyze.title")}
          </h2>
          <p className="mb-3 text-xs text-gray-500">{tv("detail.reanalyze.desc")}</p>
          {/* NUM-1551: a capacity timeout is deterministic — re-running the same
              recording hits the same wall. Hide the re-run control and say why,
              rather than offering a button that will re-kill the meeting. */}
          {meeting.error_kind === "transcription_capacity" ? (
            <p className="text-xs text-red-700">{tv("detail.reanalyze.capacityNote")}</p>
          ) : (
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5 rounded-lg border border-gray-200/70 bg-white px-2.5 py-1.5 text-xs text-gray-700">
              <span className="sr-only">{tv("detail.reanalyze.forceLang")}</span>
              <select
                value={rerunLang}
                onChange={(e) => setRerunLang(e.target.value)}
                className="bg-transparent text-xs text-gray-700 focus:outline-none"
              >
                <option value="">{tv("detail.reanalyze.auto")}</option>
                <option value="en">{tv("langNames.en")}</option>
                <option value="de">{tv("langNames.de")}</option>
                <option value="nl">{tv("langNames.nl")}</option>
              </select>
            </label>
            <button
              type="button"
              onClick={rerun}
              disabled={rerunning}
              className="inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-bronze-deep/90 disabled:opacity-50"
            >
              {rerunning ? (
                <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent" />
              ) : (
                <Refresh width={14} height={14} />
              )}
              {rerunning ? tv("detail.reanalyze.starting") : tv("detail.reanalyze.run")}
            </button>
          </div>
          )}

          {/* Data control: hard delete + stated retention (governance guardrail). */}
          <div className="mt-4 border-t border-gray-200/70 pt-3">
            {retentionPolicy && (
              <p className="mb-2 text-[11px] text-gray-400">{retentionPolicy}</p>
            )}
            {confirmDelete ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-gray-700">{tv("detail.delete.confirm")}</span>
                <button
                  type="button"
                  onClick={doDelete}
                  disabled={deleting}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-red-700 disabled:opacity-50"
                >
                  {deleting ? (
                    <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent" />
                  ) : (
                    <Trash width={13} height={13} />
                  )}
                  {deleting ? tv("detail.delete.deleting") : tv("detail.delete.confirmBtn")}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(false)}
                  disabled={deleting}
                  className="rounded-lg px-2.5 py-1.5 text-xs font-medium text-gray-500 hover:text-gray-900 disabled:opacity-50"
                >
                  {tv("cancel")}
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => setConfirmDelete(true)}
                className="inline-flex items-center gap-1.5 text-xs font-medium text-gray-500 hover:text-red-600"
              >
                <Trash width={13} height={13} />
                {tv("detail.delete.trigger")}
              </button>
            )}
          </div>

          {actionError && (
            <p className="mt-3 text-xs text-red-600">{actionError}</p>
          )}
        </section>
      )}

      {meeting.status === "done" && (
        <>
          <WhatsPossible />
          <IntegrationsPanel
            token={token}
            meetingId={meeting.meeting_id}
            copiedKey={copiedKey}
            copy={copy}
          />
        </>
      )}

      {/* NUM-1275: manual speaker naming. The upload / tab-recorder capture
          path carries no roster signal (NUM-1272 spike), so the acoustic
          "Speaker N" labels can only get real names if the user types them.
          Names persist and re-render the transcript, summary and exports. */}
      {meeting.speakers && meeting.speakers.length > 0 && (
        <section className="mb-8">
          <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
            <Message width={15} height={15} className="text-bronze-deep" />
            {tv("detail.speakers.title")}
          </h2>
          <p className="mb-3 text-xs text-gray-500">{tv("detail.speakers.desc")}</p>
          <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
            <div className="space-y-2.5">
              {meeting.speakers.map((row) => (
                <div key={row.label} className="flex items-center gap-3">
                  <span
                    className={`inline-flex h-6 shrink-0 items-center rounded-full px-2 text-[11px] font-medium text-white ${speakerColor(row.label)}`}
                  >
                    {row.label}
                  </span>
                  <input
                    type="text"
                    value={nameDraft[row.label] ?? ""}
                    onChange={(e) =>
                      setNameDraft((d) => ({ ...d, [row.label]: e.target.value }))
                    }
                    maxLength={80}
                    placeholder={tv("detail.speakers.placeholder")}
                    aria-label={tv("detail.speakers.nameFor", { label: row.label })}
                    className="min-w-0 flex-1 rounded-lg border border-gray-200/70 bg-surface px-3 py-1.5 text-sm text-gray-900 placeholder:text-gray-400 focus:border-bronze-deep focus:outline-none"
                  />
                  <span className="hidden w-16 shrink-0 text-right text-[11px] text-gray-400 sm:inline">
                    {tv("detail.speakers.turns", { count: row.turns })}
                  </span>
                </div>
              ))}
            </div>
            <div className="mt-4 flex items-center gap-3">
              <button
                type="button"
                onClick={saveNames}
                disabled={
                  savingNames ||
                  !meeting.speakers.some(
                    (r) => (nameDraft[r.label] ?? "").trim() !== (r.name || "").trim(),
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3 py-1.5 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-40"
              >
                {savingNames ? tv("detail.speakers.saving") : tv("detail.speakers.save")}
              </button>
              {namesSaved && (
                <span className="inline-flex items-center gap-1 text-xs text-emerald-600">
                  <Check width={13} height={13} />
                  {tv("detail.speakers.saved")}
                </span>
              )}
            </div>
          </div>
        </section>
      )}

      {meeting.segments && meeting.segments.length > 0 && (
        <section>
          <h2 className="mb-3 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
            <Message width={15} height={15} className="text-bronze-deep" />
            {tv("detail.transcript.title")}
          </h2>
          {/* NUM-1193: diarization fell open on this run — the "Speaker 1"
              labels below are a fallback, not a claim that one person spoke.
              Say so instead of presenting a 5-person meeting as a monologue. */}
          {meeting.diarization_degraded && (
            <div className="mb-3 flex items-start gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3">
              <WarningTriangle width={16} height={16} className="mt-0.5 shrink-0 text-amber-600" />
              <div className="text-sm text-gray-900">
                <p className="font-medium">{tv("detail.transcript.degradedTitle")}</p>
                <p className="mt-0.5 text-xs text-amber-800">
                  {tv("detail.transcript.degradedBody")}
                </p>
              </div>
            </div>
          )}
          <div className="space-y-3">
            {meeting.segments.map((seg, i) => {
              // Colour stays keyed on the stable acoustic label; the pill shows
              // the assigned name once the user renames it (NUM-1275).
              const label = seg.speaker || "Speaker";
              return (
                <div
                  key={i}
                  id={`transcript-segment-${i}`}
                  data-testid="transcript-segment"
                  className={`flex gap-3 rounded-lg ${
                    highlightIdx === i ? "animate-pulse-wash" : ""
                  }`}
                >
                  <div className="flex shrink-0 flex-col items-center">
                    <span
                      className={`inline-flex h-6 items-center rounded-full px-2 text-[11px] font-medium text-white ${speakerColor(label)}`}
                    >
                      {displaySpeaker(seg.speaker, meeting.speaker_names)}
                    </span>
                  </div>
                  <p className="pt-0.5 text-sm leading-relaxed text-gray-700">{seg.text}</p>
                </div>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}

function BackLink() {
  const tv = useTranslations("meetView");
  return (
    <Link
      href="/meetings"
      className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-900"
    >
      <NavArrowLeft width={16} height={16} />
      {tv("detail.back")}
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Export toolbar button — copy/download affordance with a transient "Copied".
// ---------------------------------------------------------------------------
function ExportButton({
  label,
  copiedLabel,
  icon,
  onClick,
  done,
  disabled,
}: {
  label: string;
  copiedLabel: string;
  icon: React.ReactNode;
  onClick: () => void;
  done?: boolean;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="inline-flex items-center gap-1.5 rounded-lg border border-gray-200/70 bg-paper px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:border-bronze-deep/40 hover:text-bronze-deep disabled:cursor-not-allowed disabled:opacity-40"
    >
      {done ? <ClipboardCheck width={14} height={14} className="text-bronze-deep" /> : icon}
      {done ? copiedLabel : label}
    </button>
  );
}

// ---------------------------------------------------------------------------
// "What's possible" — a card row surfacing REAL capabilities on the meeting
// data (no unbuilt features). Every card maps to something shipped:
// MCP (NUM-1066 mcp_server), REST (/mcp/v1), export (this PR), sovereignty.
// ---------------------------------------------------------------------------
// Icon + i18n key pair per capability card. Copy lives in meetView.detail
// .whatsPossible.* so it localises with the rest of the view (NUM-1332).
const CAPABILITIES: { icon: React.ReactNode; titleKey: string; bodyKey: string }[] = [
  { icon: <Sparks width={16} height={16} />, titleKey: "analyzeTitle", bodyKey: "analyzeBody" },
  { icon: <Code width={16} height={16} />, titleKey: "restTitle", bodyKey: "restBody" },
  { icon: <Download width={16} height={16} />, titleKey: "exportTitle", bodyKey: "exportBody" },
  { icon: <Key width={16} height={16} />, titleKey: "sovereignTitle", bodyKey: "sovereignBody" },
];

function WhatsPossible() {
  const tv = useTranslations("meetView");
  return (
    <section className="mb-8">
      <h2 className="mb-3 text-sm font-semibold text-gray-900">
        {tv("detail.whatsPossible.title")}
      </h2>
      <div className="grid gap-3 sm:grid-cols-2">
        {CAPABILITIES.map((c) => (
          <div
            key={c.titleKey}
            className="rounded-xl border border-gray-200/70 bg-paper p-4"
          >
            <div className="mb-1.5 flex items-center gap-2 text-bronze-deep">
              {c.icon}
              <span className="text-sm font-semibold text-gray-900">
                {tv(`detail.whatsPossible.${c.titleKey}`)}
              </span>
            </div>
            <p className="text-xs leading-relaxed text-gray-600">
              {tv(`detail.whatsPossible.${c.bodyKey}`)}
            </p>
          </div>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Integrations panel — one-click mint of a read-only MCP/API token (NUM-1066
// surface) plus a copy-paste example that actually returns THIS meeting's data.
// Lists existing tokens (prefix only) and lets a user revoke them.
// ---------------------------------------------------------------------------
function IntegrationsPanel({
  token,
  meetingId,
  copiedKey,
  copy,
}: {
  token: string | null | undefined;
  meetingId: string;
  copiedKey: string | null;
  copy: (text: string, key: string) => void;
}) {
  // NUM-1156: shared token logic — same workspace-scoped tokens the new
  // /meet/integrations tab mints/lists/revokes (one source of token truth).
  const { tokens, mcpBaseUrl, minted, minting, error, mint, revoke } =
    useApiTokens(token);
  const tv = useTranslations("meetView");

  // The runnable example. Uses the freshly-minted plaintext token when we have
  // it (shown once), otherwise a clearly-labeled placeholder.
  const base = mcpBaseUrl;
  const bearer = minted ? minted.token : "$NUMI_TOKEN";
  const example =
    `# Read-only. Workspace-scoped. Revoke anytime.\n` +
    `curl -H "Authorization: Bearer ${bearer}" \\\n` +
    `  ${base}/mcp/v1/meetings/${meetingId}/summary\n` +
    `\n# List every meeting in this workspace:\n` +
    `curl -H "Authorization: Bearer ${bearer}" \\\n` +
    `  ${base}/mcp/v1/meetings`;

  return (
    <section className="mb-8">
      <h2 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-gray-900">
        <Terminal width={15} height={15} className="text-bronze-deep" />
        {tv("detail.integrations.title")}
      </h2>
      <p className="mb-3 text-xs text-gray-500">
        {tv.rich("detail.integrations.desc", {
          link: (chunks) => (
            <Link
              href="/meet/integrations"
              className="font-medium text-bronze-deep underline decoration-bronze-deep/30 underline-offset-2 hover:decoration-bronze-deep"
            >
              {chunks}
            </Link>
          ),
        })}
      </p>

      <div className="rounded-xl border border-gray-200/70 bg-paper p-5">
        {/* Mint / minted-token row */}
        {minted ? (
          <div className="mb-4 rounded-lg border border-bronze-deep/30 bg-surface p-3">
            <p className="mb-1.5 text-xs font-medium text-gray-900">
              {tv("detail.integrations.newToken")}
            </p>
            <div className="flex items-center gap-2">
              <code className="flex-1 truncate rounded bg-paper px-2 py-1.5 font-mono text-xs text-bronze-deep">
                {minted.token}
              </code>
              <button
                type="button"
                onClick={() => copy(minted.token, "token")}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-gray-200/70 bg-paper px-2.5 py-1.5 text-xs font-medium text-gray-700 hover:border-bronze-deep/40 hover:text-bronze-deep"
              >
                {copiedKey === "token" ? (
                  <ClipboardCheck width={13} height={13} className="text-bronze-deep" />
                ) : (
                  <Copy width={13} height={13} />
                )}
                {copiedKey === "token" ? tv("copied") : tv("copy")}
              </button>
            </div>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => mint("Integrations panel")}
            disabled={minting}
            className="mb-4 inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-bronze-deep/90 disabled:opacity-50"
          >
            <Plus width={14} height={14} />
            {minting ? tv("detail.integrations.minting") : tv("detail.integrations.generate")}
          </button>
        )}
        {error && <p className="mb-3 text-xs text-red-600">{error}</p>}

        {/* Copy-paste example — collapsed by default (S7) so a non-technical
            pilot isn't handed raw curl. Developers expand it here, or use the
            full walkthrough on /meet/integrations. Copy is i18n'd (NUM-1332). */}
        <details className="group [&_summary::-webkit-details-marker]:hidden">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 text-xs font-medium text-gray-600 hover:text-bronze-deep">
            <Terminal width={13} height={13} className="text-gray-400" />
            {tv("detail.integrations.exampleToggle")}
            <NavArrowDown
              width={13}
              height={13}
              className="text-gray-400 transition-transform group-open:rotate-180"
            />
          </summary>
          <div className="mt-2.5">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-xs font-medium text-gray-700">
                {tv("detail.integrations.exampleLabel")}
              </span>
              <button
                type="button"
                onClick={() => copy(example, "example")}
                className="inline-flex items-center gap-1 text-xs text-gray-500 hover:text-bronze-deep"
              >
                {copiedKey === "example" ? (
                  <ClipboardCheck width={13} height={13} className="text-bronze-deep" />
                ) : (
                  <Copy width={13} height={13} />
                )}
                {copiedKey === "example" ? tv("copied") : tv("copy")}
              </button>
            </div>
            <pre className="overflow-x-auto rounded-lg bg-ink/95 p-3 font-mono text-[11px] leading-relaxed text-gray-100">
              {example}
            </pre>
            {!minted && (
              <p className="mt-1.5 text-[11px] text-gray-400">
                {tv.rich("detail.integrations.help", {
                  code: (chunks) => <code className="font-mono">{chunks}</code>,
                })}
              </p>
            )}
          </div>
        </details>

        {/* Existing tokens */}
        {tokens.length > 0 && (
          <div className="mt-4 border-t border-gray-200/70 pt-3">
            <p className="mb-2 text-[11px] font-medium uppercase tracking-wide text-gray-400">
              {tv("detail.integrations.activeTokens")}
            </p>
            <ul className="space-y-1.5">
              {tokens.map((t) => (
                <li key={t.id} className="flex items-center justify-between gap-2 text-xs">
                  <span className="flex items-center gap-1.5 text-gray-600">
                    <Key width={12} height={12} className="text-gray-400" />
                    <code className="font-mono">{t.token_prefix}…</code>
                    {t.name && <span className="text-gray-400">· {t.name}</span>}
                  </span>
                  <button
                    type="button"
                    onClick={() => revoke(t.id)}
                    className="inline-flex items-center gap-1 text-gray-400 hover:text-red-600"
                  >
                    <Trash width={12} height={12} />
                    {tv("detail.integrations.revoke")}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}
