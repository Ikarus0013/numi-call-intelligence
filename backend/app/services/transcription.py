import asyncio
import contextlib
import logging
import math
import multiprocessing as mp
import os
import tempfile
import time
import uuid
from concurrent.futures import ProcessPoolExecutor

from minio import Minio

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.scope import with_unscoped

logger = logging.getLogger(__name__)

# NUM-711: surface a stable provider label on `call_transcribed` so the
# event survives a future swap to AssemblyAI without breaking funnel
# queries that filter on this prop.
# NUM-739: derive from the configured model so a turbo vs. large-v3
# comparison is recoverable from analytics (the WER/latency eval gate).
_TRANSCRIPTION_PROVIDER = f"whisper-{settings.whisper_model_name}"

# NUM-725: spawn, not fork. CTranslate2 is native code and fork-after-import
# is unsafe; spawn re-imports cleanly in the child.
_MP_CTX = mp.get_context("spawn")

# NUM-1159: the product only targets EN/DE/NL. faster-whisper's default is a
# blind auto-detect over ~99 languages from a short opening window; on
# short/ambiguous/noisy audio it mis-picks (Ron hit Dutch->Spanish, a known
# confusion) and then "transcribes" garbage. We constrain detection to this set
# so the result can NEVER be a language we do not target — worst case it picks
# the best-fitting of the three.
SUPPORTED_LANGUAGES = ("en", "de", "nl")

# faster-whisper analyses language over 30s Mel windows at 16 kHz.
_LANG_SR = 16000
_LANG_WINDOW_SAMPLES = 30 * _LANG_SR
# Sample detection at a few points across the recording, not just the opening:
# the first 30s can be silence, hold music, or a single speaker (another failure
# mode Ron hit). We weighted-vote the supported-language probabilities across
# these windows.
_LANG_MAX_WINDOWS = 3

# NUM-1551: wall-clock budget multiplier over the probed audio duration.
# Measured on prod (2-core, large-v3-turbo int8): ~0.54x realtime, i.e. wall
# clock ~1.85x audio duration. 3x leaves ~1.6x headroom over the measured rate
# (box contention, cold model) while still bounding a genuinely hung worker.
_TIMEOUT_SCALE = 3.0


class TranscriptionTimeout(TimeoutError):
    """Transcription exceeded its wall-clock budget and the worker was killed.

    ``capped`` distinguishes "the recording needs more time than the configured
    ceiling allows" (a re-run deterministically hits the same wall, so the UI
    must not offer it as a fix) from "the worker stalled inside a budget it
    should have met" (the NUM-725 hang class; a re-run may well succeed).
    """

    def __init__(
        self, *, duration_s: float | None, timeout_s: int, capped: bool
    ) -> None:
        self.duration_s = duration_s
        self.timeout_s = timeout_s
        self.capped = capped
        dur = f"{duration_s:.0f}s" if duration_s is not None else "unknown"
        super().__init__(
            f"transcription exceeded {timeout_s}s (audio duration: {dur})"
        )


# Single-worker process pool: large-v3 is memory-heavy; one at a time avoids
# OOM. The worker is killable on hang (vs. an orphaned ThreadPoolExecutor
# thread that would pin a CPU forever) — see `_run_in_worker` for the
# timeout + respawn logic.
_executor: ProcessPoolExecutor | None = None
_executor_lock: asyncio.Lock | None = None

# NUM-1565: single-slot gate over the WHOLE CPU-bound pipeline (probe +
# transcribe + diarize + summarize-persist), acquired by the pipeline
# entrypoints (`process_meeting`, `transcribe_call`) BEFORE they open a DB
# session. Two invariants this buys on the 2-core / 3.8 GB box:
#
#   * The NUM-1551 wall-clock budget starts when a job actually STARTS, not
#     when it is submitted behind the single worker. Without this, a burst of
#     N uploads started N timers at once; every still-queued job's timer fired
#     simultaneously ~1h later, each killing the shared pool under the others
#     (`cancel_futures=True` cancelled sibling futures, and the resulting
#     CancelledError is not an `Exception`, so their rows never left
#     `transcribing` — the NUM-1565 stuck-forever class).
#   * Whisper (~2 GB) and pyannote/torch never run concurrently: one meeting's
#     diarize stage overlapping another's transcribe stage was enough to OOM
#     the container (the hourly ~15 s 502 blips while docker restarted it).
#
# A queued pipeline holds NOTHING while it waits (no DB session, no memory),
# so a restart-requeued backlog of 19 meetings idles harmlessly in line
# instead of exhausting the connection pool at boot.
_pipeline_slot: asyncio.Semaphore | None = None

