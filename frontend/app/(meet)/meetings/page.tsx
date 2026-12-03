"use client";

// NUM-1079 (child of NUM-1064): sovereign meeting-assistant list + upload.
// Consumes the meeting backend spine (NUM-1064): POST /meetings/upload,
// GET /meetings, GET /meetings/{id}. Deliberately minimal — the MVP view for
// the Zaandata QA bundle: upload an audio file, watch it process, open the
// transcript + grounded summary. Neutral speakers only (Speaker 1..N).

import { useState, useEffect, useRef, useCallback, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useAuth } from "@/app/context/AuthContext";
import { apiFetch } from "@/app/lib/api";
import { useTabRecorder } from "@/app/hooks/useTabRecorder";
import {
  listUnfinished,
  deleteRecording,
  patchRecording,
  type RecordingMeta,
} from "@/app/lib/recordingStore";
import {
  uploadRecordingWithRetry,
  downloadRecording,
  type RetryProgress,
} from "@/app/lib/recordingUpload";
import { useMeetOnboarding } from "@/app/hooks/useMeetOnboarding";
import { RecordingIndicator } from "@/components/consent/RecordingIndicator";
import { DisclosureHelper } from "@/components/consent/DisclosureHelper";
import { WelcomeModal } from "@/components/meet/onboarding/WelcomeModal";
import { OnboardingChecklist } from "@/components/meet/onboarding/OnboardingChecklist";
import {
  InviteModal,
  InviteStatusCard,
  useBotInvites,
} from "@/components/meet/InviteNumi";
import { VisibilityBadge } from "@/components/meet/MeetingSharing";
import { Microphone, Upload, Xmark, MediaVideo, WarningTriangle } from "iconoir-react";

// NUM-1332: rich-text chunk renderer for i18n strings that emphasise a word or
// phrase (e.g. the "Share tab audio" checkbox label) via a <b> tag.
const bold = (chunks: ReactNode) => <span className="font-medium">{chunks}</span>;

