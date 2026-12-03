"""Tests for current_principal() and the protected /me route (NUM-456).

The database is faked so these run as fast unit tests without Postgres. Each
test wires a ``FakeDB`` returning preset User / WorkspaceMember / AuthSession
rows, then drives the real /me route through the FastAPI dependency.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from jose import jwt as jose_jwt

from app.api.deps import current_principal, is_public_route
from app.core import jwt as jwtmod
from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import AUDIENCE, ISSUER, issue_access_token
from app.main import app
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import WorkspaceMember

client = TestClient(app)

_SECRET = "middleware-test-secret-32bytes!!"

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
WORKSPACE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SESSION_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


# ---------------------------------------------------------------------------
# Fake DB: returns a preset row per queried model
# ---------------------------------------------------------------------------
class _FakeQuery:
    def __init__(self, db, model):
        self._db = db
        self._model = model

    def filter(self, *args, **kwargs):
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


def _user(token_version=1, is_active=True):
    return User(id=USER_ID, email="u@example.com", name="U", role="rep",
                token_version=token_version, is_active=is_active)


def _member(role="manager"):
    return WorkspaceMember(workspace_id=WORKSPACE_ID, user_id=USER_ID, role=role)


def _session(*, revoked=False, expires_in=timedelta(days=14)):
    return AuthSession(
        id=SESSION_ID,
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        refresh_token_hash="x" * 64,
        expires_at=datetime.now(timezone.utc) + expires_in,
        revoked_at=datetime.now(timezone.utc) if revoked else None,
    )


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


def _use_db(db):
    app.dependency_overrides[get_db] = lambda: db


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)


def _token(**overrides):
    kwargs = dict(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="rep",
        session_id=SESSION_ID,
        token_version=1,
    )
    kwargs.update(overrides)
    return issue_access_token(**kwargs)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------
def test_valid_token_passes_and_builds_principal_from_db():
    _use_db(FakeDB(user=_user(), member=_member(role="manager"), session=_session()))
    # token role is "rep" but the membership row says "manager" — DB wins.
    resp = client.get("/me", headers=_auth(_token(role="rep")))
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == str(USER_ID)
    assert body["workspace_id"] == str(WORKSPACE_ID)
    assert body["role"] == "manager"
    assert body["session_id"] == str(SESSION_ID)


# ---------------------------------------------------------------------------
# 401 paths
# ---------------------------------------------------------------------------
def test_missing_authorization_header_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    assert client.get("/me").status_code == 401


def test_malformed_authorization_header_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    assert client.get("/me", headers={"Authorization": _token()}).status_code == 401


def test_expired_token_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    expired = _token(now=jwtmod._now() - timedelta(minutes=20))
    assert client.get("/me", headers=_auth(expired)).status_code == 401


def test_wrong_audience_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    token = jose_jwt.encode(
        {"iss": ISSUER, "aud": "wrong-aud", "sub": str(USER_ID),
         "user_id": str(USER_ID), "workspace_id": str(WORKSPACE_ID),
         "session_id": str(SESSION_ID), "token_version": 1,
         "iat": jwtmod._epoch(jwtmod._now()),
         "exp": jwtmod._epoch(jwtmod._now() + timedelta(minutes=5))},
        _SECRET, algorithm="HS256",
    )
    assert client.get("/me", headers=_auth(token)).status_code == 401


def test_wrong_issuer_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    token = jose_jwt.encode(
        {"iss": "evil", "aud": AUDIENCE, "sub": str(USER_ID),
         "user_id": str(USER_ID), "workspace_id": str(WORKSPACE_ID),
         "session_id": str(SESSION_ID), "token_version": 1,
         "iat": jwtmod._epoch(jwtmod._now()),
         "exp": jwtmod._epoch(jwtmod._now() + timedelta(minutes=5))},
        _SECRET, algorithm="HS256",
    )
    assert client.get("/me", headers=_auth(token)).status_code == 401


def test_tampered_signature_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    token = _token()
    tampered = token[:-3] + ("abc" if token[-3:] != "abc" else "xyz")
    assert client.get("/me", headers=_auth(tampered)).status_code == 401


def test_wrong_token_version_returns_401():
    _use_db(FakeDB(user=_user(token_version=1), member=_member(), session=_session()))
    assert client.get("/me", headers=_auth(_token(token_version=5))).status_code == 401


def test_unknown_user_returns_401():
    _use_db(FakeDB(user=None, member=_member(), session=_session()))
    assert client.get("/me", headers=_auth(_token())).status_code == 401


def test_revoked_session_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=_session(revoked=True)))
    assert client.get("/me", headers=_auth(_token())).status_code == 401


def test_missing_session_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(), session=None))
    assert client.get("/me", headers=_auth(_token())).status_code == 401


def test_expired_session_returns_401():
    _use_db(FakeDB(user=_user(), member=_member(),
                   session=_session(expires_in=timedelta(seconds=-1))))
    assert client.get("/me", headers=_auth(_token())).status_code == 401


# ---------------------------------------------------------------------------
# 403 paths
# ---------------------------------------------------------------------------
def test_missing_membership_returns_403():
    _use_db(FakeDB(user=_user(), member=None, session=_session()))
    assert client.get("/me", headers=_auth(_token())).status_code == 403


def test_inactive_user_returns_403():
    _use_db(FakeDB(user=_user(is_active=False), member=_member(), session=_session()))
    resp = client.get("/me", headers=_auth(_token()))
    assert resp.status_code == 403
    # NUM-1490: the frontend's authFetch matches this exact detail string to
    # force a sign-out on a deactivated account — changing it silently breaks
    # that path, so pin it here.
    assert resp.json()["detail"] == "User account is not active"


# ---------------------------------------------------------------------------
# Allowlist
# ---------------------------------------------------------------------------
def test_public_route_allowlist():
    assert is_public_route("/auth/login")
    assert is_public_route("/auth/register")
    assert is_public_route("/auth/verify-email")
    assert is_public_route("/health")
    assert is_public_route("/auth/password/reset/request")
    assert is_public_route("/auth/password/reset/confirm")
    assert is_public_route("/webhooks/hubspot")
    # Not public — requires a Principal.
    assert not is_public_route("/me")
    assert not is_public_route("/calls")
    assert not is_public_route("/auth/switch-workspace")


# ---------------------------------------------------------------------------
# JWT_SECRET never leaks into logs
# ---------------------------------------------------------------------------
def test_jwt_secret_never_appears_in_logs(caplog):
    _use_db(FakeDB(user=_user(), member=_member(), session=_session()))
    with caplog.at_level(logging.DEBUG):
        # A successful request and a failing one — neither may log the secret.
        client.get("/me", headers=_auth(_token()))
        client.get("/me", headers=_auth(_token()[:-3] + "zzz"))
    assert _SECRET not in caplog.text