# Module-level holder, populated by `_worker_init` inside each WORKER process.
# In the parent process this stays None; the parent never calls `_model.*`.
_model = None


def _worker_init() -> None:
    """ProcessPoolExecutor initializer: loads the Whisper model into the worker."""
    global _model
    from faster_whisper import WhisperModel

    # NUM-725: spawn-context workers are fresh Python processes with no
    # inherited logging config — uvicorn's handler setup happens only in
    # the parent. Without basicConfig here, the stage logs we added
    # (`transcribe:minio_download_done`, `transcribe:whisper_done`,
    # `Loading Whisper …`) get silently dropped at INFO level. Configure
    # the worker's root logger so its output reaches the container's
    # stderr (and therefore `docker compose logs`).
    logging.basicConfig(
        level=logging.INFO,
        format="worker:%(name)s:%(levelname)s %(message)s",
    )

    compute_type = "float16" if settings.whisper_device == "cuda" else "int8"
    logger.info(
        "Loading Whisper %s on %s (%s) in worker pid=%d…",
        settings.whisper_model_name,
        settings.whisper_device,
        compute_type,
        os.getpid(),
    )
    _model = WhisperModel(
        settings.whisper_model_name,
        device=settings.whisper_device,
        compute_type=compute_type,
    )
    logger.info("Whisper model ready in worker pid=%d.", os.getpid())


def _warmup() -> str:
    """First task submitted at startup — forces `_worker_init` to run before
    the first user upload pays the 3 GB model-load cost on its own clock."""
    return _TRANSCRIPTION_PROVIDER


def _build_executor() -> ProcessPoolExecutor:
    return ProcessPoolExecutor(
        max_workers=1, mp_context=_MP_CTX, initializer=_worker_init,
    )


# Strong references: the event loop keeps only weak refs to tasks, so a
# fire-and-forget warmup could be garbage-collected mid model load.
_warmup_tasks: set[asyncio.Task] = set()


def _spawn_warmup(pool: ProcessPoolExecutor) -> None:
    """Warm ``pool`` in the background so the failure path stays fast."""

    async def _warm() -> None:
        try:
            await asyncio.to_thread(
                lambda: pool.submit(_warmup).result(timeout=600)
            )
        except Exception:
            logger.exception("Replacement worker warmup failed")

    task = asyncio.get_running_loop().create_task(_warm(), name="whisper-warmup")
    _warmup_tasks.add(task)
    task.add_done_callback(_warmup_tasks.discard)


def _terminate_pool(pool: ProcessPoolExecutor) -> None:
    """Hard-kill of a hung pool's worker processes.

    `pool.shutdown(wait=False)` only stops the pool from accepting new
    tasks — any in-flight task keeps running in the worker until it
    completes. For a hang we need to actually kill the worker so the
    box stops paying CPU/RAM for an abandoned transcription. Uses the
    private `_processes` map because concurrent.futures has no public
    kill-workers API on Python 3.11.

    NUM-1551: the worker snapshot MUST happen before `shutdown()` —
    `ProcessPoolExecutor.shutdown()` unconditionally sets `_processes = None`,
    so the previous post-shutdown lookup always saw an empty map and never
    terminated anything. That is why the 08-24 incident logs show
    `transcribe:whisper_done` ~10 min AFTER `transcribe:timeout … killing
    worker pool`: the kill was a no-op and 2x25 min of CPU went to results
    that were discarded. SIGTERM first, escalate to SIGKILL after a short
    grace (the worker is usually deep in a native CTranslate2 loop), and log
    a per-pid proof line either way.
    """
    workers = list((getattr(pool, "_processes", None) or {}).values())
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        logger.exception("Failed to shutdown stale transcription pool")
    for proc in workers:
        try:
            if not proc.is_alive():
                continue
            proc.terminate()
            proc.join(timeout=5)
            escalated = proc.is_alive()
            if escalated:
                proc.kill()
                proc.join(timeout=5)
            logger.info(
                "transcribe:worker_killed pid=%s sigkill=%s alive_after=%s",
                proc.pid, escalated, proc.is_alive(),
            )
        except Exception:
            logger.exception("Failed to terminate stale transcription worker")


