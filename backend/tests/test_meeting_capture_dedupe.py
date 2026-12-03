"""One bot capture must yield exactly ONE meeting row (NUM-1191).

LIVE INCIDENT (2026-07-23, invite `bya-gavt-oig`): the single Vexa recording
315436298988 produced two `done` meeting rows — a 241 KB partial master at
12:03 (forwarded inside the NUM-1158 finalize race) and the 2.4 MB finalized
master at 12:18, after the adapter's dedup state file regressed from 14 to 13
forwarded ids across three container restarts. The upload path minted a fresh
uuid4 per POST, so nothing on the server could tell the two apart.

These tests pin the server-side invariant: the row id is derived from the Vexa
recording id, so a re-forward lands on the same row — as a no-op when it brings
nothing new, and as an in-place heal when it brings the fuller master.

Real DB, faked MinIO + pipeline (same shape as test_meetings_rerun_delete.py).
"""

from __future__ import annotations

import io
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.meetings as meetings_api
from app.api.meetings import router as meetings_router
from app.api.upload_deps import BOT_UPLOADER_ROLE, get_upload_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting
from app.models.user import User
from app.models.workspace import Workspace

NATIVE_ID = "bya-gavt-oig"
RECORDING_ID = "315436298988"


@pytest.fixture()
def seeded():
    """An inviting workspace with a bot_invites row the capture can bind to."""
    db = SessionLocal()
    ws_ids: list = []
    try:
        ws = Workspace(
            id=uuid.uuid4(),
            name="Capture Dedupe WS",
            slug=f"cd-{uuid.uuid4().hex[:8]}",
            consent_attested=True,
            consent_copy_version="2026-05-v1",
        )
        db.add(ws)
        db.flush()
        user = User(
            id=uuid.uuid4(),
            email=f"cd-{uuid.uuid4().hex[:8]}@example.com",
            name="Capture User",
            role="rep",
            password_hash="x",
            token_version=1,
        )
        db.add(user)
        db.flush()
        native_id = f"{NATIVE_ID}-{uuid.uuid4().hex[:6]}"
        # NUM-1335: captures bind by the per-invite secret, not the native id.
        nonce = f"test-nonce-{uuid.uuid4().hex}"
        db.add(
            BotInvite(
                id=uuid.uuid4(),
                workspace_id=ws.id,
                created_by_user_id=user.id,
                session_id=uuid.uuid4().hex,
                native_meeting_id=native_id,
                capture_nonce=nonce,
                meeting_url=f"https://meet.google.com/{native_id}",
                title="Zaandata sync",
            )
        )
        db.commit()
        ws_ids = [ws.id]
        ids = {"ws": ws.id, "user": user.id, "native_id": native_id,
               "nonce": nonce,
               "recording_id": f"{RECORDING_ID}{uuid.uuid4().hex[:6]}"}
        db.close()
        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(Meeting).filter(
                    Meeting.workspace_id.in_(ws_ids)
                ).delete(synchronize_session=False)
                cleanup.query(BotInvite).filter(
                    BotInvite.workspace_id.in_(ws_ids)
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()


class _FakeMinio:
    """In-memory object store: enough to answer "how many bytes do we already
    hold for this row?", which is what decides duplicate vs better capture."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.removed: list[tuple[str, str]] = []

    def bucket_exists(self, bucket):
        return True

    def put_object(self, bucket, key, data, length=None, content_type=None):
        self.objects[(bucket, key)] = data.read() if hasattr(data, "read") else bytes(data)

    def remove_object(self, bucket, key):
        self.objects.pop((bucket, key), None)
        self.removed.append((bucket, key))

    def stat_object(self, bucket, key):
        if (bucket, key) not in self.objects:
            raise RuntimeError("NoSuchKey")
        return type("Stat", (), {"size": len(self.objects[(bucket, key)])})()


@pytest.fixture()
def fakes(monkeypatch):
    fake_minio = _FakeMinio()
    monkeypatch.setattr(meetings_api, "_get_minio", lambda: fake_minio)
    enqueued: list = []
    monkeypatch.setattr(meetings_api, "process_meeting", lambda *a: enqueued.append(a))
    return {"minio": fake_minio, "enqueued": enqueued}


def _bot_client(workspace_id, user_id) -> TestClient:
    """A client authenticated as the capture bot (the pull adapter's token)."""
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_upload_principal] = lambda: Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role=BOT_UPLOADER_ROLE,
        session_id=uuid.uuid4(),
    )
    return TestClient(app)


