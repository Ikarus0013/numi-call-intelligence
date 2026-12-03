"""NUM-1535: shared Whisper backlog accounting + honest queued state.

The meeting-upload path and the sales-call path both funnel their CPU-bound
transcription through the SINGLE-worker ``ProcessPoolExecutor`` in
``services.transcription`` (``_run_in_worker``). A synchronized burst therefore
serializes behind one worker while the shared uvicorn worker gets starved — the
2026-08-18 live 10-upload burst confirmed this (NUM-1324 §5): all ten uploads
202'd with zero backpressure and the read path 5xx'd under the CPU contention.

This module gives the upload admission guard and the meeting-detail view an
HONEST view of that backlog so the API stops returning unbounded 202s and
indefinite spinners.

Design: the backlog is derived from the DATABASE, not an in-memory counter, so
it survives an API restart and cannot drift when a background task dies. A job
occupies (or is queued for) the Whisper worker exactly while its row sits in a
pre-summary transcription state:

  * meetings: ``pending`` or ``transcribing`` (once a meeting flips to
    ``summarizing`` it has left the Whisper stage — it is on the separate LLM
    box — and no longer counts);
  * calls: ``transcribing`` (calls go ``transcribing`` -> ``analyzing``).

The count spans ALL workspaces because the worker is process-global, so the
queries run under ``with_unscoped()`` (this file is registered in
``app/core/scope_allowlist.txt``). The reads are cheap indexed counts on an
enum column.

The position/wait numbers are deliberately a coarse FIFO estimate: position is
the meeting's place among meetings in a Whisper state ordered by creation, and
estimated wait is ``position * seconds_per_job``. It ignores concurrent
sales-call load and per-recording length variance, so it is an approximation
the UI frames as "~N min", not a promise.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.scope import with_unscoped
from app.models.call import Call
from app.models.meeting import Meeting

# Row states that occupy or are queued for the shared Whisper worker.
_MEETING_WHISPER_STATES = ("pending", "transcribing")
_CALL_WHISPER_STATES = ("transcribing",)


@dataclass(frozen=True)
class QueueState:
    """The honest queue framing for one meeting.

    ``queued`` is the boolean the FE keys its "in line" banner on; the position
    and estimated wait are always populated while the meeting is in a Whisper
    state (they are truthful even for a shallow queue) so the FE can render
    "3rd in line, ~N min" the moment ``queued`` flips true.
    """

    queued: bool
    queue_position: int | None
    estimated_wait_s: int | None


def whisper_backlog(db: Session) -> int:
    """Global count of jobs occupying or queued for the shared Whisper worker.

    Spans every workspace (the worker is process-global) — hence unscoped. This
    is the admission signal: a HUMAN upload is refused once this reaches the
    configured hard cap.
    """
    with with_unscoped():
        meetings = (
            db.query(func.count(Meeting.id))
            .filter(Meeting.status.in_(_MEETING_WHISPER_STATES))
            .scalar()
            or 0
        )
        calls = (
            db.query(func.count(Call.id))
            .filter(Call.status.in_(_CALL_WHISPER_STATES))
            .scalar()
            or 0
        )
    return int(meetings) + int(calls)


def estimated_wait_seconds(position: int) -> int:
    """Rough wall-clock, in seconds, until a job at ``position`` completes."""
    return max(0, position) * settings.meeting_whisper_seconds_per_job


def retry_after_seconds(backlog: int) -> int:
    """``Retry-After`` for a 429: roughly how long until the backlog drains back
    under the hard cap. Floored at one job so a client never busy-retries."""
    over = backlog - settings.meeting_whisper_backlog_hard_cap + 1
    return max(1, over) * settings.meeting_whisper_seconds_per_job


def _meeting_position(db: Session, meeting: Meeting) -> int:
    """1-based FIFO place of ``meeting`` among meetings in a Whisper state.

    Ordered by ``created_at`` then ``id`` (a stable tiebreak for rows minted in
    the same millisecond, e.g. a burst). Counts rows created strictly before
    this one, plus itself.
    """
    with with_unscoped():
        ahead = (
            db.query(func.count(Meeting.id))
            .filter(
                Meeting.status.in_(_MEETING_WHISPER_STATES),
                (Meeting.created_at < meeting.created_at)
                | (
                    (Meeting.created_at == meeting.created_at)
                    & (Meeting.id < meeting.id)
                ),
            )
            .scalar()
            or 0
        )
    return int(ahead) + 1


def queue_state_for(db: Session, meeting: Meeting) -> QueueState:
    """Honest queue framing for a meeting's current row.

    A meeting not in a Whisper state (``summarizing``/``done``/``error``/
    ``no_speech``) is not waiting on anything, so ``queued`` is False and the
    position/wait are None. In a Whisper state, position/wait are always
    populated and ``queued`` flips true once the meeting is deeper than the
    configured threshold (so a shallow 1-2 deep queue still reads as a normal
    "transcribing" spinner).
    """
    if meeting.status not in _MEETING_WHISPER_STATES:
        return QueueState(queued=False, queue_position=None, estimated_wait_s=None)
    position = _meeting_position(db, meeting)
    return QueueState(
        queued=position > settings.meeting_whisper_queue_threshold,
        queue_position=position,
        estimated_wait_s=estimated_wait_seconds(position),
    )


def projected_state_for_new_upload(db: Session, meeting_id: uuid.UUID) -> QueueState:
    """Queue framing for a freshly-committed upload, by id.

    Convenience for the upload endpoint: re-reads the row it just wrote (still
    in the identity map) so the 202 body can carry the same honest
    position/wait the FE would see on its first poll.
    """
    with with_unscoped():
        meeting = db.query(Meeting).filter(Meeting.id == meeting_id).first()
    if meeting is None:
        return QueueState(queued=False, queue_position=None, estimated_wait_s=None)
    return queue_state_for(db, meeting)
