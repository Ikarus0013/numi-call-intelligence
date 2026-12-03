"""Unit tests for the deterministic v2 metrics module (NUM-337).

The metrics module is a pure function: same input → same output, no I/O,
no LLM. These tests pin every metric in the schema to a hand-computed
value on a synthetic diarized segment list.
"""

from __future__ import annotations

import pytest

from app.services.coaching_v2.metrics import compute_metrics


def _seg(start: float, end: float, text: str, speaker: str) -> dict:
    return {"start": start, "end": end, "text": text, "speaker": speaker}


# A 60-second synthetic cold-call transcript exercising every metric.
# Rep talks first (mirrors the rep-identification heuristic) and the
# conversation includes: an interrupt at 22.0, a >2s silence between
# 32.0 and 35.5, German fillers on both sides, and a trailing question
# from the prospect.
SYNTHETIC_SEGMENTS = [
    _seg(0.0, 5.0, "Hallo, hier ist Tim von Numi.", "rep"),
    _seg(5.0, 10.0, "Hätten Sie kurz Zeit, eigentlich nur zwei Minuten?", "rep"),
    _seg(10.5, 14.0, "Ja, kurz.", "prospect"),
    _seg(14.0, 20.0, "Worum geht es genau?", "prospect"),
    _seg(20.0, 28.0, "Wir helfen Vertriebsteams ähm bei der Anrufanalyse.", "rep"),
    # Interruption: prospect starts at 22.0, before rep ended at 28.0.
    _seg(22.0, 25.0, "Quasi ein Coaching-Tool?", "prospect"),
    _seg(28.0, 32.0, "Genau, sozusagen ein automatisches Coaching.", "rep"),
    # 3.5s silence gap (32.0 → 35.5) — counts as silence.
    _seg(35.5, 40.0, "Irgendwie klingt das interessant.", "prospect"),
    _seg(40.0, 45.0, "Wie funktioniert das technisch?", "prospect"),
]


def test_compute_metrics_returns_full_schema():
    out = compute_metrics(SYNTHETIC_SEGMENTS)

    assert set(out.keys()) == {
        "talk_ratio",
        "longest_monologue_seconds",
        "wpm_rep",
        "wpm_prospect",
        "silence_count",
        "silence_total_seconds",
        "question_count_rep",
        "question_count_prospect",
        "filler_word_count",
        "interruption_count",
        "patience",
        "per_attendee",
    }


def test_talk_ratio_matches_hand_computed_value():
    # Rep speaks 5+5+8+4 = 22s; prospect speaks 3.5+6+3+4.5+5 = 22s.
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    assert out["talk_ratio"] == pytest.approx(22.0 / 44.0, abs=1e-4)


def test_silence_detection_uses_two_second_threshold():
    # Only the 35.5−32.0 = 3.5s gap exceeds the 2s threshold.
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    assert out["silence_count"] == 1
    assert out["silence_total_seconds"] == pytest.approx(3.5, abs=1e-4)


def test_interruption_detection_counts_overlap_with_speaker_change():
    # One interruption: prospect at 22.0 inside rep segment ending 28.0.
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    assert out["interruption_count"] == 1


def test_question_detection_counts_punctuation_and_starters():
    # Rep asks one ("Hätten Sie kurz Zeit … ?").
    # Prospect asks three: "Worum …?", "Quasi …?", "Wie …?".
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    assert out["question_count_rep"] == 1
    assert out["question_count_prospect"] == 3


def test_german_filler_words_counted_per_speaker():
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    # Rep:   eigentlich, ähm, genau, sozusagen  → 4
    # Prospect: genau, quasi, irgendwie         → 3
    assert out["filler_word_count"] == {"rep": 4, "prospect": 3}


def test_longest_monologue_per_speaker():
    # Rep monologue spans 0.0→10.0 (adjacent segs, gap 0) = 10s.
    # Then 20.0→28.0 = 8s, then 28.0→32.0 contiguous with previous (gap 0)
    # totalling 12s but split by the prospect interruption at 22 which is
    # a different speaker so the rep monologue 20→28 is single, then a
    # break, then 28→32 is single = max is 10.
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    assert out["longest_monologue_seconds"]["rep"] == pytest.approx(10.0, abs=1e-2)
    # Prospect monologue: 10.5→20.0 (gap 0, 9.5s); 35.5→45.0 (gap 0, 9.5s).
    assert out["longest_monologue_seconds"]["prospect"] == pytest.approx(9.5, abs=1e-2)


