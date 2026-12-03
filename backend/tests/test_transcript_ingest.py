"""NUM-868: transcript-ingest seeding — no-audio shadow path + script helpers.

Two halves:

1. ``run_v2_shadow`` on a call with no ``recording_url``: pre-labeled
   segments enter the stack at L2 with their speaker labels intact
   (pyannote is never touched); unlabeled segments skip the run entirely.
   Real-Postgres integration tests, LLM seams mocked — same pattern as
   test_c9_pipeline_wiring.py.

2. Pure helpers from ``scripts/ingest_transcript.py`` (parsing, timing
   synthesis, pseudonymization, trust-gate-metadata hygiene), imported via
   importlib since scripts/ is not a package.
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.scope import with_unscoped
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.transcript import Transcript
from app.services import coaching_v2

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[1] / "scripts" / "ingest_transcript.py"
)
_spec = importlib.util.spec_from_file_location("ingest_transcript", _SCRIPT_PATH)
ingest = importlib.util.module_from_spec(_spec)
sys.modules["ingest_transcript"] = ingest  # @dataclass resolves cls.__module__
_spec.loader.exec_module(ingest)


# ---------------------------------------------------------------------------
# 1. run_v2_shadow no-audio path
# ---------------------------------------------------------------------------

_LABELED_SEGMENTS = [
    {"start": 0.0, "end": 6.0, "text": "Guten Tag, hier ist Max von Numi.", "speaker": "rep"},
    {
        "start": 6.5,
        "end": 14.0,
        "text": "Wir haben das Budget noch nicht final genehmigt.",
        "speaker": "prospect",
    },
    {
        "start": 14.5,
        "end": 20.0,
        "text": "Verstanden, dann halten wir Q3 als Zieldatum fest.",
        "speaker": "rep",
    },
]

_EXTRACTED = {
    "claims": [
        {
            "event_id": "cl_001",
            "timestamp_seconds": 6.5,
            "verbatim_quote": "Wir haben das Budget noch nicht final genehmigt.",
            "speaker": "prospect",
        }
    ],
}


def _seed_no_audio_call(db, workspace, user, segments) -> tuple[Call, CoachingResult]:
    call = Call(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        rep_id=user.id,
        source="manual_upload",
        recording_url=None,
        call_date=datetime.now(timezone.utc).replace(tzinfo=None),
        duration_seconds=600,
        call_type="discovery",
        status="done",
    )
    db.add(call)
    db.flush()
    transcript = Transcript(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        language="de",
        full_text=" ".join(seg["text"] for seg in segments),
        segments=segments,
    )
    db.add(transcript)
    coaching = CoachingResult(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        call_id=call.id,
        overall_score=70,
        summary="v1 summary",
        strengths=[],
        improvements=[],
        objection_handling_score=70,
        discovery_score=70,
        issue_tags=[],
    )
    db.add(coaching)
    db.flush()
    return call, coaching


def _email_response() -> MagicMock:
    block = MagicMock()
    block.type = "tool_use"
    block.name = "draft_email"
    block.input = {
        "subject": "Nächste Schritte",
        "body": "Hallo,\n\nkurze Zusammenfassung.\n\nViele Grüße",
        "citations": [],
    }
    response = MagicMock()
    response.content = [block]
    return response


@pytest.fixture()
def no_audio_shadow_env(db_session, monkeypatch):
    """Test-session routing + LLM mocks; pyannote must never be touched."""

    class _SessionCtx:
        def __enter__(self):
            return db_session

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(coaching_v2, "SessionLocal", lambda: _SessionCtx())

    def _explode(*args: Any, **kwargs: Any):
        raise AssertionError("diarize_segments must not run for no-audio calls")

    monkeypatch.setattr(coaching_v2.diarization, "diarize_segments", _explode)
    monkeypatch.setattr(
        coaching_v2, "extract_events", AsyncMock(return_value=_EXTRACTED)
    )
    monkeypatch.setattr(coaching_v2, "rate_rubric", AsyncMock(return_value=None))

    from app.services.coaching_v2 import grounded_email

    # NUM-1046: LLM calls route through the module's central-wrapper `chat`.
    monkeypatch.setattr(
        grounded_email, "chat", AsyncMock(return_value=_email_response())
    )


@pytest.mark.asyncio
async def test_no_audio_call_with_labels_runs_and_keeps_speakers(
    db_session, auth_seed, no_audio_shadow_env
):
    workspace, user, _ = auth_seed
    call, coaching = _seed_no_audio_call(
        db_session, workspace, user, _LABELED_SEGMENTS
    )

    with with_unscoped():
        await coaching_v2.run_v2_shadow(call.id)
        db_session.refresh(coaching)
        transcript = (
            db_session.query(Transcript).filter(Transcript.call_id == call.id).first()
        )

    assert coaching.metrics is not None
    assert coaching.event_timeline is not None
    assert [seg["speaker"] for seg in transcript.segments] == [
        "rep", "prospect", "rep",
    ]


@pytest.mark.asyncio
async def test_no_audio_call_without_labels_is_skipped(
    db_session, auth_seed, no_audio_shadow_env
):
    workspace, user, _ = auth_seed
    unlabeled = [{k: v for k, v in seg.items() if k != "speaker"} for seg in _LABELED_SEGMENTS]
    call, coaching = _seed_no_audio_call(db_session, workspace, user, unlabeled)

    with with_unscoped():
        await coaching_v2.run_v2_shadow(call.id)
        db_session.refresh(coaching)

    assert coaching.metrics is None
    assert coaching.event_timeline is None


# ---------------------------------------------------------------------------
# 2. Script helpers
# ---------------------------------------------------------------------------

_TXT = """\
[00:00] Max Mustermann: Guten Tag Frau Sommer, hier ist Max von Numi.
[00:08] Anna Sommer: Hallo. Worum geht es denn?
[00:12] Max Mustermann: Um Ihre Schichtplanung.
Also: das Thema hatten Sie ja angesprochen.
[00:25] Anna Sommer: Stimmt, das ist bei uns gerade ein Problem.
"""


def test_parse_txt_turns_and_continuation():
    turns = ingest.parse_txt_transcript(_TXT)
    assert [t.speaker_label for t in turns] == [
        "Max Mustermann", "Anna Sommer", "Max Mustermann", "Anna Sommer",
    ]
    # The "Also:" line continued the previous turn, no speaker "Also".
    assert "Also: das Thema" in turns[2].text
    assert [t.timestamp_seconds for t in turns] == [0.0, 8.0, 12.0, 25.0]


def test_assign_roles_default_and_explicit():
    turns = ingest.parse_txt_transcript(_TXT)
    assert ingest.assign_roles(turns, None) == {
        "Max Mustermann": "rep", "Anna Sommer": "prospect",
    }
    assert ingest.assign_roles(turns, "anna sommer") == {
        "Max Mustermann": "prospect", "Anna Sommer": "rep",
    }
    with pytest.raises(SystemExit):
        ingest.assign_roles(turns, "Niemand")


def test_synthesize_segments_without_timestamps_scales_to_duration():
    turns = [
        ingest.Turn(speaker_label="Rep", text="eins zwei drei vier fünf"),
        ingest.Turn(speaker_label="Prospect", text="sechs sieben acht"),
    ]
    segments = ingest.synthesize_segments(
        turns, {"Rep": "rep", "Prospect": "prospect"}, duration_seconds=100
    )
    assert segments[0]["start"] == 0.0
    assert segments[-1]["end"] == 100.0
    assert segments[0]["end"] < segments[1]["start"]
    assert all("asr_confidence" not in seg for seg in segments)


def test_synthesize_segments_uses_source_timestamps():
    turns = ingest.parse_txt_transcript(_TXT)
    roles = ingest.assign_roles(turns, None)
    segments = ingest.synthesize_segments(turns, roles, duration_seconds=None)
    assert [seg["start"] for seg in segments] == [0.0, 8.0, 12.0, 25.0]
    assert all(seg["end"] > seg["start"] for seg in segments)
    assert segments[1]["end"] <= 12.0  # capped at the next turn's start


def test_pseudonymize_replaces_labels_and_tokens():
    turns = ingest.parse_txt_transcript(_TXT)
    roles = ingest.assign_roles(turns, None)
    segments = ingest.synthesize_segments(turns, roles, duration_seconds=None)
    pairs = ingest.build_pseudonym_map(roles, ["Numi=Acme"])
    out = ingest.pseudonymize_segments(segments, pairs)
    joined = " ".join(seg["text"] for seg in out)
    assert "Mustermann" not in joined
    assert "Sommer" not in joined
    assert "Numi" not in joined
    assert "Frau Prospect" in out[0]["text"]
    assert "Max" not in joined.replace("Rep", "")


def test_gate_metadata_substitutions_nulled():
    from app.services.trust_gates import run_trust_gates

    segments = [
        {"start": 0.0, "end": 30.0, "text": "Wie machen Sie das heute?", "speaker": "rep"},
        {"start": 30.0, "end": 90.0, "text": "Bisher alles manuell in Excel.", "speaker": "prospect"},
    ]
    gate = run_trust_gates(
        segments, duration_seconds=120, language="de", asr_mean_confidence=None
    )
    assert "low_asr_confidence" in gate.gates_skipped
    assert gate.metadata["asr_mean_confidence"] == 1.0  # fail-open input

    meta = ingest.gate_metadata_without_substitutions(gate)
    assert meta["asr_mean_confidence"] is None  # never persisted as measured
    assert meta["language_detected"] == "de"
    assert meta["prospect_talk_seconds"] == 60.0
    assert "low_asr_confidence" in meta["gates_skipped"]


def test_fixture_loader_strips_asr(tmp_path):
    fixture = {
        "fixture_id": "fx-1",
        "language": "de",
        "call_type": "discovery",
        "duration_seconds": 50.0,
        "transcript": {
            "segments": [
                {"start": 0.0, "end": 5.0, "text": "Hallo.", "speaker": "rep", "asr_confidence": 0.95},
            ]
        },
    }
    path = tmp_path / "fx.json"
    path.write_text(__import__("json").dumps(fixture))
    segments, meta = ingest.load_fixture_segments(path)
    assert segments == [{"start": 0.0, "end": 5.0, "text": "Hallo.", "speaker": "rep"}]
    assert meta["call_type"] == "discovery"
    assert meta["source_id"] == "fx-1"