function formatElapsed(seconds: number): string {
  const m = Math.floor(seconds / 60)
    .toString()
    .padStart(2, "0");
  const s = (seconds % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

interface MeetingListItem {
  meeting_id: string;
  title: string | null;
  status: string;
  language: string | null;
  created_at: string | null;
  has_summary: boolean;
  is_sample: boolean;
  // NUM-1363 (NUM-1290 C5): per-recording access state for the row badge.
  // C2 already filtered the list to what this user may read; these say why a
  // row is visible. `shared_group_count` is owner-only (0 for a non-owner).
  visibility: string;
  is_owner: boolean;
  shared_group_count: number;
}

// Terminal statuses stop the spinner + poll. `no_speech` is terminal but not a
// failure, so it gets its own amber pill (NUM-1157).
const TERMINAL_STATUSES = new Set(["done", "error", "no_speech"]);

// NUM-1332: pill labels now come from i18n (meetView.status.*). Keep this set in
// lockstep with those keys; an unknown status falls back to the raw code.
const KNOWN_STATUSES = new Set([
  "transcribing",
  "summarizing",
  "done",
  "error",
  "no_speech",
  "pending",
]);

function StatusPill({ status }: { status: string }) {
  const tv = useTranslations("meetView");
  const done = status === "done";
  const error = status === "error";
  const noSpeech = status === "no_speech";
  const cls = done
    ? "bg-green-50 text-green-700 border-green-200"
    : error
      ? "bg-red-50 text-red-700 border-red-200"
      : noSpeech
        ? "bg-amber-50 text-amber-700 border-amber-200"
        : "bg-blue-50 text-blue-700 border-blue-200";
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${cls}`}>
      {!done && !error && !noSpeech && (
        <span className="w-2.5 h-2.5 border-2 border-blue-500 border-t-transparent rounded-full animate-spin" />
      )}
      {KNOWN_STATUSES.has(status) ? tv(`status.${status}`) : status}
    </span>
  );
}

export default function MeetingsPage() {
  const { token, currentUser } = useAuth();
  const t = useTranslations("meetOnboarding");
  const tv = useTranslations("meetView");
  const onboarding = useMeetOnboarding(currentUser?.user_id);
  const [meetings, setMeetings] = useState<MeetingListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [showUpload, setShowUpload] = useState(false);
  const [showRecord, setShowRecord] = useState(false);
  const [showInvite, setShowInvite] = useState(false);
  // NUM-1591: bump to re-scan IndexedDB for unsent recordings (after the record
  // modal closes or an upload confirms).
  const [recoveryTick, setRecoveryTick] = useState(0);
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const provisionedRef = useRef(false);

  const fetchMeetings = useCallback(async () => {
    if (!token) return;
    try {
      const res = await apiFetch("/meetings", { token });
      if (!res.ok) return;
      setMeetings(await res.json());
    } catch {
      // ignore transient network errors
    } finally {
      setLoading(false);
    }
  }, [token]);

  // NUM-1121: live "invite Numi" join-status. When a bot capture reaches `done`
  // the meeting lands in /meetings via the same pipeline as an upload, so we
  // just refetch the list to reveal the processed row.
  // NUM-1607: the workspace id namespaces the persisted dismiss list, so two
  // accounts on one browser never hide each other's invite cards.
  const { invites, addInvite, stopInvite, dismissInvite } = useBotInvites(
    token,
    fetchMeetings,
    currentUser?.workspace_id,
  );

  // NUM-1101: ensure the one pre-seeded "Sample meeting" exists (idempotent on
  // the backend), then load the list so a first-timer sees a real summary
  // before uploading anything. Fetch runs even if provisioning fails.
  useEffect(() => {
    if (!token || provisionedRef.current) return;
    provisionedRef.current = true;
    (async () => {
      try {
        await apiFetch("/meetings/sample", { method: "POST", token });
      } catch {
        // the list still renders; the sample is a nice-to-have, not a gate.
      }
      fetchMeetings();
    })();
  }, [token, fetchMeetings]);

  // Derived, never stored: has the user brought in a real (non-sample) meeting?
  const uploadedFirst = meetings.some((m) => !m.is_sample);
  const showWelcome = onboarding.ready && !onboarding.state.welcomeSeen;
  const showChecklist = onboarding.ready && !onboarding.state.checklistDismissed;

  // Poll while any meeting is still processing so the row flips to Ready on its own.
  useEffect(() => {
    const anyProcessing = meetings.some(
      (m) => !TERMINAL_STATUSES.has(m.status),
    );
    if (anyProcessing && !pollingRef.current) {
      pollingRef.current = setInterval(fetchMeetings, 5000);
    } else if (!anyProcessing && pollingRef.current) {
      clearInterval(pollingRef.current);
      pollingRef.current = null;
    }
    return () => {
      if (pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;
      }
    };
  }, [meetings, fetchMeetings]);

  return (
    <div className="max-w-4xl mx-auto px-6 py-8">
      <div className="flex items-center justify-between mb-6">
        <div className="flex items-center gap-2.5">
          <Microphone width={20} height={20} className="text-bronze-deep" />
          <h1 className="text-xl font-semibold text-gray-900">{tv("title")}</h1>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setShowInvite(true)}
            className="inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90 transition-opacity"
          >
            <MediaVideo width={16} height={16} />
            {tv("invite")}
          </button>
          <button
            onClick={() => setShowRecord(true)}
            className="inline-flex items-center gap-2 rounded-lg border border-gray-300 bg-white px-3.5 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 transition-colors"
          >
            <MediaVideo width={16} height={16} />
            {tv("record")}
          </button>
          <button
            onClick={() => setShowUpload(true)}
            className="inline-flex items-center gap-2 rounded-lg border border-gray-300 bg-white px-3.5 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 transition-colors"
          >
            <Upload width={16} height={16} />
            {tv("upload")}
          </button>
        </div>
      </div>

      <p className="text-sm text-gray-500 mb-6">{tv("intro")}</p>

      {/* NUM-1591: crash-safe recovery. Any recording that never confirmed an
          upload (interrupted, failed, or parked) is surfaced here on mount and
          is not auto-discarded. Hidden while the record modal owns the active
          take, so an in-progress recording never shows as "unsent". */}
      {!showRecord && (
        <UnsentRecordingsPrompt
          token={token}
          refreshKey={recoveryTick}
          onResolved={fetchMeetings}
        />
      )}

      {showChecklist && (
        <OnboardingChecklist
          uploaded={uploadedFirst}
          viewed={onboarding.state.viewedSummary}
          action={onboarding.state.triedAction}
          onDismiss={onboarding.dismissChecklist}
        />
      )}

      {invites.length > 0 && (
        <div className="mb-6 space-y-2.5">
          {invites.map((inv) => (
            <InviteStatusCard
              key={inv.invite_id}
              invite={inv}
              onStop={stopInvite}
              onDismiss={dismissInvite}
              onUseTabRecorder={() => setShowRecord(true)}
            />
          ))}
        </div>
      )}

      {loading ? (
        <div className="text-sm text-gray-400">{tv("loading")}</div>
      ) : meetings.length === 0 ? (
        <div className="rounded-xl border border-dashed border-gray-300 py-16 text-center">
          <Microphone width={28} height={28} className="mx-auto text-gray-300" />
          <p className="mt-3 text-sm font-medium text-gray-700">
            {t("emptyState.title")}
          </p>
          <p className="mx-auto mt-1.5 max-w-sm text-sm text-gray-500">
            {t("emptyState.body")}
          </p>
          <button
            onClick={() => setShowRecord(true)}
            className="mt-4 inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
          >
            <MediaVideo width={16} height={16} />
            {t("emptyState.recordCta")}
          </button>
        </div>
      ) : (
        <div className="divide-y divide-gray-200/70 rounded-xl border border-gray-200/70 bg-paper">
          {/* NUM-1332 (S3): every row is navigable, including still-processing
              ones. The detail view carries the processing banner + elapsed
              time, so opening a processing meeting is useful, not a dead end.
              A tooltip on non-terminal rows says the meeting is still working. */}
          {meetings.map((m) => {
            const processing = !TERMINAL_STATUSES.has(m.status);
            return (
              <Link
                key={m.meeting_id}
                href={`/meetings/${m.meeting_id}`}
                title={processing ? tv("row.processingHint") : undefined}
                className="block hover:bg-surface/60 transition-colors"
              >
                <div className="flex items-center gap-4 px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <p className="flex items-center gap-2 truncate text-sm font-medium text-gray-900">
                      <span className="truncate">{m.title || tv("untitled")}</span>
                      {m.is_sample && (
                        <span className="shrink-0 rounded-full border border-bronze/40 bg-surface px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-bronze-deep">
                          {t("sample.badge")}
                        </span>
                      )}
                    </p>
                    <p className="mt-0.5 flex items-center gap-2 text-xs text-gray-400">
                      <span>
                        {m.language ? m.language.toUpperCase() : "—"}
                        {m.created_at
                          ? ` · ${new Date(m.created_at).toLocaleString()}`
                          : ""}
                      </span>
                      {/* NUM-1363: private / shared / workspace. The row is
                          only listed if C2 says this user may read it, so the
                          badge explains *why* they can. */}
                      <VisibilityBadge
                        visibility={m.visibility}
                        isOwner={m.is_owner}
                        sharedGroupCount={m.shared_group_count}
                      />
                    </p>
                  </div>
                  <StatusPill status={m.status} />
                </div>
              </Link>
            );
          })}
        </div>
      )}

      {showUpload && (
        <UploadModal
          token={token}
          onClose={() => setShowUpload(false)}
          onUploaded={() => {
            setShowUpload(false);
            fetchMeetings();
          }}
        />
      )}

      {showRecord && (
        <RecordModal
          token={token}
          onClose={() => {
            setShowRecord(false);
            // Re-scan: a closed-but-unsent recording should surface immediately.
            setRecoveryTick((n) => n + 1);
          }}
          onUploaded={() => {
            setShowRecord(false);
            setRecoveryTick((n) => n + 1);
            fetchMeetings();
          }}
        />
      )}

      {showInvite && (
        <InviteModal
          token={token}
          onClose={() => setShowInvite(false)}
          onStarted={(inv) => {
            setShowInvite(false);
            addInvite(inv);
          }}
        />
      )}

      {showWelcome && <WelcomeModal onDone={onboarding.markWelcomeSeen} />}
    </div>
  );
}

function RecordModal({
  token,
  onClose,
  onUploaded,
}: {
  token: string | null;
  onClose: () => void;
  onUploaded: (meetingId: string) => void;
}) {
  const {
    state,
    elapsed,
    error,
    persistenceWarning,
    supported,
    audioDetected,
    recordingId,
    start,
    stop,
    cancel,
  } = useTabRecorder();
  const tv = useTranslations("meetView");
  const [title, setTitle] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  // NUM-1591: the durable id of the finished-but-unconfirmed take. Once set, the
  // recording lives in IndexedDB and is NEVER dropped except by an explicit
  // discard — close/reload/failed-upload all keep it for recovery.
  const [pendingId, setPendingId] = useState<string | null>(null);
  // NUM-1157: the finished take carried no audio; hold it and make the user
  // confirm (upload anyway / re-record) before we feed silence to the pipeline.
  const [parkedSilent, setParkedSilent] = useState(false);
  // NUM-1592: "retrying in Ns…" status while the bounded-backoff loop waits.
  const [retryStatus, setRetryStatus] = useState<string | null>(null);
  // Abort a pending backoff wait if the modal unmounts mid-retry.
  const abortRef = useRef<AbortController | null>(null);

  // NUM-1251: while a local recording is live, heartbeat a presence signal so
  // the calendar auto-join poller backs off (local recorder wins — never send a
  // bot to a meeting the user is already capturing on their own machine). The
  // effect runs only while state === "recording": it registers on start, beats
  // every 30s, and posts an "end" on cleanup (stop, cancel, close, or unmount).
  // Best-effort throughout — a failed beat never touches the recording itself.
  useEffect(() => {
    if (state !== "recording") return;
    const sid =
      (typeof crypto !== "undefined" && crypto.randomUUID?.()) ||
      `rec-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const beat = () => {
      void apiFetch("/meetings/local-recorder/heartbeat", {
        method: "POST",
        token,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_session_id: sid }),
      }).catch(() => {});
    };
    beat();
    const iv = setInterval(beat, 30_000);
    return () => {
      clearInterval(iv);
      void apiFetch("/meetings/local-recorder/end", {
        method: "POST",
        token,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_session_id: sid }),
      }).catch(() => {});
    };
  }, [state, token]);

  // Abort any pending backoff wait if the modal unmounts mid-retry.
  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  // NUM-1592: upload the durable recording with bounded-backoff auto-retry.
  // The blob is read from IndexedDB (not RAM), so a failed attempt keeps it on
  // disk; only a confirmed 202 + meeting_id purges the local copy. When retries
  // are exhausted (or the failure is permanent) we surface manual Retry/Download.
  async function doUpload(id: string) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setUploading(true);
    setUploadError(null);
    setRetryStatus(null);
    const result = await uploadRecordingWithRetry(id, {
      token,
      signal: controller.signal,
      onProgress: (p: RetryProgress) => {
        if (p.result.ok || p.nextDelayMs == null) {
          setRetryStatus(null);
          return;
        }
        setRetryStatus(
          tv("recordModal.retryStatus", {
            attempt: p.attempt,
            max: p.maxAttempts,
            secs: Math.round(p.nextDelayMs / 1000),
          }),
        );
      },
    });
    setRetryStatus(null);
    if (!result.ok) {
      setUploadError(result.detail || tv("recordModal.uploadFailedSafe"));
      setUploading(false);
      return;
    }
    onUploaded(result.meetingId as string);
  }

  async function handleStop() {
    // Latch the current audio flag + id before stop() tears things down.
    const heardAudio = audioDetected;
    const id = recordingId;
    const blob = await stop();
    if (!id || !blob || blob.size === 0) {
      setUploadError(tv("recordModal.errNothing"));
      return;
    }
    setPendingId(id);
    // Silent capture: don't process it (Whisper would hallucinate a summary).
    // Mark it silent in durable storage and let the user re-record or override.
    if (!heardAudio) {
      setParkedSilent(true);
      void patchRecording(id, { silent: true }).catch(() => {});
      return;
    }
    await doUpload(id);
  }

  async function handleDownload() {
    if (pendingId) await downloadRecording(pendingId);
  }

  function handleClose() {
    // A finished-but-unsent take is NOT discarded on close — it stays in
    // IndexedDB and the /meetings recovery prompt catches it. Only an
    // in-progress capture is torn down (tracks released); its chunks also
    // persist for recovery via stop() semantics.
    if (pendingId) {
      onClose();
      return;
    }
    if (state === "recording" || state === "stopping") {
      // Keep the persisted take; release the capture tracks without discarding.
      void stop();
    }
    onClose();
  }

  // Explicit, deliberate discard — the one path that purges the local copy.
  async function handleDiscard() {
    if (pendingId) {
      await deleteRecording(pendingId).catch(() => {});
      onClose();
      return;
    }
    cancel();
    onClose();
  }

  // Discard the parked take and return to the start view for a fresh attempt.
  async function handleReRecord() {
    if (pendingId) await deleteRecording(pendingId).catch(() => {});
    setPendingId(null);
    setParkedSilent(false);
    setUploadError(null);
  }

  const recording = state === "recording";
  const postCapture = !!pendingId || uploading || parkedSilent;

  return (
    <>
      {/* NUM-1451: persistent recording indicator with one-click stop. Fixed so
          it stays put regardless of the surface above it. Responsibility for
          informing participants is accepted once at onboarding (NUM-1449 revised
          ruling), so there is deliberately no per-meeting consent modal here. */}
      {(recording || state === "stopping") && (
        <RecordingIndicator
          elapsed={elapsed}
          stopping={state === "stopping"}
          onStop={handleStop}
          label={title.trim() ? `Recording · ${title.trim()}` : "Recording"}
        />
      )}

      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold text-gray-900">{tv("recordModal.title")}</h2>
          <button onClick={handleClose} className="text-gray-400 hover:text-gray-600">
            <Xmark width={18} height={18} />
          </button>
        </div>

        {!supported ? (
          <p className="text-sm text-gray-600">
            {tv.rich("recordModal.unsupported", { b: bold })}
          </p>
        ) : postCapture ? (
          // NUM-1591/1592: the take is finished and lives in IndexedDB. Whatever
          // happens here (silent-park, in-flight upload, or a failed upload) the
          // local copy is never dropped except by an explicit Discard.
          <>
            {parkedSilent ? (
              // NUM-1157: the captured track carried no audio. Warn BEFORE we
              // process it — a silent upload becomes a Whisper "Thank you"
              // hallucination. Let the user re-record (the fix) or override.
              <div className="flex items-start gap-3 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3">
                <WarningTriangle width={16} height={16} className="mt-0.5 shrink-0 text-amber-600" />
                <div className="text-sm text-gray-900">
                  <p className="font-medium">{tv("recordModal.silentTitle")}</p>
                  <p className="mt-0.5 text-xs text-amber-800">
                    {tv.rich("recordModal.silentBody", { b: bold })}
                  </p>
                  <p className="mt-1.5 text-xs text-amber-800">
                    {tv("recordModal.silentSaved")}
                  </p>
                </div>
              </div>
            ) : uploading ? (
              <div className="flex flex-col items-center py-6">
                <span className="h-6 w-6 animate-spin rounded-full border-2 border-bronze-deep border-t-transparent" />
                <p className="mt-3 text-sm text-gray-500">
                  {retryStatus ?? tv("recordModal.uploadingRecording")}
                </p>
                {retryStatus && (
                  <p className="mt-1 text-xs text-gray-400">{tv("recordModal.savedSafe")}</p>
                )}
              </div>
            ) : (
              <>
                <p className="text-sm text-red-600">{uploadError}</p>
                <p className="mt-2 text-sm text-gray-500">
                  {tv("recordModal.uploadFailedSafe")}
                </p>
              </>
            )}

            {!uploading && (
              <div className="mt-5 flex flex-wrap justify-end gap-2">
                <button
                  type="button"
                  onClick={handleDiscard}
                  className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100"
                >
                  {tv("recordModal.discard")}
                </button>
                <button
                  type="button"
                  onClick={handleDownload}
                  className="rounded-lg border border-gray-300 px-3.5 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                >
                  {tv("recordModal.download")}
                </button>
                {parkedSilent ? (
                  <>
                    <button
                      type="button"
                      onClick={handleReRecord}
                      className="rounded-lg border border-gray-300 px-3.5 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                    >
                      {tv("recordModal.rerecord")}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setParkedSilent(false);
                        if (pendingId) void doUpload(pendingId);
                      }}
                      className="rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
                    >
                      {tv("recordModal.uploadAnyway")}
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={() => pendingId && doUpload(pendingId)}
                    className="rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
                  >
                    {tv("recordModal.retryUpload")}
                  </button>
                )}
              </div>
            )}
          </>
        ) : state === "idle" ? (
          <>
            <p className="text-sm text-gray-600">{tv("recordModal.desc")}</p>
            <ol className="mt-3 space-y-1.5 text-xs text-gray-500 list-decimal list-inside">
              <li>{tv("recordModal.step1")}</li>
              <li>{tv.rich("recordModal.step2", { b: bold })}</li>
              <li>{tv("recordModal.step3")}</li>
            </ol>

            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={tv("recordModal.titlePlaceholder")}
              className="mt-4 w-full rounded-lg border border-gray-300 px-3 py-2 text-sm focus:border-bronze-deep focus:outline-none"
            />

            {/* NUM-1451 (revised ruling): optional, off-by-default disclosure aid.
                Announcing the recording stays the operator's easy path but is
                never forced and never blocks starting. */}
            <DisclosureHelper className="mt-4" />

            {error && <p className="mt-3 text-sm text-red-600">{error}</p>}

            <div className="mt-5 flex justify-end gap-2">
              <button
                type="button"
                onClick={handleClose}
                className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100"
              >
                {tv("cancel")}
              </button>
              <button
                type="button"
                onClick={() => start({ title: title.trim() })}
                className="inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white hover:opacity-90"
              >
                <span className="h-2.5 w-2.5 rounded-full bg-white" />
                {tv("recordModal.start")}
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="flex flex-col items-center py-6">
              <div className="flex items-center gap-2.5">
                {recording && (
                  <span className="h-3 w-3 animate-pulse rounded-full bg-red-500" />
                )}
                <span className="font-mono text-3xl tabular-nums text-gray-900">
                  {formatElapsed(elapsed)}
                </span>
              </div>
              <p className="mt-2 text-sm text-gray-500">
                {uploading
                  ? tv("recordModal.uploadingRecording")
                  : state === "stopping"
                    ? tv("recordModal.finishing")
                    : tv("recordModal.recording")}
              </p>
            </div>

            {/* NUM-1157: live silent-capture warning. After a few seconds with
                no audio crossing the noise floor, the shared surface is almost
                certainly wrong — surface it now, not after a wasted call. */}
            {recording && elapsed >= 4 && !audioDetected && (
              <div className="mb-3 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                <WarningTriangle width={14} height={14} className="mt-0.5 shrink-0 text-amber-600" />
                <span>{tv.rich("recordModal.liveSilentWarning", { b: bold })}</span>
              </div>
            )}

            {/* NUM-1592: non-fatal storage warning (e.g. disk full). The take
                keeps running from the in-memory buffer; nudge the user to stop
                and upload now so nothing is at risk. */}
            {persistenceWarning && recording && (
              <p className="mb-3 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-center text-xs text-amber-800">
                {persistenceWarning}
              </p>
            )}

            {uploadError && (
              <p className="mb-3 text-center text-sm text-red-600">{uploadError}</p>
            )}

            <div className="flex justify-center gap-2">
              <button
                type="button"
                onClick={handleDiscard}
                disabled={uploading}
                className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100 disabled:opacity-50"
              >
                {tv("recordModal.discard")}
              </button>
              <button
                type="button"
                onClick={handleStop}
                disabled={uploading || state === "stopping"}
                className="inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-4 py-2 text-sm font-medium text-white hover:opacity-90 disabled:opacity-50"
              >
                {uploading && (
                  <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-white border-t-transparent" />
                )}
                {uploading ? tv("recordModal.uploading") : tv("recordModal.stopUpload")}
              </button>
            </div>
          </>
        )}
      </div>
      </div>
    </>
  );
}

