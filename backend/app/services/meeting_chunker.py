"""Chunk + embed meetings into the ``meeting_chunks`` vector corpus (NUM-1378).

The retrieval prerequisite for Chat (NUM-1366): a meeting's diarized segments
are grouped into short attribution-prefixed passages, each embedded on the
in-EU bge-m3 server (``embeddings.embed_texts``) and stored with its span +
speaker so the flagship can run bge-m3 top-k and cite the exact moment back.

Design:
- ``chunk_segments`` is PURE (no DB, no network) so the passage boundaries are
  unit-testable and deterministic. Everything I/O lives in
  ``chunk_and_embed_meeting``.
- The embed call is SYNCHRONOUS (``embed_texts`` is blocking httpx). The async
  meeting pipeline wraps this whole function in ``asyncio.to_thread`` so it
  never blocks the event loop; the sync backfill script calls it directly.
- Re-chunking is idempotent: delete-then-insert on ``meeting_id`` so a meeting
  re-run never leaves stale or duplicated vectors retrievable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Iterable

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.services.embeddings import embed_texts

# Passage size cap in characters. bge-m3 handles long context, but shorter
# passages give sharper retrieval granularity and tighter citations (a user
# clicks through to a moment, not a five-minute stretch). ~1000 chars ≈ a few
# spoken sentences.
MAX_CHUNK_CHARS = 1000


@dataclass(frozen=True)
class Chunk:
    """One embeddable passage of a meeting, with the provenance to cite it."""

    ordinal: int
    ts_start: float | None
    ts_end: float | None
    speaker: str | None
    text: str


def _resolve_speaker(label: str | None, speaker_names: dict | None) -> str | None:
    """Map a neutral ``Speaker N`` label onto the user's name overlay if set."""
    if not label:
        return None
    if speaker_names and label in speaker_names:
        name = (speaker_names.get(label) or "").strip()
        if name:
            return name
    return label


def chunk_segments(
    segments: Iterable[dict[str, Any]] | None,
    *,
    speaker_names: dict | None = None,
    max_chars: int = MAX_CHUNK_CHARS,
) -> list[Chunk]:
    """Group diarized segments into attribution-prefixed passages.

    Each ``segment`` is ``{start, end, text, speaker}`` (the meetings.segments
    shape). Empty-text segments are skipped. A passage flushes when adding the
    next line would exceed ``max_chars``; ``ts_start`` is the first segment's
    start, ``ts_end`` the last segment's end, and ``speaker`` the shared speaker
    when the whole passage is one voice else ``None``.
    """
    chunks: list[Chunk] = []
    lines: list[str] = []
    cur_start: float | None = None
    cur_end: float | None = None
    speakers: set[str] = set()
    ordinal = 0
    char_count = 0

    def _flush() -> None:
        nonlocal lines, cur_start, cur_end, speakers, ordinal, char_count
        if not lines:
            return
        chunks.append(
            Chunk(
                ordinal=ordinal,
                ts_start=cur_start,
                ts_end=cur_end,
                # One voice -> that speaker; mixed -> None (spans speakers).
                speaker=next(iter(speakers)) if len(speakers) == 1 else None,
                text="\n".join(lines),
            )
        )
        ordinal += 1
        lines = []
        cur_start = None
        cur_end = None
        speakers = set()
        char_count = 0

    for seg in segments or []:
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        speaker = _resolve_speaker(seg.get("speaker"), speaker_names)
        line = f"[{speaker}] {text}" if speaker else text

        # Flush before overflowing, but never emit an empty chunk (a single
        # over-long line becomes its own chunk).
        if lines and char_count + len(line) + 1 > max_chars:
            _flush()

        lines.append(line)
        char_count += len(line) + 1
        if speaker:
            speakers.add(speaker)
        start = seg.get("start")
        end = seg.get("end")
        if start is not None and cur_start is None:
            cur_start = float(start)
        if end is not None:
            cur_end = float(end)

    _flush()
    return chunks


def chunk_and_embed_meeting(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    meeting_id: uuid.UUID,
    segments: Iterable[dict[str, Any]] | None,
    speaker_names: dict | None = None,
) -> int:
    """(Re)build the ``meeting_chunks`` rows for one meeting. Returns the count.

    Idempotent: existing rows for the meeting are deleted first, so a re-run
    replaces the corpus rather than duplicating it. Raises
    ``EmbeddingsNotConfigured`` if the in-EU embeddings server is unset (never a
    US fallback) — callers that must not fail hard (the pipeline hook) catch it.
    """
    chunks = chunk_segments(segments, speaker_names=speaker_names)

    # NUM-1703: embed BEFORE the destructive DELETE below. `embed_texts` is the
    # only step here that reaches the network and so the only one that
    # realistically fails (server down, over-cap 422, timeout). With the delete first, a
    # failed embed left the DELETE pending in the caller's session — and the
    # meeting pipeline swallows our exception without rolling back, so its next
    # `db.commit()` (the Doer write) would COMMIT the delete: the meeting lost
    # its old chunks and gained no new ones. Embedding first makes the failure a
    # true no-op. (`embed_texts([])` short-circuits without a network call.)
    vectors = embed_texts([c.text for c in chunks])

    try:
        # Always clear stale rows first (a meeting that lost its transcript on a
        # re-run must not keep old vectors searchable).
        db.execute(
            sa.text(
                "DELETE FROM meeting_chunks "
                "WHERE workspace_id = :ws AND meeting_id = :mid"
            ),
            {"ws": str(workspace_id), "mid": str(meeting_id)},
        )
        for chunk, vector in zip(chunks, vectors):
            db.execute(
                sa.text(
                    "INSERT INTO meeting_chunks "
                    "(id, workspace_id, meeting_id, ordinal, ts_start, ts_end, "
                    " speaker, text, embedding) "
                    "VALUES (:id, :ws, :mid, :ordinal, :ts_start, :ts_end, "
                    " :speaker, :text, CAST(:emb AS vector))"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "ws": str(workspace_id),
                    "mid": str(meeting_id),
                    "ordinal": chunk.ordinal,
                    "ts_start": chunk.ts_start,
                    "ts_end": chunk.ts_end,
                    "speaker": chunk.speaker,
                    "text": chunk.text,
                    "emb": str(vector),
                },
            )
        db.commit()
    except Exception:
        # Never hand a dirty session back to a caller that swallows our
        # exception — an uncommitted DELETE must not ride along on someone
        # else's later commit (NUM-1703).
        db.rollback()
        raise

    return len(chunks)
