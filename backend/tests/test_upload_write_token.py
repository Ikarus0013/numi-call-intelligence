"""Tests for the write-capable upload token + upload auth resolver (NUM-1123).

The Vexa capture bot (NUM-1118) POSTs audio to `/meetings/upload` holding a
long-lived write token (`numi_rw_`). This exercises the security-critical
boundary directly (the resolver + the prefix helpers) without the heavy
MinIO/Whisper side effects of a full upload:

- a write token resolves to a Principal scoped to its workspace + owner;
- a read-only `numi_ro_` token is REJECTED on the write path (403);
- a revoked or wrong-scope token is rejected (401);
- an owner-less write token (user deleted) is rejected (401).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.upload_deps import BOT_UPLOADER_ROLE, get_upload_principal
from app.core.api_token import (
    SCOPE_READ,
    SCOPE_WRITE,
    display_prefix,
    generate_token,
    hash_token,
    looks_like_api_token,
    looks_like_write_token,
    token_scope,
)
from app.core.database import SessionLocal
from app.core.scope import with_unscoped
from app.models.meeting_api_token import MeetingApiToken
from app.models.user import User
from app.models.workspace import Workspace


# --- prefix / scope helpers (pure, no DB) ---------------------------------


def test_generate_token_prefix_by_scope():
    assert generate_token(SCOPE_READ).startswith("numi_ro_")
    assert generate_token(SCOPE_WRITE).startswith("numi_rw_")
    with pytest.raises(ValueError):
        generate_token("admin")


def test_looks_like_helpers_discriminate_scope():
    ro = generate_token(SCOPE_READ)
    rw = generate_token(SCOPE_WRITE)
    # Both are API tokens (not JWTs)...
    assert looks_like_api_token(ro) and looks_like_api_token(rw)
    # ...but only the write one is write-capable.
    assert looks_like_write_token(rw)
    assert not looks_like_write_token(ro)
    assert token_scope(ro) == SCOPE_READ
    assert token_scope(rw) == SCOPE_WRITE
    assert token_scope("eyJhbGci.jwt.shape") is None


# --- resolver against a real DB -------------------------------------------


def _req(auth: str | None) -> Request:
    headers = [(b"authorization", auth.encode())] if auth else []
    return Request({"type": "http", "headers": headers})


@pytest.fixture()
def seeded():
    db = SessionLocal()
    ids = {"workspaces": [], "tokens": []}
    try:
        ws = Workspace(
            id=uuid.uuid4(),
            name="Upload Token WS",
            slug=f"upl-{uuid.uuid4().hex[:8]}",
            consent_attested=True,
            consent_copy_version="2026-05-v1",
        )
        db.add(ws)
        db.flush()
        user = User(
            id=uuid.uuid4(),
            email=f"upl-{uuid.uuid4().hex[:8]}@example.com",
            name="Upload User",
            role="rep",
            password_hash="x",
            token_version=1,
        )
        db.add(user)
        db.commit()
        ids["workspaces"].append(ws.id)
        yield {"db": db, "ws": ws.id, "user": user.id}
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(MeetingApiToken).filter(
                    MeetingApiToken.workspace_id.in_(ids["workspaces"])
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _mint(db, workspace_id, *, scope, owner_id) -> str:
    token = generate_token(scope)
    db.add(
        MeetingApiToken(
            workspace_id=workspace_id,
            name=f"test-{scope}",
            token_prefix=display_prefix(token),
            token_hash=hash_token(token),
            scope=scope,
            created_by_user_id=owner_id,
        )
    )
    db.commit()
    return token


def test_write_token_resolves_to_workspace_principal(seeded):
    db, ws, user = seeded["db"], seeded["ws"], seeded["user"]
    token = _mint(db, ws, scope=SCOPE_WRITE, owner_id=user)

    principal = get_upload_principal(_req(f"Bearer {token}"), db)
    assert principal.workspace_id == ws
    assert principal.user_id == user  # attributes the upload to a real user
    assert principal.role == BOT_UPLOADER_ROLE


def test_read_token_is_forbidden_on_upload(seeded):
    db, ws, user = seeded["db"], seeded["ws"], seeded["user"]
    token = _mint(db, ws, scope=SCOPE_READ, owner_id=None)

    with pytest.raises(HTTPException) as exc:
        get_upload_principal(_req(f"Bearer {token}"), db)
    assert exc.value.status_code == 403


def test_revoked_write_token_is_rejected(seeded):
    db, ws, user = seeded["db"], seeded["ws"], seeded["user"]
    token = _mint(db, ws, scope=SCOPE_WRITE, owner_id=user)
    row = (
        db.query(MeetingApiToken)
        .filter(MeetingApiToken.token_hash == hash_token(token))
        .first()
    )
    from datetime import datetime, timezone

    row.revoked_at = datetime.now(timezone.utc)
    db.commit()

    with pytest.raises(HTTPException) as exc:
        get_upload_principal(_req(f"Bearer {token}"), db)
    assert exc.value.status_code == 401


def test_ownerless_write_token_is_rejected(seeded):
    # A write token whose owner was deleted (created_by_user_id NULL) cannot
    # attribute an upload, so it must be refused rather than crash the FK.
    db, ws = seeded["db"], seeded["ws"]
    token = _mint(db, ws, scope=SCOPE_WRITE, owner_id=None)

    with pytest.raises(HTTPException) as exc:
        get_upload_principal(_req(f"Bearer {token}"), db)
    assert exc.value.status_code == 401


def test_missing_auth_header_is_rejected(seeded):
    with pytest.raises(HTTPException) as exc:
        get_upload_principal(_req(None), seeded["db"])
    assert exc.value.status_code == 401