def _human_client(workspace_id, user_id) -> TestClient:
    """A normal signed-in member (no bot role) hitting the same upload route."""
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_upload_principal] = lambda: Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role="member",
        session_id=uuid.uuid4(),
    )
    return TestClient(app)


def _upload(client, seeded, body: bytes, *, recording_id: str | None = "use-seeded"):
    params = {"title": f"Numi Notetaker — meeting {seeded['recording_id']}",
              "native_meeting_id": seeded["native_id"],
              "capture_nonce": seeded["nonce"]}
    if recording_id == "use-seeded":
        recording_id = seeded["recording_id"]
    if recording_id is not None:
        params["recording_id"] = recording_id
    return client.post(
        "/meetings/upload",
        params=params,
        files={"file": ("capture.webm", io.BytesIO(body), "audio/webm")},
    )


def _rows_for(workspace_id) -> list[Meeting]:
    db = SessionLocal()
    try:
        with with_unscoped():
            return db.query(Meeting).filter(Meeting.workspace_id == workspace_id).all()
    finally:
        db.close()


def test_reforwarded_capture_does_not_create_a_second_row(seeded, fakes):
    """The exact incident shape: the same recording forwarded twice."""
    client = _bot_client(seeded["ws"], seeded["user"])
    body = b"\x1a\x45\xdf\xa3" + b"a" * 2000

    first = _upload(client, seeded, body)
    assert first.status_code == 202
    assert first.json()["created"] is True

    second = _upload(client, seeded, body)
    assert second.status_code == 202
    assert second.json()["created"] is False
    assert second.json()["meeting_id"] == first.json()["meeting_id"]

    assert len(_rows_for(seeded["ws"])) == 1
    # The duplicate costs no transcription run either.
    assert len(fakes["enqueued"]) == 1


def test_finalized_master_heals_the_partial_row_in_place(seeded, fakes):
    """241 KB partial first, 2.4 MB finalized master second (the live 12:03 ->
    12:18 sequence): one row, now holding the full capture, re-processed."""
    client = _bot_client(seeded["ws"], seeded["user"])
    partial = _upload(client, seeded, b"\x1a\x45\xdf\xa3" + b"p" * 240)
    mid = partial.json()["meeting_id"]

    full = _upload(client, seeded, b"\x1a\x45\xdf\xa3" + b"f" * 2400)
    assert full.status_code == 202
    assert full.json()["meeting_id"] == mid
    assert full.json()["created"] is True  # new work, same row

    rows = _rows_for(seeded["ws"])
    assert len(rows) == 1
    assert rows[0].status == "transcribing"
    stored = fakes["minio"].objects[("call-recordings", rows[0].recording_key)]
    assert len(stored) == 2404  # the finalized master won
    assert len(fakes["enqueued"]) == 2


def test_capture_failure_then_real_upload_share_one_row(seeded, fakes):
    """A refused capture (NUM-1176 `no_speech` row) that later uploads for real
    must heal that row, not sit next to it."""
    client = _bot_client(seeded["ws"], seeded["user"])
    failed = client.post(
        "/meetings/capture-failed",
        json={
            "native_meeting_id": seeded["native_id"],
            "capture_nonce": seeded["nonce"],
            "recording_id": seeded["recording_id"],
            "reason": "No audio captured (-91.0 dBFS).",
        },
    )
    assert failed.status_code == 200
    assert failed.json()["status"] == "no_speech"

    good = _upload(client, seeded, b"\x1a\x45\xdf\xa3" + b"g" * 5000)
    assert good.json()["meeting_id"] == failed.json()["meeting_id"]

    rows = _rows_for(seeded["ws"])
    assert len(rows) == 1
    assert rows[0].status == "transcribing"
    assert rows[0].error_reason is None


def test_repeat_failure_report_is_still_idempotent(seeded, fakes):
    client = _bot_client(seeded["ws"], seeded["user"])
    payload = {
        "native_meeting_id": seeded["native_id"],
        "capture_nonce": seeded["nonce"],
        "recording_id": seeded["recording_id"],
    }
    first = client.post("/meetings/capture-failed", json=payload)
    second = client.post("/meetings/capture-failed", json=payload)
    assert second.json()["created"] is False
    assert second.json()["meeting_id"] == first.json()["meeting_id"]
    assert len(_rows_for(seeded["ws"])) == 1


