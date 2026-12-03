"use client";

// NUM-1591: resumable, retry-safe upload for a locally-persisted recording.
//
// The rule the whole crash-safety story hangs on: the local IndexedDB copy is
// ONLY purged after the server confirms receipt (a 2xx carrying a meeting_id).
// Every failure path — network error, 413, 422, 5xx — leaves the chunks on
// disk and returns a result the UI turns into a Retry button. There is no code
// path here that both fails to confirm receipt and drops the blob.

import { apiFetch } from "./api";
import {
  assembleBlob,
  deleteRecording,
  getRecording,
  setStatus,
} from "./recordingStore";

export interface UploadResult {
  ok: boolean;
  meetingId?: string;
  status?: number;
  detail?: string;
  /**
   * NUM-1592: is this failure transient and worth an automatic retry? True for
   * network errors, 5xx, 429, and an ambiguous 2xx-without-meeting-id. False
   * for permanent client errors (413/422/other 4xx) and local problems
   * (missing/empty recording) that a retry cannot fix.
   */
  retryable?: boolean;
}

// Injectable so the retry/purge logic is unit-testable without a real network.
export type Fetcher = typeof apiFetch;

export interface UploadOptions {
  token: string | null;
  fetcher?: Fetcher;
}

export async function uploadRecording(
  id: string,
  opts: UploadOptions,
): Promise<UploadResult> {
  const fetcher = opts.fetcher ?? apiFetch;

  const rec = await getRecording(id);
  if (!rec) {
    return { ok: false, retryable: false, detail: "Recording not found on this device." };
  }

  const blob = await assembleBlob(id);
  if (!blob || blob.size === 0) {
    return { ok: false, retryable: false, detail: "The recording is empty — nothing to upload." };
  }

  await setStatus(id, "uploading").catch(() => {});

  const form = new FormData();
  const filename = `${(rec.title || "Recorded meeting").replace(/[^\w.-]+/g, "_")}.webm`;
  form.append("file", new File([blob], filename, { type: rec.mime || "audio/webm" }));
  // Double-submit guard (issue AC): tag every POST with the stable client
  // recording id so a retried upload after an ambiguous failure is traceable to
  // one capture. Unknown multipart fields are ignored server-side today.
  form.append("client_recording_id", id);
  if (rec.attestedAt) form.append("attested_at", rec.attestedAt);
  if (rec.consentCopyVersion) form.append("consent_copy_version", rec.consentCopyVersion);

  const path = rec.title
    ? `/meetings/upload?title=${encodeURIComponent(rec.title)}`
    : "/meetings/upload";

  let res: Response;
  try {
    res = await fetcher(path, { method: "POST", token: opts.token, body: form });
  } catch {
    // Network failure: keep the blob, flip back to a retryable state.
    await setStatus(id, "stopped").catch(() => {});
    return {
      ok: false,
      retryable: true,
      detail: "Network error while uploading. The recording is safe — retrying.",
    };
  }

  if (!res.ok) {
    await setStatus(id, "stopped").catch(() => {});
    const body = await res.json().catch(() => ({}) as { detail?: string });
    // 5xx and 429 are transient (server hiccup / rate limit) — retry. Other 4xx
    // (413 too large, 422 unprocessable, …) are permanent for this blob: a retry
    // of the same bytes cannot succeed, so surface it for a manual decision.
    const retryable = res.status >= 500 || res.status === 429;
    return {
      ok: false,
      status: res.status,
      retryable,
      detail: body.detail || `Upload failed (${res.status}). The recording is safe — try again.`,
    };
  }

  const data = await res.json().catch(() => ({}) as { meeting_id?: string });
  if (!data.meeting_id) {
    // A 2xx with no meeting id is not a confirmed receipt — do NOT purge. Treat
    // as transient (ambiguous ack) and retry.
    await setStatus(id, "stopped").catch(() => {});
    return {
      ok: false,
      status: res.status,
      retryable: true,
      detail: "Upload did not return a meeting id — the recording is kept. Try again.",
    };
  }

  // Confirmed server receipt (202 + meeting_id): now, and only now, purge.
  await deleteRecording(id).catch(() => {});
  return { ok: true, meetingId: data.meeting_id, status: res.status };
}

/** Progress callback fired once per completed attempt in the backoff loop. */
export interface RetryProgress {
  attempt: number; // 1-based index of the attempt that just completed
  maxAttempts: number;
  result: UploadResult; // the outcome of this attempt
  /** ms until the next automatic attempt, or null if we are giving up. */
  nextDelayMs: number | null;
}

export interface RetryOptions extends UploadOptions {
  /** Total attempts including the first (default 4). */
  maxAttempts?: number;
  /** First backoff delay in ms; doubles each retry (default 2000). */
  baseDelayMs?: number;
  /** Cap on any single backoff delay (default 30000). */
  maxDelayMs?: number;
  /** Injectable sleep (tests). Receives the signal so waits abort promptly. */
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>;
  /** Abort pending retries (dialog closed, discarded, navigated away). */
  signal?: AbortSignal;
  /** Notified after every attempt so the UI can show "retrying in Ns…". */
  onProgress?: (p: RetryProgress) => void;
}

function defaultSleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

/**
 * NUM-1592: upload with bounded exponential backoff. Retries only *transient*
 * failures (see `UploadResult.retryable`): a permanent 4xx or a local problem
 * returns immediately so the UI can offer download/discard instead of spinning.
 * The local IndexedDB copy is never dropped by a failed attempt — that
 * guarantee lives in `uploadRecording` and holds across every retry here.
 */
export async function uploadRecordingWithRetry(
  id: string,
  opts: RetryOptions,
): Promise<UploadResult> {
  const maxAttempts = Math.max(1, opts.maxAttempts ?? 4);
  const baseDelayMs = opts.baseDelayMs ?? 2000;
  const maxDelayMs = opts.maxDelayMs ?? 30000;
  const sleep = opts.sleep ?? defaultSleep;

  let last: UploadResult = { ok: false, retryable: false, detail: "Upload not attempted." };
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    if (opts.signal?.aborted) {
      return { ok: false, retryable: false, detail: "Upload cancelled." };
    }
    last = await uploadRecording(id, opts);
    if (last.ok) {
      opts.onProgress?.({ attempt, maxAttempts, result: last, nextDelayMs: null });
      return last;
    }
    const willRetry = last.retryable === true && attempt < maxAttempts;
    const nextDelayMs = willRetry
      ? Math.min(maxDelayMs, baseDelayMs * 2 ** (attempt - 1))
      : null;
    opts.onProgress?.({ attempt, maxAttempts, result: last, nextDelayMs });
    if (!willRetry) return last;
    await sleep(nextDelayMs as number, opts.signal);
  }
  return last;
}

/** Local escape hatch: download the reassembled .webm so the user always has it. */
export async function downloadRecording(id: string): Promise<boolean> {
  const blob = await assembleBlob(id);
  if (!blob || blob.size === 0) return false;
  const rec = await getRecording(id);
  const name = `${(rec?.title || "recording").replace(/[^\w.-]+/g, "_")}.webm`;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Revoke on the next tick so the download has committed.
  setTimeout(() => URL.revokeObjectURL(url), 4000);
  return true;
}
