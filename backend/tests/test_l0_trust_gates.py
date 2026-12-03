"""V3 L0 trust-gate tests (NUM-844).

Runs the full L0 layer (classify -> derive metadata -> gate) against the
NUM-842 refusal suite in both directions, plus classifier and fail-open
unit tests. Unlike test_l0_scorability.py (which feeds the fixtures'
ready-made metadata dicts straight into check_scorability), these tests
exercise the production derivation path: prospect talk time and the
structural call types are derived from the segments themselves; only the
signals that genuinely originate elsewhere (duration from the call row,
language + ASR confidence from the transcript row, NUM-845) are passed in.

Offline — no DB, no network:
  python3 -m pytest tests/test_l0_trust_gates.py --noconftest -q
"""

from __future__ import annotations

import pytest

from app.services.trust_gates import (
    CALL_TYPES,
    classify_call_type,
    derive_call_metadata,
    run_trust_gates,
)
from tests.fixtures.v3_refusal_suite import CASES, REFUSE, SCORABLE


def _gate(case):
    cm = case.call_metadata
    return run_trust_gates(
        case.segments,
        duration_seconds=cm["duration_seconds"],
        language=cm["language_detected"],
        asr_mean_confidence=cm["asr_mean_confidence"],
    )


# ---------------------------------------------------------------------------
# Refusal suite, direction 1: MUST_REFUSE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", REFUSE, ids=lambda c: c.case_id)
def test_must_refuse(case):
    result = _gate(case)
    assert result.verdict == "cannot_assess", (
        f"{case.case_id}: expected refusal, got scorable "
        f"(classified={result.call_type})"
    )
    assert result.reason == case.expected_reason, (
        f"{case.case_id}: expected reason {case.expected_reason}, "
        f"got {result.reason}"
    )


# ---------------------------------------------------------------------------
# Refusal suite, direction 2: MUST_NOT_REFUSE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", SCORABLE, ids=lambda c: c.case_id)
def test_must_not_refuse(case):
    result = _gate(case)
    assert result.verdict == "scorable", (
        f"{case.case_id}: false refusal ({result.reason}, "
        f"classified={result.call_type})"
    )
    assert result.reason is None


# ---------------------------------------------------------------------------
# Call-type classification
# ---------------------------------------------------------------------------

_EXPECTED_TYPES = {
    "RF_voicemail_de_01": "voicemail",
    "RF_internal_de_01": "internal",
    "RF_internal_de_02": "internal",
    "RF_no_show_de_01": "no_show",
    "RF_no_show_de_02": "no_show",
    "SC_de_demo_call_01": "demo",
    "SC_de_discovery_01": "discovery",
    "SC_en_discovery_01": "discovery",
    "SC_de_borderline_duration_01": "discovery",
    "SC_de_degraded_asr_01": "discovery",
    "SC_de_code_switch_01": "discovery",
}


@pytest.mark.parametrize(
    "case",
    [c for c in CASES if c.case_id in _EXPECTED_TYPES],
    ids=lambda c: c.case_id,
)
def test_classified_call_type(case):
    result = _gate(case)
    assert result.call_type == _EXPECTED_TYPES[case.case_id], (
        f"{case.case_id}: expected {_EXPECTED_TYPES[case.case_id]}, "
        f"got {result.call_type} (conf={result.call_type_confidence})"
    )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.case_id)
def test_classification_is_valid_and_confident(case):
    result = _gate(case)
    assert result.call_type in CALL_TYPES
    assert 0.0 < result.call_type_confidence <= 1.0


def test_negotiation_classification():
    segments = [
        {"start": 0.0, "end": 30.0, "speaker": "prospect",
         "text": "Der Listenpreis ist zu hoch. Welchen Rabatt können Sie uns "
                 "bei einer Vertragslaufzeit von zwei Jahren anbieten?"},
        {"start": 31.0, "end": 70.0, "speaker": "rep",
         "text": "Bei 24 Monaten Laufzeit kann ich Ihnen einen Nachlass von "
                 "zehn Prozent auf das Angebot geben."},
    ]
    call_type, confidence = classify_call_type(segments, prospect_talk_seconds=30.0)
    assert call_type == "negotiation"
    assert confidence > 0.4


# ---------------------------------------------------------------------------
# Fail-open behavior: gates skip on missing signals, never refuse
# ---------------------------------------------------------------------------


def test_no_show_gate_fails_open_without_speaker_labels():
    # Production shape before diarization: no `speaker` key on any segment.
    # The prospect may well have spoken — without labels the engine must
    # not claim a no-show.
    segments = [
        {"start": 0.0, "end": 50.0, "text": "Guten Tag, Anna von Numi hier.",
         "asr_confidence": 0.9},
        {"start": 51.0, "end": 120.0, "text": "Wie lösen Sie das Coaching heute?",
         "asr_confidence": 0.88},
    ]
    result = run_trust_gates(segments, duration_seconds=120.0, language="de")
    assert result.verdict == "scorable"
    assert "no_show" in result.gates_skipped


def test_asr_and_language_gates_fail_open_on_legacy_rows():
    # Pre-NUM-845 transcript rows have no per-segment confidence and a
    # hardcoded language; the gate must not refuse them for that.
    segments = [
        {"start": 0.0, "end": 90.0, "speaker": "rep", "text": "Hallo."},
        {"start": 91.0, "end": 150.0, "speaker": "prospect",
         "text": "Ja, erzählen Sie."},
    ]
    result = run_trust_gates(segments, duration_seconds=150.0, language=None)
    assert result.verdict == "scorable"
    assert "low_asr_confidence" in result.gates_skipped
    assert "wrong_language" in result.gates_skipped


def test_empty_transcript_is_refused():
    result = run_trust_gates([], language="de")
    assert result.verdict == "cannot_assess"
    assert result.reason == "call_too_short"


# ---------------------------------------------------------------------------
# Metadata derivation
# ---------------------------------------------------------------------------


def test_derive_metadata_production_segment_shape():
    segments = [
        {"start": 0.0, "end": 40.0, "speaker": "rep",
         "text": "...", "asr_confidence": 0.9},
        {"start": 41.0, "end": 101.0, "speaker": "prospect",
         "text": "...", "asr_confidence": 0.7},
    ]
    meta = derive_call_metadata(segments)
    assert meta["duration_seconds"] == 101.0  # falls back to last segment end
    assert meta["prospect_talk_seconds"] == 60.0
    assert meta["speaker_count"] == 2
    assert meta["asr_mean_confidence"] == pytest.approx(0.8)


def test_derive_metadata_fixture_segment_shape():
    segments = [
        {"t_start_ms": 0, "t_end_ms": 8000, "speaker": "rep",
         "text": "...", "asr_confidence": 0.9},
        {"t_start_ms": 9000, "t_end_ms": 30000, "speaker": "prospect",
         "text": "...", "asr_confidence": 0.85},
    ]
    meta = derive_call_metadata(segments, duration_seconds=30.0)
    assert meta["duration_seconds"] == 30.0  # explicit value wins
    assert meta["prospect_talk_seconds"] == 21.0


def test_derive_metadata_unlabeled_segments_yield_none_prospect_talk():
    segments = [{"start": 0.0, "end": 10.0, "text": "..."}]
    meta = derive_call_metadata(segments)
    assert meta["prospect_talk_seconds"] is None
