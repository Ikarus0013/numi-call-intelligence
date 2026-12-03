"""NUM-1536: recover pipeline rows orphaned by an API restart.

Transcription/summarization runs as in-process fire-and-forget background
tasks (`process_meeting`, `transcribe_call`) that die with the container, and
nothing re-examined their rows on boot. A deploy landing mid-pipeline therefore
left rows in a non-terminal status forever — observed live on 2026-08-19 when
the 09:10 staging deploy restarted the API over the 08:43 ten-upload burst and
stranded 7 meetings in `transcribing`:

  * the meeting view polls a Whisper-state row forever (the NUM-1535 honest
    queue reports a `queue_position` no worker will ever drain);
  * the DB-derived `whisper_backlog()` counts the orphans forever, inflating
    queue positions for NEW uploads until the hard cap 429s them;
  * `/meetings/{id}/rerun` 409s on the busy status, so the user-facing escape
    hatch is deadlocked — only a hard DELETE cleared an orphan.

Recovery pick (NUM-1536 AC1): REQUEUE, not flip-to-error. The recording is
already durable in MinIO and the pipeline is idempotent re-processing of the
retained `recording_key` (NUM-1160 rerun semantics), so requeueing delivers the
finished meeting with zero user action — which matters doubly for bot captures,
where nobody is watching a spinner to tap "re-run". A swept row with no stored
recording is flipped to `error` by the pipeline itself ("no recording"), the
honest terminal state for it. Crash-loop exposure is accepted and bounded: the
pipeline converts every exception into `status="error"`, so only a failure that
kills the whole container (e.g. OOM on a poison recording) could re-trigger on
the next boot — the same exposure the original upload already had.

NUM-1565 hardening: "bounded" above turned out to be wrong — a whole-container
death IS what happened, every cycle, for 4+ days (see `_MAX_RECOVERY_AGE`).
Requeue now applies only to rows younger than the recovery age; older rows are
flipped to `error` (`GAVE_UP_MESSAGE`) so no meeting can spin forever.

Assumes the single-process deploy we actually run (one uvicorn worker,
NUM-1535): at boot, no live task can own a non-terminal row, so everything the
sweep finds is orphaned by definition. With multiple API replicas a booting
replica would requeue rows a live replica is still processing — revisit before
scaling the API horizontally.

The sweep is deliberately cheap (NUM-1536 note): one id-only SELECT per table
at boot, the same shape `transcription_queue.whisper_backlog` runs on every
upload admission check.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# NUM-1565: rows older than this are flipped to `error` instead of requeued.
# Unbounded requeueing livelocked the box for 4+ days: every boot re-spawned
# the same 19 stranded meetings, the resulting load killed the container
# before any of them finished, and the next boot started over (~hourly 502
# blips, 0 terminal states). One day of retries across many boots is ample —
# a row still non-terminal after that is not going to make it, and `error`
# re-arms the /rerun escape hatch. Compared against the naive-UTC
# `created_at` the DB stamps (server_default now()).
_MAX_RECOVERY_AGE = timedelta(hours=24)

# Shipped copy: rendered by the meeting view via `error_reason`.
GAVE_UP_MESSAGE = (
    "Processing was interrupted too many times and has been stopped. "
    "Re-running the analysis usually succeeds."
)

# Every non-terminal meeting status a restart can strand. Deliberately the same
# set as the rerun guard's `_RERUN_BUSY_STATUSES`: any status a re-run refuses
# to preempt is one only a live task may own — and right after boot there are
# no live tasks. `summarizing` does not inflate the Whisper backlog, but it is
# orphaned identically (eternal spinner + deadlocked /rerun), so it is swept
# too.
_MEETING_INTERRUPTED_STATUSES = ("pending", "transcribing", "summarizing")
# Calls go transcribing -> analyzing; only the Whisper stage runs in the
# in-process executor this sweep recovers. (`analyzing` orphans exist in
# principle, but the sales surface is unmounted by default (NUM-1520) and its
# coaching stage is outside NUM-1536's scope.)
_CALL_INTERRUPTED_STATUSES = ("transcribing",)

# Strong references to the requeued tasks: the event loop only keeps weak refs
# to tasks, so without this set a recovery task could be garbage-collected
# mid-flight.
_recovery_tasks: set[asyncio.Task] = set()


def _spawn(coro, label: str) -> None:
    task = asyncio.get_running_loop().create_task(coro, name=label)
    _recovery_tasks.add(task)
    task.add_done_callback(_recovery_tasks.discard)


def sweep_orphaned_pipeline_rows(db: Session | None = None) -> tuple[int, int]:
    """Requeue every meeting/call a previous process left mid-pipeline.

    Called once from the FastAPI lifespan, after the Whisper pool is
    initialized and before traffic is served. Returns the (meetings, calls)
    requeue counts for the boot log and tests. Never raises: a failed sweep
    must not prevent boot — the orphans then simply persist, which is exactly
    the status quo the sweep recovers from, and the next boot retries.

    ``db`` exists for tests (whose transactional session is invisible to a
    fresh ``SessionLocal``); production callers pass nothing.
    """
    from app.core.database import SessionLocal
    from app.core.scope import with_unscoped
    from app.models.call import Call
    from app.models.meeting import Meeting
    from app.services.meeting_pipeline import process_meeting
    from app.services.transcription import transcribe_call

    session = db if db is not None else SessionLocal()
    try:
        with with_unscoped():
            # NUM-1565: rows past the recovery age have already been requeued
            # across many boots without ever reaching a terminal state — stop
            # retrying and land them in the honest `error` state (which also
            # re-arms /rerun). Bulk UPDATEs, then flush/commit BEFORE the
            # requeue spawns below so the pipelines see the final statuses.
            # Naive UTC to match the naive `created_at` the DB stamps.
            cutoff = (
                datetime.now(timezone.utc).replace(tzinfo=None)
                - _MAX_RECOVERY_AGE
            )
            gave_up_meetings = (
                session.query(Meeting)
                .filter(
                    Meeting.status.in_(_MEETING_INTERRUPTED_STATUSES),
                    Meeting.created_at < cutoff,
                )
                .update(
                    {"status": "error", "error_reason": GAVE_UP_MESSAGE},
                    synchronize_session=False,
                )
            )
            gave_up_calls = (
                session.query(Call)
                .filter(
                    Call.status.in_(_CALL_INTERRUPTED_STATUSES),
                    Call.created_at < cutoff,
                )
                .update({"status": "error"}, synchronize_session=False)
            )
            if db is None:
                session.commit()
            else:
                # Tests hand in their transactional session; a commit here
                # would tear down their rollback fixture.
                session.flush()
            if gave_up_meetings or gave_up_calls:
                logger.warning(
                    "startup recovery: gave up on %d meeting(s), %d call(s) "
                    "older than %s — flipped to error instead of requeueing",
                    gave_up_meetings,
                    gave_up_calls,
                    _MAX_RECOVERY_AGE,
                )

            # FIFO by creation so a recovered burst drains in upload order —
            # the same order its queue_positions promised before the restart.
            meeting_ids = [
                mid
                for (mid,) in session.query(Meeting.id)
                .filter(
                    Meeting.status.in_(_MEETING_INTERRUPTED_STATUSES),
                    Meeting.created_at >= cutoff,
                )
                .order_by(Meeting.created_at, Meeting.id)
                .all()
            ]
            call_ids = [
                cid
                for (cid,) in session.query(Call.id)
                .filter(
                    Call.status.in_(_CALL_INTERRUPTED_STATUSES),
                    Call.created_at >= cutoff,
                )
                .order_by(Call.id)
                .all()
            ]
    except Exception:
        logger.exception(
            "startup recovery: sweep query failed; any orphaned rows persist "
            "until the next boot"
        )
        return (0, 0)
    finally:
        if db is None:
            session.close()

    for mid in meeting_ids:
        logger.warning(
            "startup recovery: requeueing meeting %s left mid-pipeline by a restart",
            mid,
        )
        _spawn(process_meeting(mid), f"recover-meeting-{mid}")
    for cid in call_ids:
        logger.warning(
            "startup recovery: requeueing call %s left mid-transcription by a restart",
            cid,
        )
        _spawn(transcribe_call(cid), f"recover-call-{cid}")

    if meeting_ids or call_ids:
        logger.warning(
            "startup recovery: requeued %d meeting(s), %d call(s)",
            len(meeting_ids),
            len(call_ids),
        )
    return (len(meeting_ids), len(call_ids))
