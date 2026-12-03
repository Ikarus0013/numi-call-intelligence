"""Manual speaker-naming endpoint (NUM-1275).

`PATCH /meetings/{id}/speakers` assigns real names to the neutral "Speaker N"
acoustic labels on the upload / tab-recorder path (which has no roster signal —
NUM-1272 spike). Exercised end-to-end against a real DB: persistence,
sanitisation, clearing, unknown-label rejection, workspace scoping, and that the
overlay + roster surface back on `GET /meetings/{id}`.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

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
        name="Speaker Test WS",
        slug=f"sp-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"sp-{uuid.uuid4().hex[:8]}@example.com",
        name="Speaker User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


def _new_meeting(db, workspace_id, uploaded_by=None) -> Meeting:
    m = Meeting(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by,
        title="Roadmap sync",
        recording_key="meetings/x.m4a",
        status="done",
        language_detected="en",
        segments=[
            {"start": 0, "end": 1, "text": "hi", "speaker": "Speaker 1"},
            {"start": 1, "end": 2, "text": "yo", "speaker": "Speaker 2"},
            {"start": 2, "end": 3, "text": "ok", "speaker": "Speaker 1"},
        ],
        summary={
            "summary": "Speaker 1 opened; Speaker 2 followed.",
            "key_topics": [],
            "action_items": [
                {"text": "ship it", "owner_speaker": "Speaker 2", "verbatim_quote": "ship it"}
            ],
            "decisions": [],
        },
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
        db.flush()
        m_a = _new_meeting(db, ws_a.id, uploaded_by=user_a.id)
        m_b = _new_meeting(db, ws_b.id)
        db.commit()
        ws_ids = [ws_a.id, ws_b.id]
        ids = {
            "ws_a": ws_a.id,
            "ws_b": ws_b.id,
            "user_a": user_a.id,
            "meeting_a": m_a.id,
            "meeting_b": m_b.id,
        }
        db.close()
        yield ids
    finally:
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


def test_rename_persists_and_reflects_in_detail(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    mid = seeded["meeting_a"]

    res = client.patch(
        f"/meetings/{mid}/speakers",
        json={"speaker_names": {"Speaker 1": "Ruben", "Speaker 2": "Maria"}},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["speaker_names"] == {"Speaker 1": "Ruben", "Speaker 2": "Maria"}
    labels = {r["label"]: r["name"] for r in body["speakers"]}
    assert labels == {"Speaker 1": "Ruben", "Speaker 2": "Maria"}

    # Reflected on the detail read: overlay + roster present, segments stay raw.
    detail = client.get(f"/meetings/{mid}").json()
    assert detail["speaker_names"] == {"Speaker 1": "Ruben", "Speaker 2": "Maria"}
    assert detail["segments"][0]["speaker"] == "Speaker 1"  # canonical, applied client-side
    roster = {r["label"]: (r["name"], r["turns"]) for r in detail["speakers"]}
    assert roster["Speaker 1"] == ("Ruben", 2)
    assert roster["Speaker 2"] == ("Maria", 1)


def test_blank_name_clears_and_unknown_label_ignored(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    mid = seeded["meeting_a"]

    client.patch(
        f"/meetings/{mid}/speakers",
        json={"speaker_names": {"Speaker 1": "Ruben", "Speaker 2": "Maria"}},
    )
    # Clear Speaker 2, try to name a non-existent Speaker 9.
    res = client.patch(
        f"/meetings/{mid}/speakers",
        json={"speaker_names": {"Speaker 1": "Ruben", "Speaker 2": "", "Speaker 9": "Ghost"}},
    )
    assert res.status_code == 200
    assert res.json()["speaker_names"] == {"Speaker 1": "Ruben"}

    # Clearing everything stores None (reads back as no overlay).
    res = client.patch(f"/meetings/{mid}/speakers", json={"speaker_names": {}})
    assert res.status_code == 200
    assert res.json()["speaker_names"] is None
    assert client.get(f"/meetings/{mid}").json()["speaker_names"] is None


def test_name_is_sanitised(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    mid = seeded["meeting_a"]
    res = client.patch(
        f"/meetings/{mid}/speakers",
        json={"speaker_names": {"Speaker 1": "  Da\tniel \n"}},
    )
    assert res.status_code == 200
    assert res.json()["speaker_names"] == {"Speaker 1": "Da niel"}


def test_workspace_scoping(seeded):
    # ws_a principal cannot touch ws_b's meeting.
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    res = client.patch(
        f"/meetings/{seeded['meeting_b']}/speakers",
        json={"speaker_names": {"Speaker 1": "Intruder"}},
    )
    assert res.status_code == 404


def test_missing_meeting_404(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    res = client.patch(
        f"/meetings/{uuid.uuid4()}/speakers",
        json={"speaker_names": {"Speaker 1": "X"}},
    )
    assert res.status_code == 404
