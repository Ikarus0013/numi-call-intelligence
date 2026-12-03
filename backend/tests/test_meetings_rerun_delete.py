"""Tests for the meeting re-run + hard-delete surface (NUM-1160).

Re-run re-processes a meeting's STORED recording (optionally forcing a
language — the mis-detection escape hatch), replacing the outputs in place.
Delete hard-removes the recording from MinIO AND the derived transcript/summary
row (the governance guardrail that makes retaining raw audio defensible).

Exercised end-to-end against a real DB. MinIO and the background pipeline are
faked: these tests assert the API contract (validation, idempotency guards,
workspace scoping, that a delete removes the object + row and re-run enqueues
the pipeline with the forced language), not Whisper/MinIO themselves.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.meetings as meetings_api
from app.api.meetings import router as meetings_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.meeting import Meeting
from app.models.user import User
from app.models.workspace import Workspace


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="Rerun Test WS",
        slug=f"rr-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"rr-{uuid.uuid4().hex[:8]}@example.com",
        name="Rerun User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


def _new_meeting(
    db, workspace_id, *, status="done", recording_key="meetings/x.m4a", uploaded_by=None
):
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="Q3 sync",
        recording_key=recording_key,
        status=status,
        language_detected="en",
        segments=[{"start": 0, "end": 1, "text": "hi", "speaker": "Speaker 1"}],
        summary={"summary": "old summary", "key_topics": [], "action_items": [], "decisions": []},
    )
    db.add(m)
    return m


@pytest.fixture()
def seeded():
    db = SessionLocal()
    ws_ids: list = []
    try:
        ws_a = _new_workspace(db)
        ws_b = _new_workspace(db)
        db.flush()
        user_a = _new_user(db)
        user_b = _new_user(db)
        db.commit()
        ws_ids = [ws_a.id, ws_b.id]
        ids = {"ws_a": ws_a.id, "ws_b": ws_b.id, "user_a": user_a.id, "user_b": user_b.id}
        db.close()
        yield ids
    finally:
        # Best-effort teardown; audit_events FK-pins ws/users so those survive.
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(Meeting).filter(
                    Meeting.workspace_id.in_(ws_ids)
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()


class _FakeMinio:
    """Records remove_object calls; never touches a real object store."""

    def __init__(self):
        self.removed: list[tuple[str, str]] = []
        self.raise_on_remove = False

    def remove_object(self, bucket, key):
        if self.raise_on_remove:
            raise RuntimeError("minio down")
        self.removed.append((bucket, key))


@pytest.fixture()
def fakes(monkeypatch):
    """Fake MinIO + capture background pipeline enqueues."""
    fake_minio = _FakeMinio()
    monkeypatch.setattr(meetings_api, "_get_minio", lambda: fake_minio)

    enqueued: list[tuple] = []

    def _fake_process(*args):
        enqueued.append(args)

    monkeypatch.setattr(meetings_api, "process_meeting", _fake_process)
    return {"minio": fake_minio, "enqueued": enqueued}


def _make_client(workspace_id, user_id) -> TestClient:
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=user_id,
            workspace_id=workspace_id,
            role="member",
            session_id=uuid.uuid4(),
            # A real JWT principal always carries its own ACL identity (NUM-1362);
            # the read surface (NUM-1360) filters meetings by it.
            acl_user_id=user_id,
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def _seed_meeting(workspace_id, uploaded_by=None, **kw):
    db = SessionLocal()
    try:
        with with_unscoped():
            m = _new_meeting(db, workspace_id, uploaded_by=uploaded_by, **kw)
            db.commit()
            return m.id
    finally:
        db.close()


# --- re-run ----------------------------------------------------------------


def test_rerun_forces_language_and_enqueues(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"], uploaded_by=seeded["user_a"])
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.post(f"/meetings/{mid}/rerun", json={"language": "nl"})
    assert r.status_code == 202
    assert r.json()["status"] == "transcribing"

    # Pipeline enqueued with the forced language threaded through.
    assert fakes["enqueued"] == [(mid, "nl")]

    # Status flipped so a concurrent re-run is rejected; prior outputs preserved.
    got = client.get(f"/meetings/{mid}").json()
    assert got["status"] == "transcribing"
    assert got["summary"]["summary"] == "old summary"


def test_rerun_auto_detect_when_no_language(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"])
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.post(f"/meetings/{mid}/rerun", json={})
    assert r.status_code == 202
    assert fakes["enqueued"] == [(mid, None)]  # None = auto-detect


def test_rerun_rejects_unsupported_language(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"])
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.post(f"/meetings/{mid}/rerun", json={"language": "fr"})
    assert r.status_code == 422
    assert fakes["enqueued"] == []  # nothing enqueued on a bad language


def test_rerun_conflicts_when_already_processing(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"], status="summarizing")
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.post(f"/meetings/{mid}/rerun", json={"language": "en"})
    assert r.status_code == 409
    assert fakes["enqueued"] == []


def test_rerun_is_workspace_scoped(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"])
    client_b = _make_client(seeded["ws_b"], seeded["user_b"])

    r = client_b.post(f"/meetings/{mid}/rerun", json={"language": "en"})
    assert r.status_code == 404
    assert fakes["enqueued"] == []


# --- delete ----------------------------------------------------------------


def test_delete_hard_removes_object_and_row(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"], recording_key="meetings/gone.m4a")
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.delete(f"/meetings/{mid}")
    assert r.status_code == 204

    # Recording removed from MinIO...
    assert ("call-recordings", "meetings/gone.m4a") in fakes["minio"].removed
    # ...and the row (transcript + summary) is gone.
    assert client.get(f"/meetings/{mid}").status_code == 404


def test_delete_removes_row_even_if_minio_fails(seeded, fakes):
    """A MinIO hiccup must not strand the derived transcript/summary the user
    asked to purge — the row is still deleted (object key kept in the audit)."""
    fakes["minio"].raise_on_remove = True
    mid = _seed_meeting(seeded["ws_a"])
    client = _make_client(seeded["ws_a"], seeded["user_a"])

    r = client.delete(f"/meetings/{mid}")
    assert r.status_code == 204
    assert client.get(f"/meetings/{mid}").status_code == 404


def test_delete_is_workspace_scoped(seeded, fakes):
    mid = _seed_meeting(seeded["ws_a"], uploaded_by=seeded["user_a"])
    client_b = _make_client(seeded["ws_b"], seeded["user_b"])

    r = client_b.delete(f"/meetings/{mid}")
    assert r.status_code == 404
    # A's meeting survives B's 404.
    client_a = _make_client(seeded["ws_a"], seeded["user_a"])
    assert client_a.get(f"/meetings/{mid}").status_code == 200
    assert fakes["minio"].removed == []
