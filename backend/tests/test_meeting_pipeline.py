"""Tests for the meeting-assistant orchestrator (NUM-1064).

`process_meeting` chains three reused engines (Whisper transcription, neutral
diarization, sovereign summarize_meeting). These tests exercise the
orchestration contract — status transitions, the diarization fail-open to a
single speaker, and the error path — with all three engines and the DB session
faked, so the suite needs no Postgres, no Whisper model, and no sovereign LLM.
"""

from __future__ import annotations

import uuid

import pytest

from app.models.meeting import Meeting
from app.services import meeting_pipeline


class _FakeSession:
    """Minimal stand-in for a SQLAlchemy session that always resolves the
    single seeded meeting and counts commits."""

    def __init__(self, meeting: Meeting | None):
        self._meeting = meeting
        self.commits = 0

    # context-manager protocol (`with SessionLocal() as db:`)
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def query(self, _model):
        return self

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._meeting

    def commit(self):
        self.commits += 1


def _install(monkeypatch, meeting, *, transcript_segments, diarize, summarize):
    """Wire fakes for SessionLocal + the three engines process_meeting pulls in
    via local imports at call time."""
    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)

    async def _fake_worker(_key, _language=None):
        # (_full_text, segments, language, language_confidence, mean, min).
        # NUM-1160: echo a forced language so a forced re-run reflects the
        # override on the row, mirroring faster-whisper (language= pins info.language).
        return ("full text", transcript_segments, _language or "nl", 0.98, 0.9, 0.8)

    import app.services.transcription as transcription
    import app.services.coaching_v2.diarization as diarization_mod
    import app.services.meeting_summary as meeting_summary

    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)
    monkeypatch.setattr(diarization_mod, "diarize_segments", diarize)
    monkeypatch.setattr(meeting_summary, "summarize_meeting", summarize)
    return session


def _meeting() -> Meeting:
    return Meeting(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        recording_key="meetings/abc.m4a",
        status="transcribing",
    )