def pipeline_slot():
    """The one-at-a-time gate for CPU-bound pipeline work (NUM-1565).

    Returns the shared semaphore for ``async with``. Before
    ``init_whisper_model`` runs (unit tests exercising pipeline logic in
    isolation) there is nothing to serialize, so a no-op context is returned
    and the pipelines behave exactly as before the gate existed.
    """
    if _pipeline_slot is None:
        return contextlib.nullcontext()
    return _pipeline_slot


def init_whisper_model() -> None:
    """Start the transcription worker pool and warm it.

    Called once at app startup. The model now lives inside the worker
    process so the FastAPI parent stays slim and the worker can be killed
    + respawned on hang without recycling the API server.
    """
    global _executor, _executor_lock, _pipeline_slot
    _executor_lock = asyncio.Lock()
    _pipeline_slot = asyncio.Semaphore(1)
    _executor = _build_executor()
    try:
        # 10 min covers a cold-start HF download for non-default model
        # names (large-v3 is pre-baked into the image; anything else
        # downloads on first run).
        _executor.submit(_warmup).result(timeout=600)
    except Exception:
        logger.exception("Worker warmup failed; transcription may be unavailable.")


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


def _emit_call_transcribed(
    db,
    *,
    workspace_id: uuid.UUID | None,
    rep_id: uuid.UUID | None,
    call_id: uuid.UUID,
    transcription_ms: int,
) -> None:
    """Best-effort `call_transcribed` capture. Never raises."""
    if workspace_id is None or rep_id is None:
        return
    from app.models.workspace import Workspace
    from app.services import analytics

    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return
    try:
        analytics.capture(
            "call_transcribed",
            workspace_id=str(workspace_id),
            rep_id=str(rep_id),
            plan=ws.plan,
            consent_attested=bool(ws.consent_attested),
            call_id=str(call_id),
            transcription_ms=transcription_ms,
            provider=_TRANSCRIPTION_PROVIDER,
        )
    except Exception:
        logger.exception("Failed to emit 'call_transcribed' for call %s", call_id)


def _emit_call_processing_failed(
    db,
    *,
    workspace_id: uuid.UUID | None,
    rep_id: uuid.UUID | None,
    call_id: uuid.UUID,
    stage: str,
    reason: str,
) -> None:
    """Best-effort `call_processing_failed` capture. Never raises."""
    if workspace_id is None:
        return
    from app.models.workspace import Workspace
    from app.services import analytics

    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return
    try:
        analytics.capture(
            "call_processing_failed",
            workspace_id=str(workspace_id),
            rep_id=str(rep_id) if rep_id else str(workspace_id),
            plan=ws.plan,
            consent_attested=bool(ws.consent_attested),
            call_id=str(call_id),
            stage=stage,
            reason=reason,
        )
    except Exception:
        logger.exception(
            "Failed to emit 'call_processing_failed' for call %s", call_id
        )


def _emit_call_refused(
    db,
    *,
    workspace_id: uuid.UUID | None,
    rep_id: uuid.UUID | None,
    call_id: uuid.UUID,
    reason: str,
    classified_call_type: str,
) -> None:
    """Best-effort `call_refused` capture (NUM-844 L0 verdict). Never raises."""
    if workspace_id is None:
        return
    from app.models.workspace import Workspace
    from app.services import analytics

    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return
    try:
        analytics.capture(
            "call_refused",
            workspace_id=str(workspace_id),
            rep_id=str(rep_id) if rep_id else str(workspace_id),
            plan=ws.plan,
            consent_attested=bool(ws.consent_attested),
            call_id=str(call_id),
            reason=reason,
            classified_call_type=classified_call_type,
        )
    except Exception:
        logger.exception("Failed to emit 'call_refused' for call %s", call_id)