def test_wpm_computation():
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    # Spot-check: both must be positive floats, rep wpm > 0.
    assert out["wpm_rep"] > 0
    assert out["wpm_prospect"] > 0


def test_compute_metrics_is_deterministic():
    """Same input must produce byte-identical output."""
    a = compute_metrics(SYNTHETIC_SEGMENTS)
    b = compute_metrics(list(reversed(SYNTHETIC_SEGMENTS)))  # order-independent
    assert a == b


def test_unknown_speaker_segments_excluded_from_per_speaker_tallies():
    segments = [
        _seg(0.0, 5.0, "Hallo, hier Tim.", "rep"),
        _seg(5.0, 10.0, "Wer ist da?", "unknown"),  # question, but unknown speaker
        _seg(10.0, 15.0, "Mein Name ist Peter.", "prospect"),
    ]
    out = compute_metrics(segments)
    # The "Wer ist da?" question must not be attributed to either side.
    assert out["question_count_rep"] == 0
    assert out["question_count_prospect"] == 0
    # Talk ratio: rep 5s of 10s of attributable speech = 0.5.
    assert out["talk_ratio"] == pytest.approx(0.5, abs=1e-4)


def test_empty_segments_returns_zeroed_metrics():
    out = compute_metrics([])
    assert out["talk_ratio"] == 0.0
    assert out["silence_count"] == 0
    assert out["interruption_count"] == 0
    assert out["wpm_rep"] == 0.0
    assert out["wpm_prospect"] == 0.0
    assert out["filler_word_count"] == {"rep": 0, "prospect": 0}
    assert out["longest_monologue_seconds"] == {"rep": 0.0, "prospect": 0.0}


def test_segments_without_speaker_key_default_to_unknown():
    segments = [
        {"start": 0.0, "end": 5.0, "text": "Hallo."},
        {"start": 5.0, "end": 10.0, "text": "Hallo zurück.", "speaker": "rep"},
    ]
    out = compute_metrics(segments)
    # Only the rep segment is attributable; talk_ratio = 5/5 = 1.0.
    assert out["talk_ratio"] == pytest.approx(1.0, abs=1e-4)


# ---------------------------------------------------------------------------
# Patience metric (NUM-849)
# ---------------------------------------------------------------------------

# Prospect ends at 10.0; 2.5s gap; rep responds at 12.5.
_PATIENCE_BASIC = [
    _seg(0.0, 5.0, "Hallo, ich bin Peter.", "rep"),
    _seg(5.5, 10.0, "Was bieten Sie an?", "prospect"),
    _seg(12.5, 18.0, "Wir helfen bei der Anrufanalyse.", "rep"),
]

# Prospect ends at 10.0; rep says "mhm" (backchannel); substantive rep
# response at 14.0 → patience should be 4.0s, not 0.2s.
_PATIENCE_BACKCHANNEL = [
    _seg(0.0, 5.0, "Hallo.", "rep"),
    _seg(5.5, 10.0, "Was bieten Sie an?", "prospect"),
    _seg(10.2, 10.8, "mhm", "rep"),
    _seg(14.0, 20.0, "Wir bieten Ihnen folgendes an.", "rep"),
]


def test_patience_basic_gap_measured():
    p = compute_metrics(_PATIENCE_BASIC)["patience"]
    assert p["n_transitions"] == 1
    assert p["mean_seconds"] == pytest.approx(2.5, abs=1e-3)
    assert p["max_seconds"] == pytest.approx(2.5, abs=1e-3)


def test_patience_backchannel_does_not_reset_timer():
    # Gap must be 14.0 − 10.0 = 4.0, not 10.2 − 10.0 = 0.2.
    p = compute_metrics(_PATIENCE_BACKCHANNEL)["patience"]
    assert p["n_transitions"] == 1
    assert p["mean_seconds"] == pytest.approx(4.0, abs=1e-3)