function UploadModal({
  token,
  onClose,
  onUploaded,
}: {
  token: string | null;
  onClose: () => void;
  onUploaded: (meetingId: string) => void;
}) {
  const tv = useTranslations("meetView");
  const [file, setFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await apiFetch("/meetings/upload", {
        method: "POST",
        token,
        body: form,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        setError(body.detail || tv("errors.uploadFailed", { status: res.status }));
        setUploading(false);
        return;
      }
      const data = await res.json();
      onUploaded(data.meeting_id);
    } catch {
      setError(tv("uploadModal.errNetwork"));
      setUploading(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="text-base font-semibold text-gray-900">{tv("uploadModal.title")}</h2>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600">
            <Xmark width={18} height={18} />
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          <label
            onDragOver={(e) => {
              e.preventDefault();
              setDragOver(true);
            }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragOver(false);
              const f = e.dataTransfer.files?.[0];
              if (f) setFile(f);
            }}
            className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-10 text-center transition-colors ${
              dragOver ? "border-bronze-deep bg-surface/60" : "border-gray-300"
            }`}
          >
            <Upload width={22} height={22} className="text-gray-400" />
            <span className="mt-2 text-sm text-gray-600">
              {file ? file.name : tv("uploadModal.drop")}
            </span>
            <span className="mt-1 text-xs text-gray-400">{tv("uploadModal.hint")}</span>
            <input
              type="file"
              accept=".mp3,.m4a,.wav,.mp4,.webm,audio/*,video/mp4"
              className="hidden"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </label>

          {error && <p className="mt-3 text-sm text-red-600">{error}</p>}

          <div className="mt-5 flex justify-end gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg px-3.5 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100"
            >
              {tv("cancel")}
            </button>
            <button
              type="submit"
              disabled={!file || uploading}
              className="inline-flex items-center gap-2 rounded-lg bg-bronze-deep px-3.5 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              {uploading && (
                <span className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
              )}
              {uploading ? tv("uploadModal.uploading") : tv("uploadModal.uploadBtn")}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

// NUM-1591: crash-safe recovery surface. Lists every recording persisted to
// IndexedDB that never confirmed an upload, and lets the user upload, download,
// or (only ever explicitly) discard it. Nothing here is auto-dismissed; the
// prompt disappears only once every unsent recording is resolved.
function UnsentRecordingsPrompt({
  token,
  refreshKey,
  onResolved,
}: {
  token: string | null;
  refreshKey: number;
  onResolved: () => void;
}) {
  const tv = useTranslations("meetView");
  const [items, setItems] = useState<RecordingMeta[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  // NUM-1592: transient "retrying in Ns…" status per recording while its
  // bounded-backoff upload loop is between attempts.
  const [retrying, setRetrying] = useState<Record<string, string>>({});
  // NUM-1592: if the scan itself fails we used to render nothing, which is
  // indistinguishable from "no unsent recordings". That is the failure mode Ron
  // hit: local storage was broken, the scan rejected, and the page looked clean
  // while an unsent take was unreachable. Say so instead.
  const [scanError, setScanError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    listUnfinished()
      .then((rows) => {
        if (cancelled) return;
        setItems(rows);
        setScanError(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        const name =
          typeof err === "object" && err !== null
            ? ((err as { name?: string }).name ?? "")
            : "";
        setScanError(name ? `${name}` : "unknown error");
      });
    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (scanError) {
    return (
      <div className="mb-6 rounded-xl border border-amber-300 bg-amber-50 p-4">
        <p className="text-sm font-medium text-amber-900">
          Couldn&apos;t check this device for unsent recordings
        </p>
        <p className="mt-0.5 text-xs text-amber-700">
          Local recording storage isn&apos;t available in this browser ({scanError}).
          Browser-tab recordings won&apos;t survive a reload until this clears, so
          upload each take before closing the tab.
        </p>
      </div>
    );
  }

  if (items.length === 0) return null;

  async function handleUpload(id: string) {
    setBusyId(id);
    setErrors((e) => ({ ...e, [id]: "" }));
    setRetrying((r) => ({ ...r, [id]: "" }));
    const res = await uploadRecordingWithRetry(id, {
      token,
      onProgress: (p: RetryProgress) => {
        if (p.result.ok || p.nextDelayMs == null) {
          setRetrying((r) => ({ ...r, [id]: "" }));
          return;
        }
        const secs = Math.round(p.nextDelayMs / 1000);
        setRetrying((r) => ({
          ...r,
          [id]: tv("recovery.retryStatus", {
            attempt: p.attempt,
            max: p.maxAttempts,
            secs,
          }),
        }));
      },
    });
    setBusyId(null);
    setRetrying((r) => ({ ...r, [id]: "" }));
    if (res.ok) {
      setItems((prev) => prev.filter((r) => r.id !== id));
      onResolved();
    } else {
      setErrors((e) => ({
        ...e,
        [id]: res.detail || tv("recovery.uploadFailed"),
      }));
    }
  }

  async function handleDiscard(id: string) {
    if (
      typeof window !== "undefined" &&
      !window.confirm(tv("recovery.confirmDiscard"))
    ) {
      return;
    }
    await deleteRecording(id).catch(() => {});
    setItems((prev) => prev.filter((r) => r.id !== id));
  }

  return (
    <div className="mb-6 rounded-xl border border-amber-300 bg-amber-50 p-4">
      <p className="text-sm font-medium text-amber-900">
        {tv("recovery.heading", { count: items.length })}
      </p>
      <p className="mt-0.5 text-xs text-amber-700">{tv("recovery.body")}</p>
      <div className="mt-3 space-y-2">
        {items.map((r) => (
          <div key={r.id} className="rounded-lg border border-amber-200 bg-white p-3">
            <div className="flex items-center justify-between gap-3">
              <div className="min-w-0">
                <p className="truncate text-sm font-medium text-gray-900">
                  {r.title || tv("recovery.untitled")}
                </p>
                <p className="mt-0.5 text-xs text-gray-500">
                  {new Date(r.createdAt).toLocaleString()}
                  {" · "}
                  {formatBytes(r.size)}
                  {r.durationSec ? ` · ${formatElapsed(r.durationSec)}` : ""}
                  {r.silent ? ` · ${tv("recovery.noAudio")}` : ""}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <button
                  type="button"
                  onClick={() => handleDiscard(r.id)}
                  disabled={busyId === r.id}
                  className="rounded-lg px-3 py-1.5 text-xs font-medium text-gray-600 hover:bg-gray-100 disabled:opacity-50"
                >
                  {tv("recordModal.discard")}
                </button>
                <button
                  type="button"
                  onClick={() => downloadRecording(r.id)}
                  className="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium text-gray-700 hover:bg-gray-50"
                >
                  {tv("recovery.download")}
                </button>
                <button
                  type="button"
                  onClick={() => handleUpload(r.id)}
                  disabled={busyId === r.id}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-bronze-deep px-3 py-1.5 text-xs font-medium text-white hover:opacity-90 disabled:opacity-50"
                >
                  {busyId === r.id && (
                    <span className="h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent" />
                  )}
                  {busyId === r.id ? tv("recovery.uploading") : tv("recovery.uploadNow")}
                </button>
              </div>
            </div>
            {retrying[r.id] && (
              <p className="mt-2 text-xs text-amber-700">{retrying[r.id]}</p>
            )}
            {errors[r.id] && (
              <p className="mt-2 text-xs text-red-600">{errors[r.id]}</p>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
