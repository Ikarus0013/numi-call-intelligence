"""Unit tests for the meeting chunker (NUM-1378).

``chunk_segments`` is pure logic — no DB, no network. Covers the passage
boundaries, span/speaker provenance, and the speaker-name overlay that feed the
Chat retrieval corpus (NUM-1366).

The ``chunk_and_embed_meeting`` tests at the bottom pin NUM-1703's ordering
guarantee: no destructive write may happen before the embed call succeeds. They
use a recording fake Session rather than a live DB, because what is under test
is the *order* of operations on the session, not the SQL itself.
"""

import uuid

import pytest

from app.services import meeting_chunker
from app.services.meeting_chunker import chunk_segments


def _seg(start, end, text, speaker="Speaker 1"):
    return {"start": start, "end": end, "text": text, "speaker": speaker}


def test_single_speaker_short_meeting_is_one_chunk():
    segs = [
        _seg(0.0, 2.0, "Hello everyone."),
        _seg(2.0, 4.0, "Let us begin."),
    ]
    chunks = chunk_segments(segs)
    assert len(chunks) == 1
    c = chunks[0]
    assert c.ordinal == 0
    assert c.ts_start == 0.0
    assert c.ts_end == 4.0
    assert c.speaker == "Speaker 1"
    assert c.text == "[Speaker 1] Hello everyone.\n[Speaker 1] Let us begin."


def test_empty_and_whitespace_segments_are_skipped():
    segs = [
        _seg(0.0, 1.0, "  "),
        _seg(1.0, 2.0, ""),
        _seg(2.0, 3.0, "Real line."),
        {"start": 3.0, "end": 4.0, "text": None, "speaker": "Speaker 1"},
    ]
    chunks = chunk_segments(segs)
    assert len(chunks) == 1
    assert chunks[0].text == "[Speaker 1] Real line."
    assert chunks[0].ts_start == 2.0
    assert chunks[0].ts_end == 3.0


def test_mixed_speakers_in_one_passage_yield_none_speaker():
    segs = [
        _seg(0.0, 1.0, "Question?", speaker="Speaker 1"),
        _seg(1.0, 2.0, "Answer.", speaker="Speaker 2"),
    ]
    chunks = chunk_segments(segs)
    assert len(chunks) == 1
    assert chunks[0].speaker is None


def test_char_cap_splits_into_ordered_chunks_with_spans():
    # Each line ~30 chars; a small cap forces a flush between them.
    segs = [
        _seg(0.0, 5.0, "A" * 40, speaker="Speaker 1"),
        _seg(5.0, 9.0, "B" * 40, speaker="Speaker 1"),
    ]
    chunks = chunk_segments(segs, max_chars=50)
    assert len(chunks) == 2
    assert [c.ordinal for c in chunks] == [0, 1]
    assert chunks[0].ts_start == 0.0 and chunks[0].ts_end == 5.0
    assert chunks[1].ts_start == 5.0 and chunks[1].ts_end == 9.0


def test_single_overlong_line_becomes_its_own_chunk():
    segs = [_seg(0.0, 3.0, "X" * 5000)]
    chunks = chunk_segments(segs, max_chars=100)
    assert len(chunks) == 1
    assert chunks[0].text.endswith("X" * 10)  # not truncated


def test_speaker_name_overlay_is_applied():
    segs = [_seg(0.0, 2.0, "Hi.", speaker="Speaker 1")]
    chunks = chunk_segments(segs, speaker_names={"Speaker 1": "Ruben"})
    assert chunks[0].speaker == "Ruben"
    assert chunks[0].text == "[Ruben] Hi."


def test_blank_overlay_name_falls_back_to_neutral_label():
    segs = [_seg(0.0, 2.0, "Hi.", speaker="Speaker 1")]
    chunks = chunk_segments(segs, speaker_names={"Speaker 1": "  "})
    assert chunks[0].speaker == "Speaker 1"


def test_missing_speaker_produces_unprefixed_text():
    segs = [{"start": 0.0, "end": 1.0, "text": "No speaker here."}]
    chunks = chunk_segments(segs)
    assert chunks[0].speaker is None
    assert chunks[0].text == "No speaker here."


