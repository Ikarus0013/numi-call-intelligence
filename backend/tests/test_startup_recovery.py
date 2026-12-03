"""NUM-1536: startup sweep for pipeline rows orphaned by an API restart.

Simulates the live 2026-08-19 incident: the 09:10 staging deploy restarted the
API while the 08:43 ten-upload burst was mid-pipeline, and 7 meetings sat in
`transcribing` forever — the in-process executor died with the container and
nothing re-examined the rows on boot. Consequences under test:

  * orphans inflate the NUM-1535 DB-derived ``whisper_backlog()`` forever
    (spurious queue positions / 429s for NEW uploads);
  * ``/meetings/{id}/rerun`` 409s on the busy status, so the escape hatch is
    deadlocked;
  * the sweep (`startup_recovery.sweep_orphaned_pipeline_rows`, called from
    the app lifespan) requeues exactly the interrupted rows, after which the
    backlog and /rerun reflect reality again.

The requeued pipelines themselves are stubbed — transcription side effects are
`test_meeting_pipeline`'s job; these tests exercise selection, ordering, and
the recovery contract.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import meetings as meetings_api
from app.api.meetings import router as meetings_router
from app.core.auth import get_principal
from app.core.principal import Principal
from app.models.call import Call
from app.models.meeting import Meeting
from app.services import (
    meeting_pipeline,
    startup_recovery,
    transcription,
    transcription_queue,
)


# --------------------------------------------------------------------------- #
# Seed helpers (db_session is transactional and rolls back — no manual cleanup)
# --------------------------------------------------------------------------- #
def _meeting(db, workspace_id, *, status, created_at):
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        title="orphan",
        recording_key="meetings/x.wav",
        status=status,
        visibility="workspace",
        created_at=created_at,
    )
    db.add(m)
    return m


def _call(db, workspace_id, *, status, created_at=None):
    c = Call(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        source="manual_upload",
        status=status,
    )
    if created_at is not None:
        c.created_at = created_at
    db.add(c)
    return c


async def _drain_recovery_tasks():
    # Tasks discard themselves from the registry on completion — gather a copy.
    await asyncio.gather(*list(startup_recovery._recovery_tasks))


@pytest.fixture()
def _stub_pipelines(monkeypatch):
    """Replace both real pipelines with recorders; returns the recorded ids.

    The sweep imports the pipeline functions at call time, so patching the
    module attributes is enough. Also stubs ``meetings_api.process_meeting``
    (its module-level import) so a /rerun's background task stays inert under
    TestClient, which runs background tasks synchronously.
    """
    recovered = {"meetings": [], "calls": []}

    async def _fake_process_meeting(meeting_id, force_language=None):
        recovered["meetings"].append(meeting_id)

    async def _fake_transcribe_call(call_id):
        recovered["calls"].append(call_id)

    monkeypatch.setattr(meeting_pipeline, "process_meeting", _fake_process_meeting)
    monkeypatch.setattr(transcription, "transcribe_call", _fake_transcribe_call)
    monkeypatch.setattr(meetings_api, "process_meeting", _fake_process_meeting)
    return recovered


# --------------------------------------------------------------------------- #
# Selection: exactly the interrupted rows, in FIFO order
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_sweep_requeues_exactly_the_interrupted_rows(
    db_session, auth_seed, _stub_pipelines
):
    workspace, _, _ = auth_seed

    # A restart stranded these mid-pipeline (no task exists behind them).
    # Future-dated so they sort AFTER any committed rows in the shared test DB.
    m_first = _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 1, 1))
    m_second = _meeting(db_session, workspace.id, status="pending", created_at=datetime(2099, 1, 2))
    m_third = _meeting(db_session, workspace.id, status="summarizing", created_at=datetime(2099, 1, 3))
    c_orphan = _call(db_session, workspace.id, status="transcribing")
    # Terminal / non-executor rows must NOT be touched.
    m_done = _meeting(db_session, workspace.id, status="done", created_at=datetime(2099, 1, 4))
    m_error = _meeting(db_session, workspace.id, status="error", created_at=datetime(2099, 1, 5))
    m_silent = _meeting(db_session, workspace.id, status="no_speech", created_at=datetime(2099, 1, 6))
    c_analyzing = _call(db_session, workspace.id, status="analyzing")
    db_session.flush()

    n_meetings, n_calls = startup_recovery.sweep_orphaned_pipeline_rows(db_session)
    await _drain_recovery_tasks()

    recovered_meetings = _stub_pipelines["meetings"]
    recovered_calls = _stub_pipelines["calls"]
    # Every orphan requeued (>= because committed rows from other suites may
    # legitimately be swept too — the count covers at least ours).
    assert n_meetings >= 3 and n_calls >= 1
    assert {m_first.id, m_second.id, m_third.id} <= set(recovered_meetings)
    assert c_orphan.id in recovered_calls
    # Terminal rows untouched.
    for spared in (m_done.id, m_error.id, m_silent.id):
        assert spared not in recovered_meetings
    assert c_analyzing.id not in recovered_calls
    # FIFO by created_at: the recovered burst drains in upload order.
    assert [
        mid for mid in recovered_meetings
        if mid in {m_first.id, m_second.id, m_third.id}
    ] == [m_first.id, m_second.id, m_third.id]


# --------------------------------------------------------------------------- #
# Recovery contract: backlog and /rerun reflect reality again (AC2 + AC3)
# --------------------------------------------------------------------------- #
def _app(db_session, principal) -> TestClient:
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        yield db_session

    app.dependency_overrides[meetings_api.get_db] = _override_get_db
    app.dependency_overrides[get_principal] = lambda: principal
    return TestClient(app, raise_server_exceptions=True)


@pytest.mark.asyncio
async def test_recovered_orphan_unblocks_backlog_and_rerun(
    db_session, auth_seed, _stub_pipelines, monkeypatch
):
    workspace, user, _ = auth_seed
    baseline = transcription_queue.whisper_backlog(db_session)

    orphan = _meeting(
        db_session, workspace.id, status="transcribing", created_at=datetime(2099, 2, 1)
    )
    db_session.flush()
    orphan_id = orphan.id

    client = _app(
        db_session,
        Principal(
            user_id=user.id,
            workspace_id=workspace.id,
            role="member",
            session_id=uuid.uuid4(),
            acl_user_id=user.id,
        ),
    )

    # While orphaned: counted in the backlog forever, and the escape hatch is
    # deadlocked — /rerun 409s on the busy status.
    assert transcription_queue.whisper_backlog(db_session) == baseline + 1
    assert client.post(f"/meetings/{orphan_id}/rerun").status_code == 409

    # The sweep requeues it; the (stubbed) pipeline runs to a terminal state.
    # `error` is the worst case — even then the row must leave the queue and
    # /rerun must work again.
    async def _finish_as_error(meeting_id, force_language=None):
        row = (
            db_session.query(Meeting)
            .filter(
                Meeting.id == meeting_id,
                Meeting.workspace_id == workspace.id,
            )
            .first()
        )
        if row is not None:  # the sweep may also requeue other suites' rows
            row.status = "error"
            row.error_reason = "interrupted by restart"
            db_session.flush()

    monkeypatch.setattr(meeting_pipeline, "process_meeting", _finish_as_error)

    startup_recovery.sweep_orphaned_pipeline_rows(db_session)
    await _drain_recovery_tasks()

    db_session.refresh(orphan)
    assert orphan.status == "error"
    # AC2: the backlog no longer counts a row nothing is processing.
    assert transcription_queue.whisper_backlog(db_session) == baseline
    # AC3: the escape hatch works again (202 flips it back into the pipeline).
    assert client.post(f"/meetings/{orphan_id}/rerun").status_code == 202


# --------------------------------------------------------------------------- #
# NUM-1565: rows past the recovery age are flipped to error, not requeued
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_sweep_gives_up_on_rows_past_recovery_age(
    db_session, auth_seed, _stub_pipelines
):
    """The 4-day livelock class: a row requeued across many boots without ever
    finishing must land in `error` (re-arming /rerun) instead of being
    requeued forever."""
    workspace, _, _ = auth_seed

    stale_meeting = _meeting(
        db_session, workspace.id, status="transcribing",
        created_at=datetime(2000, 1, 1),
    )
    stale_call = _call(
        db_session, workspace.id, status="transcribing",
        created_at=datetime(2000, 1, 1),
    )
    fresh_meeting = _meeting(
        db_session, workspace.id, status="transcribing",
        created_at=datetime(2099, 1, 1),
    )
    # Terminal rows past the age must not be touched by the give-up UPDATE.
    stale_done = _meeting(
        db_session, workspace.id, status="done",
        created_at=datetime(2000, 1, 2),
    )
    db_session.flush()

    startup_recovery.sweep_orphaned_pipeline_rows(db_session)
    await _drain_recovery_tasks()

    db_session.refresh(stale_meeting)
    db_session.refresh(stale_call)
    db_session.refresh(stale_done)
    assert stale_meeting.status == "error"
    assert stale_meeting.error_reason == startup_recovery.GAVE_UP_MESSAGE
    assert stale_call.status == "error"
    assert stale_done.status == "done"
    # Gave-up rows are terminal, not requeued; fresh rows still requeue.
    assert stale_meeting.id not in _stub_pipelines["meetings"]
    assert stale_call.id not in _stub_pipelines["calls"]
    assert fresh_meeting.id in _stub_pipelines["meetings"]


# --------------------------------------------------------------------------- #
# NUM-1565: the pipeline slot serializes CPU-bound pipelines
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_pipeline_slot_serializes_pipelines(monkeypatch):
    monkeypatch.setattr(transcription, "_pipeline_slot", asyncio.Semaphore(1))
    running = 0
    peak = 0

    async def _job():
        nonlocal running, peak
        async with transcription.pipeline_slot():
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0)
            running -= 1

    await asyncio.gather(*(_job() for _ in range(5)))
    assert peak == 1


@pytest.mark.asyncio
async def test_pipeline_slot_is_noop_before_init(monkeypatch):
    # Unit tests (and any caller before init_whisper_model) must run
    # unserialized rather than crash on a missing semaphore.
    monkeypatch.setattr(transcription, "_pipeline_slot", None)
    async with transcription.pipeline_slot():
        pass


# --------------------------------------------------------------------------- #
# A failed sweep must never block boot
# --------------------------------------------------------------------------- #
def test_sweep_swallows_query_failure():
    class _BrokenSession:
        def query(self, *_a, **_k):
            raise RuntimeError("db down at boot")

    assert startup_recovery.sweep_orphaned_pipeline_rows(_BrokenSession()) == (0, 0)
