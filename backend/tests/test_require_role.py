"""Tests for require_role() FastAPI dependency (NUM-562)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import current_principal, require_role
from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import issue_access_token
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import WorkspaceMember

_SECRET = "middleware-test-secret-32bytes!!"

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
WORKSPACE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SESSION_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


class _FakeQuery:
    def __init__(self, db, model):
        self._db = db
        self._model = model

    def filter(self, *a, **k):
        return self

    def first(self):
        return self._db.rows.get(self._model.__name__)


class FakeDB:
    def __init__(self, *, user=None, member=None, session=None):
        self.rows = {
            "User": user,
            "WorkspaceMember": member,
            "AuthSession": session,
        }

    def query(self, model):
        return _FakeQuery(self, model)


def _user():
    return User(id=USER_ID, email="u@example.com", name="U", role="rep",
                token_version=1, is_active=True)


def _member(role):
    return WorkspaceMember(workspace_id=WORKSPACE_ID, user_id=USER_ID, role=role)


def _session():
    return AuthSession(
        id=SESSION_ID, user_id=USER_ID, workspace_id=WORKSPACE_ID,
        refresh_token_hash="x" * 64,
        expires_at=datetime.now(timezone.utc) + timedelta(days=14),
        revoked_at=None,
    )


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


def _token():
    return issue_access_token(
        user_id=USER_ID, workspace_id=WORKSPACE_ID, role="rep",
        session_id=SESSION_ID, token_version=1,
    )


def _build_app(db):
    app = FastAPI()

    @app.get("/manager-only")
    def manager_only(_=Depends(require_role("manager"))):
        return {"ok": True}

    app.dependency_overrides[get_db] = lambda: db
    return app


# Defer import so monkeypatching above can land first.
from fastapi import Depends  # noqa: E402


def test_manager_role_passes():
    db = FakeDB(user=_user(), member=_member("manager"), session=_session())
    app = _build_app(db)
    resp = TestClient(app).get(
        "/manager-only", headers={"Authorization": f"Bearer {_token()}"}
    )
    assert resp.status_code == 200


def test_rep_role_forbidden():
    db = FakeDB(user=_user(), member=_member("rep"), session=_session())
    app = _build_app(db)
    resp = TestClient(app).get(
        "/manager-only", headers={"Authorization": f"Bearer {_token()}"}
    )
    assert resp.status_code == 403
    assert "Manager" in resp.json()["detail"]


def test_unauthenticated_returns_401():
    db = FakeDB(user=_user(), member=_member("manager"), session=_session())
    app = _build_app(db)
    resp = TestClient(app).get("/manager-only")
    assert resp.status_code == 401
