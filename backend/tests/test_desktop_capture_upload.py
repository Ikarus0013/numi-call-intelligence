"""NUM-1617: the desktop app's capture upload must not be treated as a bot capture.

Ron's screenshot: "Upload failed — your recording is safe … upload failed (422)".
Every desktop capture hit it, deterministically. The desktop mints its own
``numi_rw_`` token (desktop/capture-token.js); ``upload_deps`` mapped *every*
write token to the ``bot_uploader`` role; and the bot branch of
``/meetings/upload`` forces ``_resolve_capture_invite()``, which fail-closes
with a 422 when no ``capture_nonce`` is present (NUM-1335). The desktop has no
invite and therefore no nonce, so the credential could never satisfy the rule.

The discriminator is ``meeting_api_tokens.upload_binding``, read off the token
row at auth time and never off the request. These tests pin both halves:

  * the bot rule is UNCHANGED — a nonce-less bot upload is still refused (that
    fail-closed rule is the NUM-1176 workspace-stealing fix);
  * a desktop-bound token takes the human path — its own workspace, a fresh
    row, no nonce — and 202s.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import meetings as meetings_api
from app.api.meetings import router as meetings_router
from app.api.upload_deps import (
    BOT_UPLOADER_ROLE,
    DESKTOP_UPLOADER_ROLE,
    get_upload_principal,
)
from app.core.api_token import (
    BINDING_INVITE_NONCE,
    BINDING_TOKEN_WORKSPACE,
    SCOPE_WRITE,
    display_prefix,
    generate_token,
    hash_token,
)
from app.core.auth import get_principal
from app.core.principal import Principal
from app.models.meeting import Meeting
from app.models.meeting_api_token import MeetingApiToken


# --------------------------------------------------------------------------- #
# Resolver: the token ROW decides the role, not the request
# --------------------------------------------------------------------------- #
def _req(auth: str) -> Request:
    return Request({"type": "http", "headers": [(b"authorization", auth.encode())]})


def _mint(db, workspace_id, owner_id, *, binding: str, name: str = "t") -> str:
    token = generate_token(SCOPE_WRITE)
    db.add(
        MeetingApiToken(
            workspace_id=workspace_id,
            name=name,
            token_prefix=display_prefix(token),
            token_hash=hash_token(token),
            scope=SCOPE_WRITE,
            upload_binding=binding,
            created_by_user_id=owner_id,
        )
    )
    db.flush()
    return token


def test_default_binding_still_resolves_to_the_bot_role(db_session, auth_seed):
    """The adapter's token (and every pre-NUM-1617 row) keeps the nonce rule."""
    workspace, user, _ = auth_seed
    token = _mint(db_session, workspace.id, user.id, binding=BINDING_INVITE_NONCE)

    principal = get_upload_principal(_req(f"Bearer {token}"), db_session)

    assert principal.role == BOT_UPLOADER_ROLE


def test_desktop_binding_resolves_to_the_desktop_role(db_session, auth_seed):
    workspace, user, _ = auth_seed
    token = _mint(db_session, workspace.id, user.id, binding=BINDING_TOKEN_WORKSPACE)

    principal = get_upload_principal(_req(f"Bearer {token}"), db_session)

    assert principal.role == DESKTOP_UPLOADER_ROLE
    # Still attributed to a real user + the token's own workspace, so the
    # meetings FK and the audit actor stay valid.
    assert principal.workspace_id == workspace.id
    assert principal.user_id == user.id


def test_desktop_binding_is_not_settable_from_the_request(db_session, auth_seed):
    """A bot-bound token cannot talk its way into the desktop role.

    The binding lives on the row; nothing in the upload request is consulted.
    """
    workspace, user, _ = auth_seed
    token = _mint(db_session, workspace.id, user.id, binding=BINDING_INVITE_NONCE)
    row = (
        db_session.query(MeetingApiToken)
        .filter(MeetingApiToken.token_hash == hash_token(token))
        .one()
    )
    assert row.upload_binding == BINDING_INVITE_NONCE
    assert get_upload_principal(_req(f"Bearer {token}"), db_session).role == (
        BOT_UPLOADER_ROLE
    )


