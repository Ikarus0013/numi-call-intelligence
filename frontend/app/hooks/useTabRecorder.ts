"use client";

// NUM-1104 (child of NUM-1057, capture ladder L1): sovereign browser tab-recorder.
//
// The zero-install MVP of the "capture on the user's OWN machine" convenience
// layer. We ask the browser to share the meeting *tab* (getDisplayMedia with
// audio) and the user's *mic* (getUserMedia), mix the two audio tracks with the
// Web Audio API, and record the mix to a single audio/webm blob via
// MediaRecorder. The blob is uploaded to POST /meetings/upload (which already
// accepts webm) — no bot, no Azure, no third party.
//
// Known MVP limits (see NUM-1104 desktop-app note):
//   - Chrome/Edge only. getDisplayMedia audio capture is unsupported in Safari
//     and only captures *tab* audio (not window/system) reliably on macOS.
//   - The user must share the browser tab the meeting runs in (Google Meet,
//     Teams web, Zoom web). Native desktop clients (Zoom/Teams app) are out of
//     scope for the browser recorder — that's the ScreenCaptureKit/WASAPI path.

import { useCallback, useEffect, useRef, useState } from "react";

import {
  appendChunk,
  createRecording,
  deleteRecording,
  newRecordingId,
  patchRecording,
} from "@/app/lib/recordingStore";

export type RecorderState = "idle" | "recording" | "stopping";

/** NUM-1451/NUM-1157 metadata stamped onto the durable recording at start. */
export interface RecordingStartMeta {
  title?: string;
  attestedAt?: string | null;
  consentCopyVersion?: string | null;
}

export interface TabRecorder {
  state: RecorderState;
  /** Seconds elapsed while recording. */
  elapsed: number;
  /** Human-readable error to surface, or null. */
  error: string | null;
  /**
   * NUM-1592: non-fatal durability warning. Set when persisting a chunk to
   * IndexedDB fails (most importantly `QuotaExceededError` — the device ran out
   * of storage). The live capture keeps running from the in-memory buffer, but
   * newer chunks may not survive a crash, so we surface this so the user can
   * free space or stop and upload now. Null when persistence is healthy.
   */
  persistenceWarning: string | null;
  /** Whether the browser supports tab-audio capture at all. */
  supported: boolean;
  /**
   * NUM-1591: the client-generated id of the recording currently being (or
   * just) captured. Chunks are persisted to IndexedDB under this id as they
   * arrive, so the take survives a crash and can be recovered/uploaded later.
   * Null while idle before the first `start()`.
   */
  recordingId: string | null;
  /**
   * NUM-1157: has the mixed capture carried any real audio yet? Starts false
   * and flips true the first moment the tab+mic level crosses the noise floor.
   * If it is still false after a few seconds of recording, the user almost
   * certainly shared a silent surface (a Window/Screen instead of a Tab, forgot
   * "Share tab audio", or is on a desktop Zoom/Teams app the recorder can't
   * hear). The UI warns on this BEFORE upload so we never process silence and
   * summarise a Whisper hallucination.
   */
  audioDetected: boolean;
  /** Start capture. Resolves once recording has begun (or sets `error`). */
  start: (meta?: RecordingStartMeta) => Promise<void>;
  /** Stop capture. Resolves with the recorded blob (or null on failure). */
  stop: () => Promise<Blob | null>;
  /**
   * Abort and discard: stop tracks, drop buffered chunks, delete the durable
   * local copy, and reset to idle. This is the ONLY path that purges an
   * un-uploaded recording from device storage (nothing is auto-discarded).
   */
  cancel: () => void;
}

function isSupported(): boolean {
  if (typeof navigator === "undefined" || typeof window === "undefined") {
    return false;
  }
  return (
    typeof navigator.mediaDevices?.getDisplayMedia === "function" &&
    typeof navigator.mediaDevices?.getUserMedia === "function" &&
    typeof window.MediaRecorder === "function"
  );
}

/** Pick a webm mime type the running browser can actually record. */
function pickMimeType(): string {
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
  ];
  for (const type of candidates) {
    if (window.MediaRecorder.isTypeSupported(type)) return type;
  }
  return ""; // let the browser choose; blob is still uploadable as .webm
}

// Byte time-domain samples are centred on 128 for pure silence. Speech (even
// quiet far-end tab audio) swings the waveform by tens of counts; ambient line
// noise stays within ~2. A peak deviation at or above this over the whole
// recording means we heard real audio.
const SILENCE_PEAK_THRESHOLD = 4;

/**
 * NUM-1592: was a persistence failure a storage-quota exhaustion? Browsers
 * report this as a `QuotaExceededError` DOMException (legacy code 22). We treat
 * it specially because it is the one failure the user can act on (free space /
 * stop and upload now) rather than an opaque IndexedDB hiccup.
 */
