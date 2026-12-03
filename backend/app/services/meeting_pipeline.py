"""Meeting-assistant orchestration (NUM-1064).

Chains the three reused engines into the upload -> transcript -> neutral
speakers -> summary flow for an uploaded meeting recording:

  1. Whisper transcription (`services/transcription._run_in_worker`,
     auto-detected language) — the SAME worker pool the sales-call path uses,
     so a meeting and a call queue behind one another on the shared CPU box.
  2. Diarization with `neutral_speakers=True` (`coaching_v2/diarization`) —
     `Speaker 1..N`, never rep/prospect (an upload has no roster).
  3. `services/meeting_summary.summarize_meeting` on the sovereign Hetzner LLM
     (Gemma 3 4B, NUM-1068) — grounded + injection-filtered.

This is deliberately a thin orchestrator that mirrors `transcribe_call`: it
runs as a background task, keyed only off `meeting_id`, inside
`with_unscoped()` (a system task has no workspace scope, and the NUM-396
scope guard would otherwise reject the initial `Meeting` lookup — the exact
NUM-725 stall class). Everything the meeting view needs is persisted inline
on the `meetings` row (diarized `segments` + grounded `summary`).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.scope import with_unscoped
from app.services import lifecycle_events, meeting_chunker

logger = logging.getLogger(__name__)

# NUM-1551: legible terminal reasons when the transcription wall-clock budget
# fires. Stored verbatim in `error_reason` (the meeting view renders it), and
# matched by the meetings API to expose `error_kind` so the view can hide the
# re-run button when a re-run would deterministically hit the same wall.
# No em-dashes: this is shipped copy.
TIMEOUT_CAPACITY_MESSAGE = (
    "This recording is longer than we can currently process. Re-running now "
    "would hit the same limit; we are working on longer-recording capacity."
)
TIMEOUT_STALL_MESSAGE = (
    "Transcription stalled and was stopped to keep the queue moving. "
    "Re-running the analysis usually succeeds."
)

# NUM-1182: process-lifetime count of diarization fall-opens. A single failure
# is a per-meeting hiccup; a climbing counter means a systemic cause (e.g.
# HUGGINGFACE_TOKEN missing from the container env, which silently degrades
# EVERY meeting to single-speaker) and should page someone via log monitoring.
_diarize_fall_open_count = 0


async def process_meeting(
    meeting_id: uuid.UUID, force_language: str | None = None
) -> None:
    """Background task: transcribe, diarize into neutral speakers, summarize.

    NUM-1565: the whole pipeline runs inside ``transcription.pipeline_slot``
    (one CPU-bound pipeline at a time on this box). The slot is acquired
    BEFORE the DB session opens, so a queued backlog (e.g. 19 restart-swept
    meetings) waits holding nothing, and the NUM-1551 wall-clock budget only
    starts once the job actually runs. It also stops one meeting's pyannote
    stage from overlapping another's Whisper stage — that overlap OOM'd the
    3.8 GB box and produced the stuck-forever `transcribing` class.
    """
    from app.services.transcription import pipeline_slot

    async with pipeline_slot():
        await _process_meeting_unlocked(meeting_id, force_language)


async def _process_meeting_unlocked(
    meeting_id: uuid.UUID, force_language: str | None = None
) -> None:
    """The pipeline body; caller holds the NUM-1565 slot.

    Advances the meeting through `transcribing` -> `summarizing` -> `done`,
    persisting the diarized transcript before the summary so a summary-stage
    failure still leaves a readable transcript on the row. Any exception marks
    the meeting `error` with a short reason for the view; we never fall back to
    a non-sovereign LLM (that gate lives in `summarize_meeting`).

    NUM-1160: ``force_language`` is the manual re-run escape hatch. On the first
    upload it is ``None`` (auto-detect). When a user re-runs a mis-detected
    meeting "as Dutch", the ISO code is threaded to Whisper so detection is
    skipped and the whole transcript+summary is regenerated in that language,
    replacing the prior outputs on the same row (idempotent re-processing of the
    retained ``recording_key`` — nothing is re-uploaded).
    """
    from app.models.meeting import Meeting
    from app.services import meeting_doer, meeting_silence, meeting_summary
    from app.services.coaching_v2 import diarization
    from app.services.transcription import TranscriptionTimeout, _run_in_worker

    with SessionLocal() as db, with_unscoped():
        meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
        if meeting is None:
            logger.error("process_meeting: meeting %s not found", meeting_id)
            return
        if not meeting.recording_key:
            logger.error(
                "process_meeting: meeting %s has no recording_key", meeting_id
            )
            meeting.status = "error"
            meeting.error_reason = "no recording"
            db.commit()
            return

        # NUM-1740: lifecycle activation event — the workspace's first
        # recording reached the pipeline. Idempotent CAS stamp inside, so
        # re-runs (NUM-1160) and concurrent uploads can't dupe it; best-effort,
        # never raises into the pipeline.
        lifecycle_events.record_first_meeting_recorded(
            db, meeting.workspace_id, meeting.uploaded_by_user_id
        )

        recording_key = meeting.recording_key
        # NUM-1329: which phase we're in, tagged onto the Sentry event so a
        # pipeline failure is grouped by stage (transcribe vs. summarize) — the
        # meetings row only keeps a flat `status`, so this is the only place the
        # failing stage survives.
        stage = "transcribe"
        try:
            meeting.status = "transcribing"
            # NUM-1160: a re-run of a previously `error`/`no_speech` meeting must
            # not carry the stale reason forward if this pass succeeds. The prior
            # `segments`/`summary` are deliberately left untouched here so the
            # view keeps showing the old result until the new one overwrites it.
            meeting.error_reason = None
            db.commit()

            started_at = time.monotonic()
            logger.info(
                "meeting:transcribe:start meeting_id=%s key=%s force_lang=%s",
                meeting_id, recording_key, force_language or "-",
            )
            (
                _full_text,
                segments,
                language_detected,
                language_confidence,
                _asr_mean,
                _asr_min,
            ) = await _run_in_worker(recording_key, force_language)
            logger.info(
                "meeting:transcribe:done meeting_id=%s lang=%s segments=%d ms=%d",
                meeting_id, language_detected, len(segments),
                int((time.monotonic() - started_at) * 1000),
            )

            # NUM-1157: silence-hallucination guard. On silent / near-silent /
            # wrong-source audio Whisper does not return an empty transcript —
            # it emits phantom phrases ("Thank you.", "Thanks for watching.").
            # Summarising those fabricates a meeting that never happened. Detect
            # the artefact and stop here: persist the raw (un-diarized) segments
            # so the user can SEE what was captured, mark the meeting
            # `no_speech` with an honest message, and never call the summary LLM.
            verdict = meeting_silence.detect_no_speech(
                list(segments), duration_seconds=meeting.duration_seconds
            )
            if verdict.is_silent:
                logger.warning(
                    "meeting:no_speech meeting_id=%s reason=%s segments=%d "
                    "duration_s=%s — skipping summary",
                    meeting_id, verdict.reason, len(segments),
                    meeting.duration_seconds,
                )
                meeting.segments = list(segments)
                # Diarization never ran on these speakerless raw segments, so a
                # stale degraded flag from a prior pass must not stick to them.
                meeting.diarization_degraded = False
                meeting.language_detected = language_detected
                meeting.language_confidence = language_confidence
                meeting.status = "no_speech"
                meeting.error_reason = verdict.message
                meeting.processed_at = _now()
                db.commit()
                return

            # NUM-1184: per-segment artifact scrub. When artefacts are
            # interleaved with real speech (music/silence stretches transcribed
            # as `***` runs or repeated "Ja." walls) the meeting-level gate
            # above correctly does NOT fire — so drop star-only segments and
            # collapse hallucination loops here, before the transcript is
            # stored, diarized, or fed to the summary LLM. Isolated legitimate
            # fillers ("Ja." as a real answer) are never dropped.
            segments, scrubbed = meeting_silence.scrub_artifact_segments(
                list(segments)
            )
            if scrubbed:
                logger.info(
                    "meeting:scrub meeting_id=%s dropped=%d kept=%d",
                    meeting_id, scrubbed, len(segments),
                )
            if not segments:
                # Belt-and-braces: everything was artefact after all — land in
                # the same honest terminal state the gate produces.
                meeting.status = "no_speech"
                meeting.error_reason = meeting_silence.NO_SPEECH_MESSAGE
                meeting.language_detected = language_detected
                meeting.language_confidence = language_confidence
                meeting.processed_at = _now()
                db.commit()
                return

            # Neutral Speaker 1..N labels. Diarization is best-effort: if the
            # engine is unavailable (pyannote not configured) we fall open to a
            # single speaker so the summary can still run, rather than failing
            # the whole meeting on a missing separation signal.
            try:
                # NUM-1535: diarization is a synchronous, CPU-bound call
                # (pyannote inference). Running it directly on the event loop
                # blocks every concurrent HTTP handler on the single uvicorn
                # worker — a burst of meetings hitting this stage was starving
                # the poll path into 5xx. Offload to a worker thread (torch
                # releases the GIL during native inference) so GET/health stay
                # responsive while a meeting diarizes.
                diarized = await asyncio.to_thread(
                    diarization.diarize_segments,
                    recording_key,
                    list(segments),
                    neutral_speakers=True,
                )
                # NUM-1193: written every pass so a successful re-run clears a
                # previously-degraded row (and vice versa) along with `segments`.
                diarization_degraded = False
            except Exception:
                global _diarize_fall_open_count
                _diarize_fall_open_count += 1
                diarization_degraded = True
                logger.warning(
                    "meeting:diarize:fall_open meeting_id=%s "
                    "fall_open_count=%d — labelling all segments Speaker 1 "
                    "(NUM-1182: if this counter climbs across meetings, check "
                    "HUGGINGFACE_TOKEN in the api container env)",
                    meeting_id,
                    _diarize_fall_open_count,
                    exc_info=True,
                )
                diarized = [
                    {**seg, "speaker": "Speaker 1"} for seg in segments
                ]

            meeting.segments = diarized
            meeting.diarization_degraded = diarization_degraded
            meeting.language_detected = language_detected
            meeting.language_confidence = language_confidence
            meeting.status = "summarizing"
            stage = "summarize"
            db.commit()

            logger.info(
                "meeting:summarize:start meeting_id=%s lang=%s",
                meeting_id, language_detected,
            )
            summary = await meeting_summary.summarize_meeting(
                diarized, language=language_detected
            )

            meeting.summary = summary
            meeting.status = "done"
            meeting.processed_at = _now()
            db.commit()
            logger.info(
                "meeting:done meeting_id=%s action_items=%d decisions=%d",
                meeting_id,
                len(summary.get("action_items", [])),
                len(summary.get("decisions", [])),
            )

            # NUM-1740: lifecycle activation event — the workspace's first
            # summarized meeting. Strictly after the `done` commit so the
            # "book 15 min with Ron" trigger can never fire for a meeting
            # that failed to persist. Idempotent + best-effort inside.
            lifecycle_events.record_first_meeting_summarized(
                db, meeting.workspace_id, meeting.uploaded_by_user_id
            )

            # NUM-1378: index the finished meeting into the Chat retrieval
            # corpus (chunk + bge-m3 embed). Best-effort and STRICTLY after the
            # `done` commit above — a chunk/embed failure (embeddings server
            # down, pgvector-less image) must never flip a genuinely-done
            # meeting to `error`; it just leaves the meeting un-searchable until
            # the backfill re-runs. Sync embed_texts is blocking httpx, so run
            # off the event loop.
            try:
                await asyncio.to_thread(
                    meeting_chunker.chunk_and_embed_meeting,
                    db,
                    workspace_id=meeting.workspace_id,
                    meeting_id=meeting.id,
                    segments=meeting.segments,
                    speaker_names=meeting.speaker_names,
                )
            except Exception:
                logger.warning(
                    "meeting:chunk_embed failed meeting_id=%s (left unindexed)",
                    meeting_id,
                    exc_info=True,
                )

            # NUM-1443: Doer v1 — materialise first-class action_item / decision
            # objects from the transcript. Gated behind DOER_EXTRACTION_ENABLED
            # (default OFF until the eval is green) and STRICTLY after the `done`
            # commit: like chunk/embed above, a failed extraction (model down,
            # timeout) must never flip a genuinely-done meeting to `error` — it
            # just leaves the meeting without Doer objects until a re-run. Runs on
            # the neutral diarized segments; the summary is already persisted.
            if settings.doer_extraction_enabled:
                # NUM-1443 instrumentation (NUM-600 taxonomy): `actions_extracted`
                # is the Doer conversion event, `action_extraction_failed` mirrors
                # `call_processing_failed`. Counts/ids/timings only — never
                # transcript text or quote bodies. Consent-gated like every
                # server-side event; rep = the recorder when known.
                from app.models.workspace import Workspace
                from app.services import analytics

                ws = (
                    db.query(Workspace)
                    .filter(Workspace.id == meeting.workspace_id)
                    .first()
                )

                def _emit_doer_event(event: str, **props) -> None:
                    # Best-effort like every pipeline side-channel: an analytics
                    # hiccup must never affect the meeting row.
                    try:
                        analytics.capture(
                            event,
                            workspace_id=str(meeting.workspace_id),
                            rep_id=str(
                                meeting.uploaded_by_user_id
                                or meeting.workspace_id
                            ),
                            plan=getattr(ws, "plan", None),
                            consent_attested=bool(
                                getattr(ws, "consent_attested", False)
                            ),
                            meeting_id=str(meeting.id),
                            **props,
                        )
                    except Exception:
                        logger.exception(
                            "meeting:doer failed to emit %r for %s",
                            event, meeting_id,
                        )

                try:
                    doer_started = time.monotonic()
                    extracted = await meeting_doer.extract_doer_objects(
                        meeting.segments, language=meeting.language_detected
                    )
                    n_actions, n_decisions = meeting_doer.persist_for_meeting(
                        db,
                        workspace_id=meeting.workspace_id,
                        meeting_id=meeting.id,
                        extracted=extracted,
                    )
                    db.commit()
                    logger.info(
                        "meeting:doer meeting_id=%s action_items=%d decisions=%d",
                        meeting_id, n_actions, n_decisions,
                    )
                    _emit_doer_event(
                        "actions_extracted",
                        action_item_count=n_actions,
                        decision_count=n_decisions,
                        # Sovereign single-client path (MEETING_LLM_*): no
                        # US-processor fallback exists, so this is always the
                        # configured model and fallback_used is always False.
                        model_used=settings.meeting_llm_model,
                        fallback_used=False,
                        extraction_ms=int(
                            (time.monotonic() - doer_started) * 1000
                        ),
                    )
                except Exception as doer_exc:
                    # Roll back only the Doer write; the meeting stays `done`.
                    db.rollback()
                    logger.warning(
                        "meeting:doer extraction failed meeting_id=%s "
                        "(no Doer objects; meeting stays done)",
                        meeting_id,
                        exc_info=True,
                    )
                    _emit_doer_event(
                        "action_extraction_failed",
                        reason=type(doer_exc).__name__,
                    )
        except Exception as exc:
            logger.exception("process_meeting: meeting %s failed", meeting_id)
            # NUM-1329: surface the failure to Sentry so we see a tester's broken
            # meeting before they report it. This exception is otherwise swallowed
            # into `status="error"` and never leaves the process — the pipeline
            # runs as a fire-and-forget BackgroundTask with no caller to bubble to,
            # so without an explicit capture Sentry never learns of it. Tagged by
            # `stage` (transcribe/summarize) and `meeting_id`; best-effort, a
            # Sentry hiccup must not mask the real error state on the row.
            try:
                import sentry_sdk

                sentry_sdk.capture_exception(
                    exc,
                    tags={
                        "component": "meeting_pipeline",
                        "stage": stage,
                        "meeting_id": str(meeting_id),
                    },
                )
            except Exception:
                logger.warning("process_meeting: sentry capture failed", exc_info=True)
            # Re-fetch is unnecessary — the same session/row is live. Truncate
            # the reason so a giant traceback string can't blow the VARCHAR.
            meeting.status = "error"
            if isinstance(exc, TranscriptionTimeout):
                # NUM-1551: a timeout is not a generic runtime error. `capped`
                # means the recording needs more than the config ceiling allows
                # (re-run pointless, UI hides the button via `error_kind`);
                # otherwise the worker stalled inside a budget it should have
                # met (the NUM-725 hang class) and a re-run is worth offering.
                meeting.error_reason = (
                    TIMEOUT_CAPACITY_MESSAGE if exc.capped else TIMEOUT_STALL_MESSAGE
                )
            else:
                meeting.error_reason = str(exc)[:500] or exc.__class__.__name__
            db.commit()


def _now():
    """`datetime.utcnow()` behind a helper so tests can monkeypatch it and the
    orchestrator body stays free of import-time clock calls."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)