def test_none_segments_returns_empty():
    assert chunk_segments(None) == []
    assert chunk_segments([]) == []


class _RecordingSession:
    """Records the sequence of session operations, in order, as verb strings."""

    def __init__(self):
        self.ops: list[str] = []

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.ops.append("DELETE" if "DELETE" in sql else "INSERT")

    def commit(self):
        self.ops.append("COMMIT")

    def rollback(self):
        self.ops.append("ROLLBACK")


def _long_meeting_segments(n_chunks: int):
    """Segments that chunk into roughly ``n_chunks`` passages."""
    line = "Das ist ein ganzer Satz aus einem echten Verkaufsgespräch. " * 18
    return [_seg(float(i), float(i + 1), line) for i in range(n_chunks)]


def _ids():
    return {"workspace_id": uuid.uuid4(), "meeting_id": uuid.uuid4()}


def test_failed_embed_does_not_delete_existing_chunks(monkeypatch):
    """NUM-1703: the old corpus must survive an embed failure.

    Before the fix the DELETE ran first, so an over-cap rejection on a long
    meeting left the meeting with its chunks deleted and no replacement — and
    because the pipeline swallows this exception without rolling back, its next
    commit made that deletion permanent.
    """

    def _boom(texts):
        # Verbatim from the live server (proof run 41920698161): TEI answers
        # 422/Validation, not 413.
        raise RuntimeError("422 batch size 81 > maximum allowed batch size 32")

    monkeypatch.setattr(meeting_chunker, "embed_texts", _boom)
    db = _RecordingSession()

    with pytest.raises(RuntimeError, match="maximum allowed batch size"):
        meeting_chunker.chunk_and_embed_meeting(
            db, segments=_long_meeting_segments(81), **_ids()
        )

    # Nothing destructive was attempted, and no dirty transaction is handed
    # back to a caller whose own later commit would flush it.
    assert db.ops == []


def test_failed_insert_rolls_back_the_delete(monkeypatch):
    """A DB-side failure after the DELETE must not ride on a caller's commit."""
    monkeypatch.setattr(
        meeting_chunker, "embed_texts", lambda texts: [[0.0] * 1024 for _ in texts]
    )

    db = _RecordingSession()
    original_execute = db.execute

    def _fail_on_insert(stmt, params=None):
        original_execute(stmt, params)
        if db.ops[-1] == "INSERT":
            raise RuntimeError("pgvector dim mismatch")

    db.execute = _fail_on_insert

    with pytest.raises(RuntimeError, match="dim mismatch"):
        meeting_chunker.chunk_and_embed_meeting(
            db, segments=_long_meeting_segments(3), **_ids()
        )

    assert db.ops == ["DELETE", "INSERT", "ROLLBACK"]
    assert "COMMIT" not in db.ops


def test_successful_long_meeting_inserts_every_chunk(monkeypatch):
    """The >32-chunk case now reaches the DB with one row per passage."""
    seen: list[int] = []

    def _embed(texts):
        seen.append(len(texts))
        return [[float(i)] * 1024 for i in range(len(texts))]

    monkeypatch.setattr(meeting_chunker, "embed_texts", _embed)
    db = _RecordingSession()

    segments = _long_meeting_segments(81)
    expected = len(chunk_segments(segments))
    assert expected > 32, "fixture must exceed TEI's max_client_batch_size"

    n = meeting_chunker.chunk_and_embed_meeting(db, segments=segments, **_ids())

    assert n == expected
    assert seen == [expected]
    assert db.ops == ["DELETE"] + ["INSERT"] * expected + ["COMMIT"]


def test_transcriptless_rerun_still_clears_stale_chunks(monkeypatch):
    """A meeting that lost its transcript must not keep old vectors searchable."""
    monkeypatch.setattr(
        meeting_chunker, "embed_texts", lambda texts: [[0.0] * 1024 for _ in texts]
    )
    db = _RecordingSession()

    assert meeting_chunker.chunk_and_embed_meeting(db, segments=[], **_ids()) == 0
    assert db.ops == ["DELETE", "COMMIT"]