@pytest.mark.asyncio
async def test_happy_path_persists_diarized_transcript_and_summary(monkeypatch):
    meeting = _meeting()
    raw_segments = [
        {"start": 0.0, "end": 4.0, "text": "Hallo allemaal."},
        {"start": 4.0, "end": 9.0, "text": "We ronden de roadmap af."},
    ]
    diarized = [
        {**raw_segments[0], "speaker": "Speaker 1"},
        {**raw_segments[1], "speaker": "Speaker 2"},
    ]

    def _diarize(key, segments, *, neutral_speakers):
        assert neutral_speakers is True  # meeting path must ask for neutral labels
        return diarized

    async def _summarize(segments, *, language):
        assert language == "nl"
        assert segments == diarized  # summary runs on the diarized transcript
        return {
            "summary": "De roadmap wordt afgerond.",
            "key_topics": ["roadmap"],
            "action_items": [],
            "decisions": [],
            "dropped_ungrounded": {"action_items": 0, "decisions": 0},
        }

    _install(
        monkeypatch, meeting,
        transcript_segments=raw_segments, diarize=_diarize, summarize=_summarize,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "done"
    assert meeting.language_detected == "nl"
    assert meeting.segments == diarized
    assert meeting.summary["summary"] == "De roadmap wordt afgerond."
    assert meeting.processed_at is not None
    assert meeting.error_reason is None


@pytest.mark.asyncio
async def test_diarization_failure_falls_open_to_single_speaker(monkeypatch):
    meeting = _meeting()
    raw_segments = [
        {"start": 0.0, "end": 4.0, "text": "Punt een."},
        {"start": 4.0, "end": 8.0, "text": "Punt twee."},
    ]

    def _diarize(key, segments, *, neutral_speakers):
        raise RuntimeError("pyannote unavailable")

    captured = {}

    async def _summarize(segments, *, language):
        captured["segments"] = segments
        return {"summary": "x", "key_topics": [], "action_items": [], "decisions": []}

    _install(
        monkeypatch, meeting,
        transcript_segments=raw_segments, diarize=_diarize, summarize=_summarize,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "done"
    # Fail-open: every segment kept, all labelled Speaker 1, still summarized.
    assert [s["speaker"] for s in meeting.segments] == ["Speaker 1", "Speaker 1"]
    assert captured["segments"] == meeting.segments


@pytest.mark.asyncio
async def test_summary_failure_marks_error_with_reason(monkeypatch):
    meeting = _meeting()

    def _diarize(key, segments, *, neutral_speakers):
        return [{**s, "speaker": "Speaker 1"} for s in segments]

    async def _summarize(segments, *, language):
        raise RuntimeError("MEETING_LLM_BASE_URL is not set")

    _install(
        monkeypatch, meeting,
        transcript_segments=[{"start": 0.0, "end": 1.0, "text": "hi"}],
        diarize=_diarize, summarize=_summarize,
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "error"
    assert "MEETING_LLM_BASE_URL" in meeting.error_reason
    assert meeting.summary is None


@pytest.mark.asyncio
async def test_missing_recording_marks_error_without_transcribing(monkeypatch):
    meeting = _meeting()
    meeting.recording_key = None

    called = {"worker": False}

    async def _fake_worker(_key, _language=None):  # pragma: no cover - must never run
        called["worker"] = True
        return ("", [], "nl", 0.0, 0.0, 0.0)

    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)
    import app.services.transcription as transcription
    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "error"
    assert meeting.error_reason == "no recording"
    assert called["worker"] is False


@pytest.mark.asyncio
async def test_force_language_threads_to_worker_and_clears_stale_error(monkeypatch):
    """NUM-1160: re-running with a forced language pins Whisper to that code and
    a previously-`error` meeting has its stale reason cleared on a clean pass."""
    meeting = _meeting()
    meeting.status = "error"
    meeting.error_reason = "old failure"

    seen = {"lang": "unset"}

    async def _fake_worker(_key, _language=None):
        seen["lang"] = _language
        return ("full text", [{"start": 0.0, "end": 1.0, "text": "hoi"}], _language or "nl", 1.0, 0.9, 0.8)

    session = _FakeSession(meeting)
    monkeypatch.setattr(meeting_pipeline, "SessionLocal", lambda: session)
    import app.services.transcription as transcription
    import app.services.coaching_v2.diarization as diarization_mod
    import app.services.meeting_summary as meeting_summary

    monkeypatch.setattr(transcription, "_run_in_worker", _fake_worker)
    monkeypatch.setattr(
        diarization_mod, "diarize_segments",
        lambda key, segs, *, neutral_speakers: [{**s, "speaker": "Speaker 1"} for s in segs],
    )

    async def _summarize(segments, *, language):
        return {"summary": "s", "key_topics": [], "action_items": [], "decisions": []}

    monkeypatch.setattr(meeting_summary, "summarize_meeting", _summarize)

    await meeting_pipeline.process_meeting(meeting.id, "nl")

    assert seen["lang"] == "nl"  # forced code threaded to the worker
    assert meeting.status == "done"
    assert meeting.language_detected == "nl"
    assert meeting.error_reason is None  # stale reason cleared on the re-run


@pytest.mark.asyncio
async def test_doer_extraction_runs_when_flag_on(monkeypatch):
    """NUM-1443: with DOER_EXTRACTION_ENABLED on, the pipeline runs the
    extraction over the diarized segments and persists the objects — after the
    meeting is already `done`, so the meeting is unaffected if it were to fail."""
    meeting = _meeting()
    raw_segments = [{"start": 0.0, "end": 4.0, "text": "We shippen de pilot."}]
    diarized = [{**raw_segments[0], "speaker": "Speaker 1"}]

    async def _summarize(segments, *, language):
        return {"summary": "x", "key_topics": [], "action_items": [], "decisions": []}

    _install(
        monkeypatch, meeting,
        transcript_segments=raw_segments,
        diarize=lambda k, s, *, neutral_speakers: diarized,
        summarize=_summarize,
    )

    import app.services.meeting_doer as meeting_doer
    monkeypatch.setattr(
        meeting_pipeline.settings, "doer_extraction_enabled", True, raising=False
    )
    seen = {}

    async def _fake_extract(segments, *, language, client=None):
        seen["segments"] = segments
        seen["language"] = language
        return {"action_items": [{"x": 1}], "decisions": []}

    def _fake_persist(db, *, workspace_id, meeting_id, extracted):
        seen["workspace_id"] = workspace_id
        seen["meeting_id"] = meeting_id
        seen["extracted"] = extracted
        return (len(extracted["action_items"]), len(extracted["decisions"]))

    monkeypatch.setattr(meeting_doer, "extract_doer_objects", _fake_extract)
    monkeypatch.setattr(meeting_doer, "persist_for_meeting", _fake_persist)

    # NUM-1443 instrumentation: the extraction path must emit the Doer
    # conversion event (NUM-600 taxonomy) — counts/timings, no transcript text.
    import app.services.analytics as analytics
    events = []
    monkeypatch.setattr(
        analytics, "capture", lambda event, **props: events.append((event, props))
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "done"  # extraction never regresses the terminal state
    assert seen["segments"] == diarized  # runs on the diarized transcript
    assert seen["meeting_id"] == meeting.id
    assert seen["workspace_id"] == meeting.workspace_id
    assert seen["extracted"]["action_items"] == [{"x": 1}]

    doer_events = [e for e in events if e[0] == "actions_extracted"]
    assert len(doer_events) == 1
    props = doer_events[0][1]
    assert props["meeting_id"] == str(meeting.id)
    assert props["action_item_count"] == 1
    assert props["decision_count"] == 0
    assert props["fallback_used"] is False
    assert "extraction_ms" in props and props["extraction_ms"] >= 0
    # counts/ids/timings only — no transcript or quote text may leak into props
    assert not any("quote" in k or "text" in k for k in props)


@pytest.mark.asyncio
async def test_doer_extraction_failure_keeps_meeting_done(monkeypatch):
    """A failing extraction (model down) must NOT flip a done meeting to error."""
    meeting = _meeting()
    raw_segments = [{"start": 0.0, "end": 4.0, "text": "We shippen de pilot."}]
    diarized = [{**raw_segments[0], "speaker": "Speaker 1"}]

    async def _summarize(segments, *, language):
        return {"summary": "x", "key_topics": [], "action_items": [], "decisions": []}

    session = _install(
        monkeypatch, meeting,
        transcript_segments=raw_segments,
        diarize=lambda k, s, *, neutral_speakers: diarized,
        summarize=_summarize,
    )
    # the best-effort handler rolls back on failure; give the fake session the hook
    session.rollback = lambda: None

    import app.services.meeting_doer as meeting_doer
    monkeypatch.setattr(
        meeting_pipeline.settings, "doer_extraction_enabled", True, raising=False
    )

    async def _boom(segments, *, language, client=None):
        raise RuntimeError("model box down")

    monkeypatch.setattr(meeting_doer, "extract_doer_objects", _boom)

    import app.services.analytics as analytics
    events = []
    monkeypatch.setattr(
        analytics, "capture", lambda event, **props: events.append((event, props))
    )

    await meeting_pipeline.process_meeting(meeting.id)

    assert meeting.status == "done"
    assert meeting.error_reason is None

    # NUM-1443 instrumentation: the failure path mirrors call_processing_failed.
    failed = [e for e in events if e[0] == "action_extraction_failed"]
    assert len(failed) == 1
    assert failed[0][1]["meeting_id"] == str(meeting.id)
    assert failed[0][1]["reason"] == "RuntimeError"
