"""Tests for the neutral `Speaker N` diarization labeler (NUM-1064).

The meeting/upload path reuses pyannote's N-speaker separation but drops the
sales-call rep/prospect labeler (which assumes the opener is the rep). This
pins that the neutral labeler numbers speakers by first appearance and that
the same voice keeps the same label across the transcript.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.coaching_v2 import diarization


def test_neutral_label_map_numbers_by_first_appearance():
    turns = [
        {"start": 0.0, "end": 3.0, "speaker_id": "SPEAKER_02"},
        {"start": 3.0, "end": 6.0, "speaker_id": "SPEAKER_00"},
        {"start": 6.0, "end": 9.0, "speaker_id": "SPEAKER_02"},
        {"start": 9.0, "end": 12.0, "speaker_id": "SPEAKER_01"},
    ]
    label_for = diarization._neutral_label_map_from_turns(turns)
    # first-seen order: SPEAKER_02 -> 1, SPEAKER_00 -> 2, SPEAKER_01 -> 3
    assert label_for == {
        "SPEAKER_02": "Speaker 1",
        "SPEAKER_00": "Speaker 2",
        "SPEAKER_01": "Speaker 3",
    }


def test_neutral_label_map_supports_n_speakers():
    turns = [{"start": float(i), "end": float(i) + 1, "speaker_id": f"S{i}"} for i in range(5)]
    label_for = diarization._neutral_label_map_from_turns(turns)
    assert set(label_for.values()) == {f"Speaker {i}" for i in range(1, 6)}


def test_neutral_labeler_does_not_emit_rep_or_prospect():
    turns = [
        {"start": 0.0, "end": 3.0, "speaker_id": "SPEAKER_00"},
        {"start": 3.0, "end": 6.0, "speaker_id": "SPEAKER_01"},
    ]
    labels = set(diarization._neutral_label_map_from_turns(turns).values())
    assert "rep" not in labels
    assert "prospect" not in labels


def test_decode_to_wav_16k_mono_handles_webm_opus(tmp_path):
    """NUM-1182: pyannote must receive plain 16 kHz mono PCM.

    The upload path stores WebM/Opus. Handing that container straight to
    pyannote made `torchaudio.info` report duration=None, and pyannote then
    died in `get_num_samples` ("unsupported operand type(s) for *: 'NoneType'
    and 'int'") — which meeting_pipeline swallowed as an all-Speaker-1
    fall-open. Decode explicitly instead.
    """
    pytest.importorskip("av")
    import wave

    from app.services.coaching_v2.diarization import _decode_to_wav_16k_mono

    src = Path(__file__).parent / "fixtures" / "num1178" / "clean_opus.webm"
    dst = tmp_path / "out.wav"
    _decode_to_wav_16k_mono(str(src), str(dst))

    with wave.open(str(dst)) as w:
        assert w.getnchannels() == 1
        assert w.getframerate() == 16000
        assert w.getsampwidth() == 2
        # A readable frame count is the whole point: it is what gives pyannote
        # a non-None duration.
        assert w.getnframes() > 0


class _FakeAnnotation:
    """Minimal stand-in for pyannote.core.Annotation."""

    def itertracks(self, yield_label=False):  # noqa: ARG002 - signature parity
        return iter(())


class _FakeDiarizeOutput:
    """pyannote.audio 4.x wraps the Annotation instead of returning it."""

    def __init__(self, annotation):
        self.speaker_diarization = annotation
        self.exclusive_speaker_diarization = annotation


def test_as_annotation_accepts_bare_annotation():
    """pyannote 3.x returned the Annotation directly."""
    ann = _FakeAnnotation()
    assert diarization._as_annotation(ann) is ann


def test_as_annotation_unwraps_diarize_output():
    """NUM-1182: pyannote 4.x returns DiarizeOutput.

    Calling `.itertracks` on the wrapper raised AttributeError, which
    meeting_pipeline swallowed as an all-Speaker-1 fall-open — the same
    symptom as a missing token, a stale kwarg and an unreadable duration.
    """
    ann = _FakeAnnotation()
    assert diarization._as_annotation(_FakeDiarizeOutput(ann)) is ann


def test_as_annotation_raises_on_unknown_shape():
    """A third output shape must fail loudly, not degrade to one speaker."""
    with pytest.raises(RuntimeError, match="shape changed again"):
        diarization._as_annotation(object())