def _detect_constrained_language(audio) -> tuple[str, float]:
    """Detect the spoken language, constrained to ``SUPPORTED_LANGUAGES``.

    Runs inside the worker (uses the module-level ``_model``). faster-whisper's
    ``detect_language`` returns a probability distribution over ALL languages;
    we sample it on up to ``_LANG_MAX_WINDOWS`` windows spread across the
    recording, sum the mass that lands on each supported language, and return
    the argmax plus its mean absolute probability across the windows sampled.

    Returning an *absolute* probability (the chosen language's share of the
    model's full distribution, NOT renormalised within the three) is
    deliberate: when the true language is unsupported (e.g. Spanish), the mass
    on en/de/nl is all low, so the chosen language carries a low confidence and
    the caller can surface "not sure, change?" instead of emitting confident
    gibberish (NUM-1159 point 4).
    """
    total = len(audio)
    if total <= _LANG_WINDOW_SAMPLES:
        offsets = [0]
    else:
        # Evenly spaced starts from 0 to the last full-window offset, so the
        # windows span the whole recording (opening, middle, tail).
        last_start = total - _LANG_WINDOW_SAMPLES
        n = _LANG_MAX_WINDOWS
        offsets = [int(last_start * i / (n - 1)) for i in range(n)]

    scores = {lang: 0.0 for lang in SUPPORTED_LANGUAGES}
    windows_used = 0
    for off in offsets:
        window = audio[off:off + _LANG_WINDOW_SAMPLES]
        if len(window) < _LANG_SR:  # <1s of tail — nothing to detect on
            continue
        _lang, _prob, all_probs = _model.detect_language(audio=window)
        probs = dict(all_probs)
        windows_used += 1
        for lang in SUPPORTED_LANGUAGES:
            scores[lang] += probs.get(lang, 0.0)

    if windows_used == 0:
        # Degenerate (all windows sub-second): fall back to the first supported
        # language rather than raising — the transcribe pass still runs pinned.
        return SUPPORTED_LANGUAGES[0], 0.0

    best = max(SUPPORTED_LANGUAGES, key=lambda lang: scores[lang])
    confidence = scores[best] / windows_used
    return best, min(1.0, max(0.0, confidence))


def _run_transcription(
    recording_key: str,
    language: str | None = None,
) -> tuple[str, list[dict], str, float, float, float]:
    """Sync worker: download from MinIO, run Whisper, return
    (full_text, segments, language_detected, language_confidence,
    asr_mean_confidence, asr_min_confidence).

    Runs inside the spawned worker process. Stage logs surface "where did it
    hang" the next time the worker stalls (NUM-725).

    NUM-845: language is now auto-detected (no hardcoded "de"). Per-segment
    ASR confidence is derived from exp(avg_logprob) and stored on each segment
    so the V3 L0 trust gate can refuse low-quality calls before scoring them.

    NUM-1160: ``language`` is the manual override escape hatch for the meeting
    re-run path — when a user re-runs a mis-detected meeting "as Dutch", we skip
    detection and pin Whisper to that ISO code. When it is set, the returned
    ``language_detected`` echoes the forced code and ``language_confidence`` is
    1.0 (we asserted it, we did not detect it).

    NUM-1159: when ``language`` is ``None`` we no longer let Whisper auto-detect
    over all ~99 languages — that is how a Dutch call got mis-read as Spanish.
    Instead we detect *constrained to* ``SUPPORTED_LANGUAGES`` (en/de/nl) and
    pin the transcribe pass to the winner, so the output can never be a language
    we do not target. ``language_confidence`` is the constrained detector's
    absolute probability (low when the true language is outside the set).
    """
    minio = _get_minio()
    t0 = time.monotonic()
    with tempfile.NamedTemporaryFile(suffix=".audio", delete=True) as tmp:
        minio.fget_object("call-recordings", recording_key, tmp.name)
        t1 = time.monotonic()
        logger.info(
            "transcribe:minio_download_done key=%s download_ms=%d lang_forced=%s",
            recording_key, int((t1 - t0) * 1000), language or "-",
        )
        # Decode once (16 kHz mono) so constrained detection and the transcribe
        # pass share one audio buffer instead of decoding the file twice.
        from faster_whisper.audio import decode_audio

        audio = decode_audio(tmp.name, sampling_rate=_LANG_SR)

        # NUM-1160 forced override wins and skips detection entirely. Otherwise
        # NUM-1159: constrain auto-detection to en/de/nl and pin the winner.
        if language:
            effective_language = language
            detected_confidence = None  # asserted → transcribe reports 1.0
        else:
            effective_language, detected_confidence = _detect_constrained_language(
                audio
            )
            logger.info(
                "transcribe:lang_constrained key=%s picked=%s conf=%.2f",
                recording_key, effective_language, detected_confidence,
            )

        # An explicit `language=` pins Whisper and skips its internal detection,
        # so `info.language_probability` comes back 1.0 — we report the
        # constrained detector's confidence (or 1.0 for a forced override).
        segments_iter, info = _model.transcribe(
            audio, beam_size=5, language=effective_language
        )
        segments: list[dict] = []
        texts: list[str] = []
        for seg in segments_iter:
            # exp(avg_logprob) maps log-probabilities to [0, 1]. Good audio
            # typically lands 0.74–0.90; garbled segments drop to 0.10–0.25.
            confidence = min(1.0, max(0.0, math.exp(seg.avg_logprob)))
            segments.append({
                "start": round(seg.start, 2),
                "end": round(seg.end, 2),
                "text": seg.text.strip(),
                "asr_confidence": round(confidence, 4),
            })
            texts.append(seg.text.strip())
        # For the constrained auto path `info.language_probability` is 1.0 (we
        # pinned the language), so report the detector's confidence instead.
        reported_confidence = (
            detected_confidence
            if detected_confidence is not None
            else info.language_probability
        )
        t2 = time.monotonic()
        logger.info(
            "transcribe:whisper_done key=%s lang=%s lang_p=%.2f segments=%d transcribe_ms=%d",
            recording_key, info.language, reported_confidence,
            len(segments), int((t2 - t1) * 1000),
        )
    if segments:
        confs = [s["asr_confidence"] for s in segments]
        asr_mean = round(sum(confs) / len(confs), 4)
        asr_min = round(min(confs), 4)
    else:
        asr_mean = 1.0
        asr_min = 1.0
    return (
        " ".join(texts),
        segments,
        info.language,
        round(reported_confidence, 4),
        asr_mean,
        asr_min,
    )