def test_patience_synthetic_segments_hand_verified():
    # Two prospect→rep transitions in SYNTHETIC_SEGMENTS:
    #   (1) prospect ends 20.0, rep starts 20.0  → gap 0.0
    #   (2) prospect ends 25.0, rep starts 28.0  → gap 3.0
    p = compute_metrics(SYNTHETIC_SEGMENTS)["patience"]
    assert p["n_transitions"] == 2
    assert p["mean_seconds"] == pytest.approx(1.5, abs=1e-3)
    assert p["max_seconds"] == pytest.approx(3.0, abs=1e-3)


def test_patience_no_rep_response_returns_zero():
    segs = [
        _seg(0.0, 5.0, "Hallo.", "prospect"),
        _seg(5.5, 10.0, "Kein Rep hier.", "prospect"),
    ]
    p = compute_metrics(segs)["patience"]
    assert p["n_transitions"] == 0
    assert p["mean_seconds"] == 0.0
    assert p["max_seconds"] == 0.0


# ---------------------------------------------------------------------------
# Per-attendee talk metrics (NUM-849)
# ---------------------------------------------------------------------------

_MULTI_ATTENDEE = [
    _seg(0.0, 5.0, "Hallo, hier ist Tim.", "rep"),
    _seg(5.5, 10.0, "Guten Tag, ich bin Anna.", "prospect_1"),
    _seg(10.5, 15.0, "Und ich bin Ben.", "prospect_2"),
    _seg(15.5, 20.0, "Schön. Was möchten Sie wissen?", "rep"),
]


def test_per_attendee_all_speakers_present():
    pa = compute_metrics(_MULTI_ATTENDEE)["per_attendee"]
    assert set(pa.keys()) == {"rep", "prospect_1", "prospect_2"}


def test_per_attendee_talk_shares_sum_to_one():
    pa = compute_metrics(_MULTI_ATTENDEE)["per_attendee"]
    assert sum(v["talk_share"] for v in pa.values()) == pytest.approx(1.0, abs=1e-4)


def test_per_attendee_question_counts():
    pa = compute_metrics(_MULTI_ATTENDEE)["per_attendee"]
    # "Was möchten Sie wissen?" — rep asks one question.
    assert pa["rep"]["question_count"] == 1
    assert pa["prospect_1"]["question_count"] == 0
    assert pa["prospect_2"]["question_count"] == 0


def test_per_attendee_wpm_positive():
    pa = compute_metrics(_MULTI_ATTENDEE)["per_attendee"]
    for sp_data in pa.values():
        assert sp_data["wpm"] > 0


def test_per_attendee_standard_speakers_mirror_aggregates():
    out = compute_metrics(SYNTHETIC_SEGMENTS)
    pa = out["per_attendee"]
    assert pa["rep"]["question_count"] == out["question_count_rep"]
    assert pa["prospect"]["question_count"] == out["question_count_prospect"]
    # talk_share for rep in a 2-speaker call equals talk_ratio.
    assert pa["rep"]["talk_share"] == pytest.approx(out["talk_ratio"], abs=1e-4)


def test_per_attendee_backchannel_transparent_for_monologue():
    # Rep says "mhm" mid-prospect turn; prospect floor should not break.
    # Gap between prospect segments: 10.0→10.5 = 0.5s < 2s threshold → merged.
    segs = [
        _seg(0.0, 10.0, "Wir haben folgende Lösung für Sie.", "prospect"),
        _seg(5.0, 5.5, "mhm", "rep"),  # backchannel — transparent
        _seg(10.5, 15.0, "Diese umfasst drei Module.", "prospect"),
    ]
    pa = compute_metrics(segs)["per_attendee"]
    # Prospect span: 0.0→15.0 = 15.0s (backchannel did not break floor).
    assert pa["prospect"]["longest_monologue_seconds"] == pytest.approx(15.0, abs=1e-2)


def test_per_attendee_unknown_speakers_excluded():
    segs = [
        _seg(0.0, 5.0, "Hallo.", "rep"),
        _seg(5.0, 10.0, "Wer ist da?", "unknown"),
        _seg(10.0, 15.0, "Mein Name ist Peter.", "prospect"),
    ]
    pa = compute_metrics(segs)["per_attendee"]
    assert "unknown" not in pa
    assert set(pa.keys()) == {"rep", "prospect"}
