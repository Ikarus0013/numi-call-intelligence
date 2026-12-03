"""Tests for the workspace-facing read-only token management surface (NUM-1102).

The Integrations panel mints / lists / revokes the read-only ``numi_ro_`` tokens
whose auth surface is NUM-1066. These endpoints are JWT-authed (a real workspace
member), unlike the token-authed `/mcp/v1` reads. Exercised end-to-end against a
real DB: a minted token is usable, is listed by prefix only, is workspace-scoped,
and can be revoked (after which the same token is rejected by the read surface).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.mcp_read import router as mcp_read_router
from app.api.meetings import router as meetings_router
from app.core.auth import get_principal
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.meeting_api_token import MeetingApiToken
from app.models.user import User
from app.models.workspace import Workspace


def _new_workspace(db) -> Workspace:
    ws = Workspace(
        id=uuid.uuid4(),
        name="Token Test WS",
        slug=f"tok-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db.add(ws)
    return ws


def _new_user(db) -> User:
    u = User(
        id=uuid.uuid4(),
        email=f"tok-{uuid.uuid4().hex[:8]}@example.com",
        name="Token User",
        role="rep",
        password_hash="x",
        token_version=1,
    )
    db.add(u)
    return u


@pytest.fixture()
def seeded():
    """Workspace A (caller) + workspace B (isolation), each with a user."""
    db = SessionLocal()
    created = {"workspaces": [], "users": []}
    try:
        ws_a = _new_workspace(db)
        ws_b = _new_workspace(db)
        db.flush()
        user_a = _new_user(db)
        user_b = _new_user(db)
        db.commit()

        created["workspaces"] = [ws_a.id, ws_b.id]
        created["users"] = [user_a.id, user_b.id]
        yield {
            "ws_a": ws_a.id,
            "ws_b": ws_b.id,
            "user_a": user_a.id,
            "user_b": user_b.id,
        }
    finally:
        # Best-effort teardown. The tokens ARE deletable, but mint/revoke also
        # write to append-only ``audit_events`` (DELETE blocked by a DB trigger),
        # which FK-pins the users + workspaces — so those rows intentionally
        # survive. Harmless: every row uses a fresh UUID/slug, and CI runs on a
        # throwaway DB. We only reclaim what we can.
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(MeetingApiToken).filter(
                    MeetingApiToken.workspace_id.in_(created["workspaces"])
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _make_client(workspace_id, user_id) -> TestClient:
    """App with both routers, get_db overridden, and get_principal pinned to the
    given workspace/user (simulating a logged-in member)."""
    app = FastAPI()
    app.include_router(meetings_router)
    app.include_router(mcp_read_router)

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
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    return TestClient(app)


def test_mint_returns_usable_token(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meeting-api-tokens", json={"name": "Ruben's Claude"})
    assert r.status_code == 201
    body = r.json()
    assert body["token"].startswith("numi_ro_")
    assert body["mcp_base_url"]  # non-empty base for the copy-paste example
    assert body["info"]["name"] == "Ruben's Claude"

    # The plaintext works against the read surface for the same workspace.
    read = client.get("/mcp/v1/meetings", headers={"Authorization": f"Bearer {body['token']}"})
    assert read.status_code == 200


def test_list_shows_prefix_not_secret(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    minted = client.post("/meeting-api-tokens", json={}).json()
    r = client.get("/meeting-api-tokens")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["token_prefix"] == minted["info"]["token_prefix"]
    # The full secret is never echoed back on list.
    assert "token" not in rows[0]
    assert minted["token"] not in str(rows)


def test_revoke_kills_token_and_hides_it(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    minted = client.post("/meeting-api-tokens", json={}).json()
    token_id = minted["info"]["id"]

    rev = client.post(f"/meeting-api-tokens/{token_id}/revoke")
    assert rev.status_code == 204

    # Gone from the active list...
    assert client.get("/meeting-api-tokens").json() == []
    # ...and rejected by the read surface.
    read = client.get(
        "/mcp/v1/meetings", headers={"Authorization": f"Bearer {minted['token']}"}
    )
    assert read.status_code == 401


def test_revoke_is_workspace_scoped(seeded):
    # Workspace A mints a token; workspace B must not be able to revoke it.
    client_a = _make_client(seeded["ws_a"], seeded["user_a"])
    token_id = client_a.post("/meeting-api-tokens", json={}).json()["info"]["id"]

    client_b = _make_client(seeded["ws_b"], seeded["user_b"])
    r = client_b.post(f"/meeting-api-tokens/{token_id}/revoke")
    assert r.status_code == 404
    # A's token still works — B's 404 did not revoke it.
    assert client_a.get("/meeting-api-tokens").json()[0]["id"] == token_id


# --- NUM-1500: write-scope mint for the desktop capture upload ---------------


def test_mint_write_scope_returns_upload_token(seeded):
    """scope="write" mints a numi_rw_ token that the upload auth dependency
    resolves to the minter's own workspace + user — the same capability the
    member's session already has on /meetings/upload, just durable."""
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    r = client.post(
        "/meeting-api-tokens",
        json={"name": "Desktop capture (test)", "scope": "write"},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["token"].startswith("numi_rw_")
    assert body["info"]["scope"] == "write"

    from app.api.upload_deps import BOT_UPLOADER_ROLE, _write_principal

    db = SessionLocal()
    try:
        principal = _write_principal(body["token"], db)
        assert principal.workspace_id == seeded["ws_a"]
        assert principal.user_id == seeded["user_a"]
        assert principal.role == BOT_UPLOADER_ROLE
    finally:
        db.close()


def test_mint_default_scope_stays_read(seeded):
    """Omitting scope keeps the NUM-1102 behavior: a read-only numi_ro_ token."""
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meeting-api-tokens", json={"name": "panel token"})
    assert r.status_code == 201
    body = r.json()
    assert body["token"].startswith("numi_ro_")
    assert body["info"]["scope"] == "read"


def test_mint_rejects_unknown_scope(seeded):
    client = _make_client(seeded["ws_a"], seeded["user_a"])
    r = client.post("/meeting-api-tokens", json={"scope": "admin"})
    assert r.status_code == 422