# --------------------------------------------------------------------------- #
# /meetings/upload: the 422 repro and its fix
# --------------------------------------------------------------------------- #
def _client(db_session, principal) -> TestClient:
    app = FastAPI()
    app.include_router(meetings_router)

    def _override_get_db():
        yield db_session

    app.dependency_overrides[meetings_api.get_db] = _override_get_db
    app.dependency_overrides[get_upload_principal] = lambda: principal
    app.dependency_overrides[get_principal] = lambda: principal
    return TestClient(app, raise_server_exceptions=True)


def _principal(workspace_id, user_id, role) -> Principal:
    return Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role=role,
        session_id=uuid.uuid4(),
        acl_user_id=user_id,
    )


@pytest.fixture()
def stubbed_storage(monkeypatch):
    """MinIO + the transcription background task, stubbed to nothing."""

    class _FakeMinio:
        def bucket_exists(self, *_a, **_k):
            return True

        def put_object(self, *_a, **_k):
            return None

    monkeypatch.setattr(meetings_api, "_get_minio", lambda: _FakeMinio())
    monkeypatch.setattr(meetings_api, "process_meeting", lambda *_a, **_k: None)


def test_bot_role_without_a_nonce_is_still_refused(db_session, auth_seed, stubbed_storage):
    """The NUM-1335 fail-closed rule is load-bearing — this is the 422 Ron saw.

    Same request the desktop sends today (m4a, no nonce), made under the bot
    role: refused, and it must STAY refused for the shared adapter token.
    """
    workspace, user, _ = auth_seed
    db_session.flush()
    client = _client(db_session, _principal(workspace.id, user.id, BOT_UPLOADER_ROLE))

    r = client.post(
        "/meetings/upload",
        files={"file": ("desktop-capture.m4a", b"\x00\x00\x00\x20ftypM4A ", "audio/mp4")},
        params={"title": "Desktop capture"},
    )

    assert r.status_code == 422, r.text
    assert "capture_nonce" in r.text


def test_desktop_role_uploads_without_a_nonce(db_session, auth_seed, stubbed_storage):
    """The fix: the exact same request under the desktop role is accepted."""
    workspace, user, _ = auth_seed
    db_session.flush()
    client = _client(db_session, _principal(workspace.id, user.id, DESKTOP_UPLOADER_ROLE))

    r = client.post(
        "/meetings/upload",
        files={"file": ("desktop-capture.m4a", b"\x00\x00\x00\x20ftypM4A ", "audio/mp4")},
        params={"title": "Desktop capture"},
    )

    assert r.status_code == 202, r.text
    body = r.json()
    assert body["created"] is True
    # Landed in the token's own workspace, attributed to the token's owner.
    row = (
        db_session.query(Meeting)
        .filter(
            Meeting.workspace_id == workspace.id,
            Meeting.id == uuid.UUID(body["meeting_id"]),
        )
        .one()
    )
    assert row.uploaded_by_user_id == user.id
    assert row.title == "Desktop capture"


def test_desktop_role_cannot_claim_another_capture_row(
    db_session, auth_seed, stubbed_storage
):
    """``recording_id`` stays bot-only.

    Capture rows are looked up UNSCOPED (a bot capture lives in the inviting
    workspace, not the caller's), so honouring a desktop-supplied recording id
    would let a member overwrite another workspace's meeting by guessing one.
    A desktop upload always gets a fresh row.
    """
    workspace, user, _ = auth_seed
    db_session.flush()
    client = _client(db_session, _principal(workspace.id, user.id, DESKTOP_UPLOADER_ROLE))

    rid = "some-other-workspaces-recording"
    r = client.post(
        "/meetings/upload",
        files={"file": ("desktop-capture.m4a", b"\x00\x00\x00\x20ftypM4A ", "audio/mp4")},
        params={"recording_id": rid},
    )

    assert r.status_code == 202, r.text
    assert r.json()["meeting_id"] != str(meetings_api._capture_row_id(rid))