def _probe_audio_duration(recording_key: str) -> float | None:
    """Best-effort audio duration (seconds) of a stored recording.

    NUM-1551: the wall-clock budget scales with the ACTUAL file, not the
    client-reported `duration_seconds` (which can be absent or wrong — the
    NUM-1158 headerless-webm class). Downloads the object and reads the
    container header via PyAV (already a faster-whisper dependency); a
    MediaRecorder webm without a duration header falls back to a full 16 kHz
    mono decode and counts samples — still far cheaper than transcription.
    Returns None only when the duration cannot be determined at all (missing
    object, corrupt audio); the caller then grants the ceiling rather than
    re-tightening against a guessed value.
    """
    try:
        minio = _get_minio()
        with tempfile.NamedTemporaryFile(suffix=".audio", delete=True) as tmp:
            minio.fget_object("call-recordings", recording_key, tmp.name)
            try:
                import av

                with av.open(tmp.name) as container:
                    if container.duration:
                        return float(container.duration * av.time_base)
            except Exception:
                logger.info(
                    "transcribe:probe header duration unavailable key=%s; "
                    "falling back to full decode",
                    recording_key,
                )
            from faster_whisper.audio import decode_audio

            audio = decode_audio(tmp.name, sampling_rate=_LANG_SR)
            return len(audio) / _LANG_SR
    except Exception:
        logger.exception("transcribe:probe_failed key=%s", recording_key)
        return None


def _timeout_for_duration(duration_s: float | None) -> tuple[int, bool]:
    """Wall-clock budget for a recording: ``(timeout_seconds, capped)``.

    ``max(floor, ceil(3x duration))``, hard-capped by the config ceiling.
    ``capped`` is True when the scaled budget wanted MORE than the ceiling
    allows — i.e. the recording is longer than current hardware can process
    inside the cap, and a re-run will deterministically time out again.
    Unknown duration gets the full ceiling: a corrupt/unreadable file fails
    fast in the worker anyway, while a readable-but-unprobeable long one must
    not be re-killed by the floor (the exact NUM-1551 incident shape).
    """
    floor = settings.transcription_timeout_seconds
    ceiling = max(settings.transcription_timeout_ceiling_seconds, floor)
    if duration_s is None:
        return ceiling, False
    scaled = max(floor, math.ceil(duration_s * _TIMEOUT_SCALE))
    return min(scaled, ceiling), scaled > ceiling