def test_uploads_without_a_recording_id_are_unchanged(seeded, fakes):
    """A human upload has no Vexa recording id and keeps the old behaviour:
    every upload is its own meeting."""
    client = _bot_client(seeded["ws"], seeded["user"])
    body = b"\x1a\x45\xdf\xa3" + b"h" * 100
    a = _upload(client, seeded, body, recording_id=None)
    b = _upload(client, seeded, body, recording_id=None)
    assert a.json()["meeting_id"] != b.json()["meeting_id"]
    assert len(_rows_for(seeded["ws"])) == 2


def test_human_upload_cannot_address_a_capture_row(seeded, fakes):
    """The row lookup is unscoped by necessity (a capture belongs to the
    INVITING workspace). A human session passing a recording_id must therefore
    never reach an existing capture row — it always gets a fresh meeting."""
    bot = _bot_client(seeded["ws"], seeded["user"])
    landed = _upload(bot, seeded, b"\x1a\x45\xdf\xa3" + b"c" * 4000)

    human = _human_client(seeded["ws"], seeded["user"])
    r = _upload(human, seeded, b"\x1a\x45\xdf\xa3" + b"z" * 9000)
    assert r.status_code == 202
    assert r.json()["meeting_id"] != landed.json()["meeting_id"]

    rows = {str(m.id): m for m in _rows_for(seeded["ws"])}
    assert len(rows) == 2
    # The bot's capture is untouched by the human upload.
    bot_row = rows[landed.json()["meeting_id"]]
    assert len(fakes["minio"].objects[("call-recordings", bot_row.recording_key)]) == 4004


def test_superseded_capture_object_is_not_orphaned(seeded, fakes):
    """A replacement stored under a different extension must not leave the old
    audio behind — a later hard-delete (NUM-1160) only purges the key on the
    row, so an orphan would survive a "delete my recording"."""
    client = _bot_client(seeded["ws"], seeded["user"])
    params = {"native_meeting_id": seeded["native_id"], "capture_nonce": seeded["nonce"],
              "recording_id": seeded["recording_id"]}
    first = client.post(
        "/meetings/upload", params=params,
        files={"file": ("capture.wav", io.BytesIO(b"RIFF" + b"p" * 200), "audio/wav")},
    )
    assert first.status_code == 202
    old_key = _rows_for(seeded["ws"])[0].recording_key

    second = client.post(
        "/meetings/upload", params=params,
        files={"file": ("capture.webm", io.BytesIO(b"\x1a\x45\xdf\xa3" + b"f" * 4000), "audio/webm")},
    )
    assert second.json()["meeting_id"] == first.json()["meeting_id"]

    rows = _rows_for(seeded["ws"])
    assert len(rows) == 1
    assert rows[0].recording_key != old_key
    assert ("call-recordings", old_key) in fakes["minio"].removed
    assert ("call-recordings", old_key) not in fakes["minio"].objects


def test_dedupe_works_across_the_token_workspace_boundary(seeded, fakes):
    """Production shape: the bot's token belongs to the Acme QA workspace while
    the capture row lives in the INVITING one. The re-forward must still find
    and update that row across the boundary — if scoping blocked the update we
    would silently be back to two rows."""
    db = SessionLocal()
    try:
        token_ws = Workspace(
            id=uuid.uuid4(),
            name="Bot Token WS",
            slug=f"bt-{uuid.uuid4().hex[:8]}",
            consent_attested=True,
            consent_copy_version="2026-05-v1",
        )
        db.add(token_ws)
        db.commit()
        token_ws_id = token_ws.id
    finally:
        db.close()

    # The bot authenticates in its OWN workspace; the invite lives in another.
    client = _bot_client(token_ws_id, seeded["user"])
    first = _upload(client, seeded, b"\x1a\x45\xdf\xa3" + b"p" * 300)
    assert first.status_code == 202

    rows = _rows_for(seeded["ws"])
    assert len(rows) == 1, "capture must land in the inviting workspace (NUM-1176)"
    assert _rows_for(token_ws_id) == [], "never in the token's workspace"

    second = _upload(client, seeded, b"\x1a\x45\xdf\xa3" + b"f" * 6000)
    assert second.json()["meeting_id"] == first.json()["meeting_id"]

    rows = _rows_for(seeded["ws"])
    assert len(rows) == 1
    assert len(fakes["minio"].objects[("call-recordings", rows[0].recording_key)]) == 6004
