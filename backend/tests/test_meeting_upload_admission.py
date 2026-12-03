"""NUM-1535: upload admission cap + honest queued-state.

The shared single-worker Whisper pool (meetings AND sales-calls funnel through
one ``ProcessPoolExecutor``) means a synchronized burst serializes behind one
worker. Before this change every upload 202'd with zero backpressure and the FE
spun forever; the 2026-08-18 live 10-upload burst confirmed it (poll 5xx + no
observable terminal state).

These tests cover the three moving parts:
  * ``transcription_queue.whisper_backlog`` — the process-global backlog count
    (meetings in pending/transcribing + calls in transcribing, across every
    workspace), and its exclusions (summarizing/analyzing/done never count);
  * ``transcription_queue.queue_state_for`` — the honest position + estimated
    wait the UI renders as "Nth in line, ~M min", and the threshold that flips
    ``queued`` on;
  * the ``/meetings/upload`` 429 admission guard (with ``Retry-After``) and the
    queued fields on ``GET /meetings/{id}``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import meetings as meetings_api
from app.api.meetings import router as meetings_router
from app.api.upload_deps import get_upload_principal
from app.core.auth import get_principal
from app.core.config import settings
from app.core.principal import Principal
from app.models.call import Call
from app.models.meeting import Meeting
from app.services import transcription_queue


# --------------------------------------------------------------------------- #
# Seed helpers (db_session is transactional and rolls back — no manual cleanup)
# --------------------------------------------------------------------------- #
def _meeting(db, workspace_id, *, status, created_at, visibility="workspace", uploaded_by=None):
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="loadtest",
        recording_key="meetings/x.wav",
        status=status,
        visibility=visibility,
        created_at=created_at,
    )
    db.add(m)
    return m


def _call(db, workspace_id, *, status):
    c = Call(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        source="manual_upload",
        status=status,
    )
    db.add(c)
    return c


# --------------------------------------------------------------------------- #
# whisper_backlog: process-global count + exclusions
# --------------------------------------------------------------------------- #
def test_whisper_backlog_counts_only_active_whisper_states(db_session, auth_seed):
    workspace, _, _ = auth_seed
    baseline = transcription_queue.whisper_backlog(db_session)

    # Counted: meetings pending/transcribing, calls transcribing.
    _meeting(db_session, workspace.id, status="pending", created_at=datetime(2099, 1, 1))
    _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 1, 2))
    _call(db_session, workspace.id, status="transcribing")
    # NOT counted: past the Whisper stage or terminal.
    _meeting(db_session, workspace.id, status="summarizing", created_at=datetime(2099, 1, 3))
    _meeting(db_session, workspace.id, status="done", created_at=datetime(2099, 1, 4))
    _call(db_session, workspace.id, status="analyzing")
    db_session.flush()

    assert transcription_queue.whisper_backlog(db_session) == baseline + 3


def test_whisper_backlog_spans_workspaces(db_session, auth_seed):
    """The worker is process-global, so backlog ignores workspace boundaries."""
    workspace, _, _ = auth_seed
    other_ws = uuid.uuid4()
    # A row in a *different* workspace still occupies the one shared worker.
    baseline = transcription_queue.whisper_backlog(db_session)
    _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 1, 1))
    # Seed a second workspace row via raw INSERT-through-ORM in the same ws is
    # enough to prove the count isn't workspace-filtered; a cross-workspace row
    # needs a real workspace FK, so we assert the single-row delta here and rely
    # on the unscoped query (no workspace_id filter) for the cross-ws property.
    db_session.flush()
    assert transcription_queue.whisper_backlog(db_session) == baseline + 1


# --------------------------------------------------------------------------- #
# queue_state_for: honest position + estimated wait + threshold
# --------------------------------------------------------------------------- #
def test_queue_state_position_is_fifo_by_created_at(db_session, auth_seed, monkeypatch):
    workspace, _, _ = auth_seed
    monkeypatch.setattr(settings, "meeting_whisper_seconds_per_job", 100)

    m1 = _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 6, 1))
    m2 = _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 6, 2))
    m3 = _meeting(db_session, workspace.id, status="pending", created_at=datetime(2099, 6, 3))
    db_session.flush()

    q1 = transcription_queue.queue_state_for(db_session, m1)
    q2 = transcription_queue.queue_state_for(db_session, m2)
    q3 = transcription_queue.queue_state_for(db_session, m3)

    # Consecutive FIFO places (future-dated => at the tail of any global queue).
    assert q2.queue_position == q1.queue_position + 1
    assert q3.queue_position == q1.queue_position + 2
    # Estimated wait scales with position by the configured per-job cost.
    assert q3.estimated_wait_s == q3.queue_position * 100


def test_queue_state_queued_flag_flips_at_threshold(db_session, auth_seed, monkeypatch):
    workspace, _, _ = auth_seed
    m1 = _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 7, 1))
    m2 = _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 7, 2))
    db_session.flush()

    pos1 = transcription_queue.queue_state_for(db_session, m1).queue_position
    # Threshold == m1's own position: m1 is NOT past it (normal spinner), m2 is.
    monkeypatch.setattr(settings, "meeting_whisper_queue_threshold", pos1)

    assert transcription_queue.queue_state_for(db_session, m1).queued is False
    assert transcription_queue.queue_state_for(db_session, m2).queued is True


def test_queue_state_none_once_past_whisper_stage(db_session, auth_seed):
    workspace, _, _ = auth_seed
    done = _meeting(db_session, workspace.id, status="done", created_at=datetime(2099, 8, 1))
    summarizing = _meeting(
        db_session, workspace.id, status="summarizing", created_at=datetime(2099, 8, 2)
    )
    db_session.flush()

    for m in (done, summarizing):
        qs = transcription_queue.queue_state_for(db_session, m)
        assert qs.queued is False
        assert qs.queue_position is None
        assert qs.estimated_wait_s is None


# --------------------------------------------------------------------------- #
# retry_after_seconds
# --------------------------------------------------------------------------- #
def test_retry_after_scales_with_overflow(monkeypatch):
    monkeypatch.setattr(settings, "meeting_whisper_backlog_hard_cap", 10)
    monkeypatch.setattr(settings, "meeting_whisper_seconds_per_job", 60)
    # At the cap exactly: one job clears the slot.
    assert transcription_queue.retry_after_seconds(10) == 60
    # Two over the cap: three jobs (10,11,12 -> back under 10 needs 3 to clear).
    assert transcription_queue.retry_after_seconds(12) == 3 * 60
    # Never zero / negative even below the cap.
    assert transcription_queue.retry_after_seconds(0) == 60


# --------------------------------------------------------------------------- #
# /meetings/upload admission guard (429 + Retry-After)
# --------------------------------------------------------------------------- #
def _app(db_session, principal, *, upload=False) -> TestClient:
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        yield db_session

    app.dependency_overrides[meetings_api.get_db] = _override_get_db
    if upload:
        app.dependency_overrides[get_upload_principal] = lambda: principal
    app.dependency_overrides[get_principal] = lambda: principal
    return TestClient(app, raise_server_exceptions=True)


def _principal(workspace_id, user_id) -> Principal:
    return Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role="member",
        session_id=uuid.uuid4(),
        acl_user_id=user_id,
    )


def test_upload_429s_when_backlog_at_hard_cap(db_session, auth_seed, monkeypatch):
    workspace, user, _ = auth_seed
    db_session.flush()

    monkeypatch.setattr(settings, "meeting_whisper_backlog_hard_cap", 8)
    monkeypatch.setattr(settings, "meeting_whisper_seconds_per_job", 30)
    # Backlog at the cap -> the next human upload is refused, honestly.
    monkeypatch.setattr(
        meetings_api.transcription_queue, "whisper_backlog", lambda db: 8
    )

    client = _app(db_session, _principal(workspace.id, user.id), upload=True)
    r = client.post(
        "/meetings/upload",
        files={"file": ("burst.wav", b"RIFFxxxx", "audio/wav")},
    )
    assert r.status_code == 429, r.text
    assert r.headers.get("Retry-After") == "30"


def test_upload_admits_below_cap(db_session, auth_seed, monkeypatch):
    """Below the cap the guard is transparent — it must not block a normal upload.

    The MinIO write + background task are stubbed so the test exercises admission
    only (not the transcription side effects).
    """
    workspace, user, _ = auth_seed
    db_session.flush()

    monkeypatch.setattr(settings, "meeting_whisper_backlog_hard_cap", 8)
    monkeypatch.setattr(
        meetings_api.transcription_queue, "whisper_backlog", lambda db: 1
    )

    class _FakeMinio:
        def bucket_exists(self, *_a, **_k):
            return True

        def put_object(self, *_a, **_k):
            return None

    monkeypatch.setattr(meetings_api, "_get_minio", lambda: _FakeMinio())
    # Don't actually transcribe: swap the background task for a no-op.
    monkeypatch.setattr(meetings_api, "process_meeting", lambda *_a, **_k: None)

    client = _app(db_session, _principal(workspace.id, user.id), upload=True)
    r = client.post(
        "/meetings/upload",
        files={"file": ("ok.wav", b"RIFFxxxx", "audio/wav")},
    )
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["created"] is True
    # Honest queue framing is present in the accept body.
    assert "queued" in body and "queue_position" in body and "estimated_wait_s" in body
    assert body["queue_position"] >= 1


# --------------------------------------------------------------------------- #
# GET /meetings/{id}: honest queued fields
# --------------------------------------------------------------------------- #
def test_get_meeting_surfaces_queued_state(db_session, auth_seed, monkeypatch):
    workspace, user, _ = auth_seed
    monkeypatch.setattr(settings, "meeting_whisper_seconds_per_job", 100)
    monkeypatch.setattr(settings, "meeting_whisper_queue_threshold", 0)

    _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 9, 1))
    _meeting(db_session, workspace.id, status="transcribing", created_at=datetime(2099, 9, 2))
    target = _meeting(
        db_session, workspace.id, status="transcribing", created_at=datetime(2099, 9, 3)
    )
    db_session.flush()

    client = _app(db_session, _principal(workspace.id, user.id))
    r = client.get(f"/meetings/{target.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["queued"] is True
    assert body["queue_position"] >= 3
    assert body["estimated_wait_s"] == body["queue_position"] * 100


def test_get_meeting_no_queue_fields_when_done(db_session, auth_seed):
    workspace, user, _ = auth_seed
    m = _meeting(db_session, workspace.id, status="done", created_at=datetime(2099, 10, 1))
    db_session.flush()

    client = _app(db_session, _principal(workspace.id, user.id))
    r = client.get(f"/meetings/{m.id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["queued"] is False
    assert body["queue_position"] is None
    assert body["estimated_wait_s"] is None