async def _run_in_worker(
    recording_key: str,
    language: str | None = None,
) -> tuple[str, list[dict], str, float, float, float]:
    """Submit transcription to the worker pool with a wall-clock timeout.

    On timeout: kill the pool, respawn a fresh one, and raise
    ``TranscriptionTimeout`` so the caller's except block marks the call as
    `error` with a legible reason. Without the respawn, a hung worker (or a
    slow run that the user gives up on) would leave the single-worker pool
    poisoned and block every subsequent upload — that's the NUM-725 stall.

    NUM-1551: the timeout is duration-scaled (see `_timeout_for_duration`);
    the flat env value is only the floor. The pool kill + replacement warmup
    run off the event loop — the old inline `.result(timeout=600)` froze the
    whole API for the duration of a model load on every timeout.

    NUM-1160: ``language`` is forwarded to the worker to pin Whisper to a
    forced ISO code (the meeting re-run "as Dutch" escape hatch). ``None``
    keeps auto-detection for every existing caller.
    """
    global _executor
    if _executor is None or _executor_lock is None:
        raise RuntimeError("Transcription worker pool is not initialized")

    duration_s = await asyncio.to_thread(_probe_audio_duration, recording_key)
    timeout_s, capped = _timeout_for_duration(duration_s)
    logger.info(
        "transcribe:budget key=%s duration_s=%s timeout_s=%d capped=%s",
        recording_key,
        f"{duration_s:.0f}" if duration_s is not None else "unknown",
        timeout_s, capped,
    )

    loop = asyncio.get_running_loop()
    fut = loop.run_in_executor(
        _executor, _run_transcription, recording_key, language
    )
    try:
        return await asyncio.wait_for(fut, timeout=timeout_s)
    except asyncio.TimeoutError:
        logger.error(
            "transcribe:timeout key=%s timeout_s=%d duration_s=%s capped=%s "
            "— killing worker pool",
            recording_key, timeout_s,
            f"{duration_s:.0f}" if duration_s is not None else "unknown",
            capped,
        )
        async with _executor_lock:
            old = _executor
            replacement = _executor = _build_executor()
        await asyncio.to_thread(_terminate_pool, old)
        # NUM-1565: warm the replacement OFF the failure path. Blocking here
        # put a multi-GB model load between the timeout and the caller's
        # `status="error"` write; when memory pressure killed the container
        # during that load, the row never left `transcribing`.
        _spawn_warmup(replacement)
        raise TranscriptionTimeout(
            duration_s=duration_s, timeout_s=timeout_s, capped=capped
        ) from None


async def transcribe_call(call_id: uuid.UUID) -> None:
    """Background task: download recording, transcribe, persist, then trigger coaching.

    NUM-1565: the whole pipeline runs inside the shared ``pipeline_slot`` —
    one CPU-bound pipeline at a time on this box, and the NUM-1551 budget
    clock only starts once the slot is held. While queued, the task holds no
    DB session and no memory.
    """
    async with pipeline_slot():
        await _transcribe_call_unlocked(call_id)