function isQuotaError(err: unknown): boolean {
  if (typeof DOMException !== "undefined" && err instanceof DOMException) {
    return err.name === "QuotaExceededError" || err.code === 22;
  }
  return (
    typeof err === "object" &&
    err !== null &&
    (err as { name?: string }).name === "QuotaExceededError"
  );
}

/**
 * NUM-1592: the failure's own name, appended to the user-facing warning. Ron's
 * failed QA produced a screenshot reading only "Couldn't save the latest part of
 * this recording", which named neither the cause nor even the layer. A storage
 * failure is rare enough that a short code costs the user nothing and turns the
 * next report into a diagnosis.
 */
function errCode(err: unknown): string {
  const name =
    typeof err === "object" && err !== null
      ? ((err as { name?: string }).name ?? "")
      : "";
  return name ? ` (${name})` : "";
}

export function useTabRecorder(): TabRecorder {
  const [state, setState] = useState<RecorderState>("idle");
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [supported, setSupported] = useState(true);
  const [audioDetected, setAudioDetected] = useState(false);
  const [recordingId, setRecordingId] = useState<string | null>(null);
  const [persistenceWarning, setPersistenceWarning] = useState<string | null>(null);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  // NUM-1591: the id + running sequence number of the recording being persisted
  // to IndexedDB. `seqRef` labels each chunk so reassembly is deterministic.
  const recordingIdRef = useRef<string | null>(null);
  const seqRef = useRef(0);
  const startedAtRef = useRef(0);
  const displayStreamRef = useRef<MediaStream | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const mimeRef = useRef<string>("audio/webm");

  useEffect(() => {
    setSupported(isSupported());
  }, []);

  const teardown = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    displayStreamRef.current?.getTracks().forEach((t) => t.stop());
    micStreamRef.current?.getTracks().forEach((t) => t.stop());
    displayStreamRef.current = null;
    micStreamRef.current = null;
    if (audioCtxRef.current && audioCtxRef.current.state !== "closed") {
      audioCtxRef.current.close().catch(() => {});
    }
    audioCtxRef.current = null;
    analyserRef.current = null;
    recorderRef.current = null;
  }, []);

  // Best-effort cleanup if the component unmounts mid-recording.
  useEffect(() => () => teardown(), [teardown]);

  const start = useCallback(async (meta?: RecordingStartMeta) => {
    if (state !== "idle") return;
    setError(null);
    setElapsed(0);
    setAudioDetected(false);
    setPersistenceWarning(null);
    chunksRef.current = [];
    seqRef.current = 0;

    if (!isSupported()) {
      setSupported(false);
      setError("This browser can't record tab audio. Use Chrome or Edge on desktop.");
      return;
    }

    let displayStream: MediaStream;
    try {
      // `video: true` is required — Chrome only exposes tab audio when a video
      // surface is also shared. We keep the video track only to satisfy the API
      // and immediately drop it from the recording graph (audio-only output).
      displayStream = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: true,
      });
    } catch {
      setError("Screen-share was cancelled. Pick the meeting tab and check \"Share tab audio\".");
      return;
    }

    if (displayStream.getAudioTracks().length === 0) {
      displayStream.getTracks().forEach((t) => t.stop());
      setError(
        'No tab audio captured. Re-try and tick "Share tab audio" in the share dialog (share a Chrome tab, not a window or your whole screen).',
      );
      return;
    }
    displayStreamRef.current = displayStream;

    // Mic is best-effort: a meeting recording is still useful with only the
    // far-end (tab) audio if the user declines mic access.
    let micStream: MediaStream | null = null;
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      });
      micStreamRef.current = micStream;
    } catch {
      micStream = null;
    }

    // Mix tab audio + mic into a single mono/stereo track via Web Audio.
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext })
        .webkitAudioContext;
    const audioCtx = new AudioCtx();
    audioCtxRef.current = audioCtx;
    const destination = audioCtx.createMediaStreamDestination();

    // Fan every source into both the recording sink AND a shared analyser, so
    // the level meter below sees exactly what gets recorded (tab + mic mix).
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 2048;
    analyserRef.current = analyser;

    const displaySource = audioCtx.createMediaStreamSource(displayStream);
    displaySource.connect(destination);
    displaySource.connect(analyser);
    if (micStream) {
      const micSource = audioCtx.createMediaStreamSource(micStream);
      micSource.connect(destination);
      micSource.connect(analyser);
    }

    mimeRef.current = pickMimeType() || "audio/webm";

    // NUM-1591: register the durable recording BEFORE any chunk can arrive, so
    // the very first `ondataavailable` has a metadata row to attach to. Best
    // effort — if IndexedDB is unavailable we fall back to in-memory-only
    // capture (today's behaviour) rather than refusing to record.
    const id = newRecordingId();
    recordingIdRef.current = id;
    seqRef.current = 0;
    setRecordingId(id);
    void createRecording({
      id,
      title: (meta?.title ?? "").trim(),
      mime: mimeRef.current,
      durationSec: 0,
      status: "recording",
      silent: false,
      attestedAt: meta?.attestedAt ?? null,
      consentCopyVersion: meta?.consentCopyVersion ?? null,
    }).catch((err) => {
      // NUM-1592: this used to be swallowed outright, which is the worst case to
      // hide: if the durable record can't even be created, the whole point of
      // this ticket (surviving a crash) is silently off for the entire take.
      setPersistenceWarning(
        `Couldn't prepare local crash-recovery storage for this recording${errCode(
          err,
        )}. Recording continues, but don't reload this tab. Stop and upload when you're done.`,
      );
    });

    const recorder = new MediaRecorder(
      destination.stream,
      mimeRef.current ? { mimeType: mimeRef.current } : undefined,
    );
    recorderRef.current = recorder;
    recorder.ondataavailable = (e) => {
      if (!e.data || e.data.size === 0) return;
      chunksRef.current.push(e.data);
      // Checkpoint the chunk to durable storage as it arrives. Fire-and-forget
      // with an explicit seq so a crash between chunks still reassembles in
      // order; a persistence failure must never interrupt the live capture.
      const seq = seqRef.current++;
      void appendChunk(id, seq, e.data).catch((err) => {
        // NUM-1592: never let a storage failure crash the recording. Surface a
        // non-fatal warning (esp. for a full disk) so the user can free space
        // or stop and upload now; the take continues from the in-memory buffer.
        setPersistenceWarning(
          isQuotaError(err)
            ? "This device is low on storage, so the recording may not be fully saved for crash recovery. Free up space, or stop and upload now to be safe."
            : `Couldn't save the latest part of this recording to local storage${errCode(
                err,
              )}. Recording continues, but don't reload this tab. Stop and upload when you're done.`,
        );
      });
    };

    // If the user clicks Chrome's own "Stop sharing" bar, end the recording.
    displayStream.getVideoTracks()[0]?.addEventListener("ended", () => {
      if (recorderRef.current?.state === "recording") {
        recorderRef.current.stop();
      }
    });

    recorder.start(1000); // 1s timeslice so chunks flush steadily
    setState("recording");

    const startedAt = Date.now();
    startedAtRef.current = startedAt;
    const sampleBuf = new Uint8Array(analyser.fftSize);
    timerRef.current = setInterval(() => {
      setElapsed(Math.floor((Date.now() - startedAt) / 1000));
      // Peak-detect the mixed waveform. Once we've heard real audio we stop
      // re-checking (audioDetected latches true for the rest of the take).
      const a = analyserRef.current;
      if (!a) return;
      a.getByteTimeDomainData(sampleBuf);
      let peak = 0;
      for (let i = 0; i < sampleBuf.length; i++) {
        const dev = Math.abs(sampleBuf[i] - 128);
        if (dev > peak) peak = dev;
      }
      if (peak >= SILENCE_PEAK_THRESHOLD) setAudioDetected(true);
    }, 1000);
  }, [state]);

  const stop = useCallback(async (): Promise<Blob | null> => {
    const recorder = recorderRef.current;
    if (!recorder) {
      teardown();
      setState("idle");
      return null;
    }
    setState("stopping");
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }

    const blob = await new Promise<Blob | null>((resolve) => {
      recorder.onstop = () => {
        const type = mimeRef.current || "audio/webm";
        const out = chunksRef.current.length
          ? new Blob(chunksRef.current, { type })
          : null;
        resolve(out);
      };
      if (recorder.state !== "inactive") {
        recorder.stop();
      } else {
        recorder.onstop?.(new Event("stop"));
      }
    });

    // NUM-1591: finalize the durable record — mark it "stopped" (finished but
    // not yet confirmed by the server) and stamp the real duration. The entry
    // and its chunks are intentionally kept: only a confirmed upload (or an
    // explicit cancel/discard) removes them.
    const id = recordingIdRef.current;
    if (id) {
      const durationSec = startedAtRef.current
        ? Math.max(0, Math.round((Date.now() - startedAtRef.current) / 1000))
        : 0;
      void patchRecording(id, { status: "stopped", durationSec }).catch(() => {});
    }

    teardown();
    setState("idle");
    return blob;
  }, [teardown]);

  const cancel = useCallback(() => {
    const recorder = recorderRef.current;
    if (recorder && recorder.state !== "inactive") {
      recorder.onstop = null;
      try {
        recorder.stop();
      } catch {
        // already stopped
      }
    }
    chunksRef.current = [];
    // NUM-1591: an explicit discard is the one place we purge the durable copy.
    const id = recordingIdRef.current;
    if (id) void deleteRecording(id).catch(() => {});
    recordingIdRef.current = null;
    setRecordingId(null);
    teardown();
    setElapsed(0);
    setError(null);
    setAudioDetected(false);
    setPersistenceWarning(null);
    setState("idle");
  }, [teardown]);

  return {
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
  };
}