async def _transcribe_call_unlocked(call_id: uuid.UUID) -> None:
    """The pipeline body; caller holds the NUM-1565 slot.

    Runs unscoped: this is a system task with no actor and no workspace
    context — `call_id` is the only handle, and every query/update inside
    is keyed off it. The workspace_id scope guard (NUM-396) would otherwise
    reject the initial Call lookup and the call would never advance past
    `transcribing` — the actual NUM-725 stall the original ticket pinned
    on MinIO/Whisper turned out to be this guard firing on every
    transcription attempt.
    """
    from app.models.call import Call
    from app.models.transcript import Transcript

    with SessionLocal() as db, with_unscoped():
        call = db.query(Call).filter(Call.id == call_id).first()
        if call is None:
            logger.error("transcribe_call: call %s not found", call_id)
            return
        if not call.recording_url:
            logger.error("transcribe_call: call %s has no recording_url", call_id)
            call.status = "error"
            db.commit()
            return

        workspace_id = call.workspace_id
        rep_id = call.rep_id
        try:
            started_at = time.monotonic()
            logger.info(
                "transcribe:start call_id=%s key=%s", call_id, call.recording_url,
            )
            (
                full_text,
                segments,
                language_detected,
                language_confidence,
                asr_mean_confidence,
                asr_min_confidence,
            ) = await _run_in_worker(call.recording_url)
            transcription_ms = int((time.monotonic() - started_at) * 1000)
            logger.info(
                "transcribe:done call_id=%s lang=%s asr_mean=%.3f transcription_ms=%d",
                call_id, language_detected, asr_mean_confidence, transcription_ms,
            )

            transcript = Transcript(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                call_id=call_id,
                language=language_detected,
                language_confidence=language_confidence,
                full_text=full_text,
                segments=segments,
                asr_mean_confidence=asr_mean_confidence,
                asr_min_confidence=asr_min_confidence,
            )
            db.add(transcript)
            call.transcript = full_text
            call.status = "analyzing"
            db.commit()

            # NUM-711: emit `call_transcribed` once the transcript row is
            # committed. `transcription_ms` is monotonic-clock duration of
            # the run_in_executor call only (not MinIO download or commit)
            # so the metric stays an honest measure of model latency.
            _emit_call_transcribed(
                db,
                workspace_id=workspace_id,
                rep_id=rep_id,
                call_id=call_id,
                transcription_ms=transcription_ms,
            )

            # NUM-844: V3 L0 trust gates. Diarization is best-effort here —
            # speaker labels feed the no-show gate, which fails open when
            # they are unavailable (a gate refuses only on positive
            # evidence, never because a signal is missing).
            from sqlalchemy.orm.attributes import flag_modified

            from app.services.coaching_v2 import diarization
            from app.services.trust_gates import run_trust_gates

            try:
                diarized = diarization.diarize_segments(
                    call.recording_url, list(transcript.segments)
                )
                transcript.segments = diarized
                flag_modified(transcript, "segments")
            except Exception:
                logger.exception(
                    "trust_gates: diarization unavailable for call %s; "
                    "no-show gate will fail open",
                    call_id,
                )

            gate = run_trust_gates(
                list(transcript.segments),
                duration_seconds=call.duration_seconds,
                language=transcript.language,
                asr_mean_confidence=transcript.asr_mean_confidence,
            )
            call.classified_call_type = gate.call_type
            call.call_type_confidence = gate.call_type_confidence
            call.scorability_verdict = gate.verdict
            call.scorability_reason = gate.reason
            # NUM-862 (D6): persist the gate-input dict so the refusal
            # card shows what the gate actually saw. Fail-open
            # substitutions stay in; `gates_skipped` names the signals
            # that were absent so the UI can mark substituted values.
            call.trust_gate_metadata = {
                **gate.metadata,
                "gates_skipped": list(gate.gates_skipped),
            }
            if gate.verdict == "cannot_assess":
                # Refusal is a terminal, successful outcome: the call is
                # done, carries a structured verdict, and never reaches a
                # scoring layer. Quota is not consumed — no coaching value
                # was delivered.
                call.status = "done"
            db.commit()
            logger.info(
                "trust_gates: call=%s type=%s conf=%.2f verdict=%s reason=%s skipped=%s",
                call_id, gate.call_type, gate.call_type_confidence,
                gate.verdict, gate.reason, list(gate.gates_skipped),
            )
            if gate.verdict == "cannot_assess":
                _emit_call_refused(
                    db,
                    workspace_id=workspace_id,
                    rep_id=rep_id,
                    call_id=call_id,
                    reason=gate.reason or "unknown",
                    classified_call_type=gate.call_type,
                )
                return

        except Exception as exc:
            logger.exception("Transcription failed for call %s", call_id)
            db.rollback()
            call = db.query(Call).filter(Call.id == call_id).first()
            if call:
                call.status = "error"
                db.commit()
            # NUM-711: fire `call_processing_failed` from the same session
            # so the workspace + rep look-up succeeds even if the row was
            # rolled back above (the re-fetch re-attaches the Call object).
            _emit_call_processing_failed(
                db,
                workspace_id=workspace_id,
                rep_id=rep_id,
                call_id=call_id,
                stage="transcription",
                reason=type(exc).__name__,
            )
            return

    # Fire coaching analysis in a fresh session (current session is closed).
    # Same with_unscoped reasoning as the transcription block above: coaching
    # is keyed off call_id with no actor/workspace context.
    try:
        from app.services.coaching import analyze_call

        with SessionLocal() as db, with_unscoped():
            await analyze_call(call_id, db)

            # NUM-864: V3 shadow pipeline, flag-gated (COACHING_SHADOW_MODE,
            # default off) until the NUM-863 cutover flips v2 primary. Runs
            # after v1 has committed so the shadow artifacts merge onto the
            # v1-authored coaching_results row. Isolated: a shadow failure
            # must never mark the call errored or disturb v1 output.
            if settings.coaching_shadow_mode:
                try:
                    from app.services.coaching_v2 import run_v2_shadow

                    await run_v2_shadow(call_id)
                except Exception:
                    logger.exception(
                        "v2 shadow run failed for call %s (v1 output unaffected)",
                        call_id,
                    )
    except Exception:
        logger.exception("Coaching analysis failed for call %s (post-transcription)", call_id)
