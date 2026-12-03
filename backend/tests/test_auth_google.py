"""Tests for /auth/google/* endpoints (NUM-610).

Coverage
--------
flag disabled
  - start returns 404
  - callback returns 404

start (flag enabled)
  - returns auth_url pointing at accounts.google.com with correct params

callback (flag enabled, state valid)
  - new-user happy path: User created (no workspace/session); onboarding_token redirect
  - existing-user merge: google_subject linked to existing email/password account
  - existing-google-user: repeated OAuth login issues new session
  - returning OAuth user without workspace: onboarding_token redirect (NUM-667)
  - CSRF / state mismatch: 400 before any DB or HTTP work
  - expired state: 400
  - Google token exchange error: 502
  - Google userinfo unverified email: 400
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.auth_google import _build_state_token, _verify_state_token
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")

client = TestClient(app, follow_redirects=False)


# ---------------------------------------------------------------------------
# Fake DB helpers (filter-aware by call order)
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None


class FakeDB:
    """Supports per-model call-order side effects for models queried multiple times.

    ``rows``          — default rows per model (used when no side_effect matches)
    ``side_effects``  — {Model: [[row_or_None, ...], [...], ...]}
                        returns side_effects[Model][call_n], falls back to rows.
    """

    def __init__(
        self,
        rows: dict[Any, list[Any]] | None = None,
        side_effects: dict[Any, list[list[Any]]] | None = None,
    ) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self._side_effects: dict[Any, list[list[Any]]] = side_effects or {}
        self._call_counts: dict[Any, int] = {}
        self.added: list[Any] = []
        self.committed = False
        self.flushed = False

    def query(self, model: Any) -> _FakeQuery:
        count = self._call_counts.get(model, 0)
        self._call_counts[model] = count + 1
        effects = self._side_effects.get(model)
        if effects is not None and count < len(effects):
            return _FakeQuery(effects[count])
        return _FakeQuery(self.rows.get(model, []))

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def get(self, model: Any, pk: Any) -> Any | None:
        """Mimic ``Session.get``: row whose primary key equals ``pk``, else None.

        The callback path does ``db.get(Workspace, membership.workspace_id)``
        before stamping the first session; with no Workspace rows seeded the
        stamp is (correctly) skipped.
        """
        pk_attr = model.__mapper__.primary_key[0].key
        for row in self.rows.get(model, []):
            if getattr(row, pk_attr, None) == pk:
                return row
        return None

    def flush(self) -> None:
        self.flushed = True

    def commit(self) -> None:
        self.committed = True

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _use_test_secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-client-secret")
    monkeypatch.setattr(settings, "app_base_url", "http://localhost:8000")
    monkeypatch.setattr(settings, "frontend_url", "http://localhost:3000")


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _make_user(
    *,
    google_subject: str | None = None,
    email: str = "alice@example.com",
    is_active: bool = True,
) -> User:
    return User(
        id=USER_ID,
        email=email,
        name="Alice",
        role="manager",
        password_hash=None,
        token_version=1,
        email_verified_at=None,
        google_subject=google_subject,
        is_active=is_active,
    )


def _make_member(workspace_id: uuid.UUID = WORKSPACE_ID, role: str = "manager") -> WorkspaceMember:
    return WorkspaceMember(
        workspace_id=workspace_id,
        user_id=USER_ID,
        role=role,
    )


def _valid_state() -> str:
    return _build_state_token()


def _google_http_mocks(
    *,
    token_status: int = 200,
    userinfo: dict | None = None,
) -> tuple[MagicMock, MagicMock]:
    """Return (mock_post_resp, mock_get_resp) for httpx.Client calls."""
    token_resp = MagicMock()
    token_resp.status_code = token_status
    token_resp.json.return_value = {"access_token": "goog-at"}

    info = userinfo or {
        "sub": "goog-123",
        "email": "alice@example.com",
        "email_verified": True,
        "name": "Alice",
    }
    userinfo_resp = MagicMock()
    userinfo_resp.status_code = 200
    userinfo_resp.json.return_value = info

    return token_resp, userinfo_resp


# ---------------------------------------------------------------------------
# Flag-disabled tests
# ---------------------------------------------------------------------------


def test_start_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", False)
    resp = client.get("/auth/google/start")
    assert resp.status_code == 404


def test_callback_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", False)
    resp = client.get("/auth/google/callback?code=x&state=y")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Start endpoint
# ---------------------------------------------------------------------------


def test_start_returns_auth_url(enabled):
    resp = client.get("/auth/google/start")
    assert resp.status_code == 200
    data = resp.json()
    assert "auth_url" in data
    url = data["auth_url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert "test-client-id" in url
    assert "openid" in url
    assert "email" in url
    assert "profile" in url
    assert "state=" in url


# ---------------------------------------------------------------------------
# Callback: CSRF / state validation
# ---------------------------------------------------------------------------


def test_callback_invalid_state_returns_400(enabled):
    _use_db(FakeDB())
    resp = client.get("/auth/google/callback?code=x&state=not-a-valid-jwt")
    assert resp.status_code == 400


def test_callback_expired_state_returns_400(enabled, monkeypatch):
    from datetime import timedelta
    from jose import jwt as _jose

    now = datetime.now(timezone.utc) - timedelta(hours=1)
    expired_state = _jose.encode(
        {
            "type": "oauth-state",
            "nonce": "abc",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        _SECRET,
        algorithm="HS256",
    )
    _use_db(FakeDB())
    resp = client.get(f"/auth/google/callback?code=x&state={expired_state}")
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Callback: denial / missing code (NUM-1489)
# ---------------------------------------------------------------------------


def test_callback_denial_without_code_redirects_to_frontend_error(enabled):
    # A denial arrives as ?error=access_denied&state=... with NO code param.
    # `code` used to be a required query param, so this 422ed with raw JSON in
    # the user's browser before the error branch could run.
    _use_db(FakeDB())
    resp = client.get(
        f"/auth/google/callback?error=access_denied&state={_valid_state()}"
    )
    assert resp.status_code == 302
    assert "error=access_denied" in resp.headers["location"]


def test_callback_no_code_and_no_error_redirects_missing_code(enabled):
    _use_db(FakeDB())
    resp = client.get(f"/auth/google/callback?state={_valid_state()}")
    assert resp.status_code == 302
    assert "error=missing_code" in resp.headers["location"]


def test_callback_error_with_undecodable_state_still_redirects_web(enabled):
    # The error leg must not 400 on a garbled state — fall back to the web
    # redirect, with the error value stripped to [a-z0-9_].
    _use_db(FakeDB())
    resp = client.get(
        "/auth/google/callback?error=Weird%20Value%21&state=not-a-jwt"
    )
    assert resp.status_code == 302
    assert "error=weirdvalue" in resp.headers["location"]


# ---------------------------------------------------------------------------
# Callback: new-user happy path
# ---------------------------------------------------------------------------


def test_callback_new_user_creates_account_and_redirects(enabled):
    # First User query (by google_subject) → nothing
    # Second User query (by email) → nothing
    # WorkspaceMember query → none (new user has no workspace; onboarding wizard
    # will create it). Redirect carries an onboarding_token, not session tokens.
    db = FakeDB(
        side_effects={
            User: [[], []],
        },
        rows={WorkspaceMember: []},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("http://localhost:3000/auth/google/callback")
    assert "onboarding_token=" in location
    assert "access_token=" not in location
    assert "refresh_token=" not in location
    assert "is_new_user=" not in location

    # Only User added — no Workspace, no WorkspaceMember, no AuthSession.
    types_added = [type(o).__name__ for o in db.added]
    assert "User" in types_added
    assert "Workspace" not in types_added
    assert "WorkspaceMember" not in types_added
    assert "AuthSession" not in types_added
    assert db.committed


def test_callback_returning_oauth_user_without_workspace_gets_onboarding_token(enabled):
    """Returning Google user who abandoned the wizard re-enters onboarding."""
    user = _make_user(google_subject="goog-123")
    # First User query (by google_subject) → found
    # WorkspaceMember query → none (abandoned wizard on prior visit)
    db = FakeDB(
        side_effects={
            User: [[user]],
        },
        rows={WorkspaceMember: []},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert "onboarding_token=" in location
    assert "access_token=" not in location
    types_added = [type(o).__name__ for o in db.added]
    assert "AuthSession" not in types_added
    assert db.committed


# ---------------------------------------------------------------------------
# Callback: existing-user merge (email/password account gets google_subject)
# ---------------------------------------------------------------------------


def test_callback_existing_user_merge_links_google_subject(enabled):
    existing = _make_user(google_subject=None, email="alice@example.com")
    member = _make_member()
    # First User query (by google_subject) → nothing (not yet linked)
    # Second User query (by email) → existing user
    db = FakeDB(
        side_effects={
            User: [[], [existing]],
        },
        rows={WorkspaceMember: [member]},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert "access_token=" in location
    assert "refresh_token=" in location
    assert "is_new_user=" not in location
    # google_subject was set on existing user
    assert existing.google_subject == "goog-123"
    # No new User row created
    types_added = [type(o).__name__ for o in db.added]
    assert "User" not in types_added
    assert "AuthSession" in types_added


# ---------------------------------------------------------------------------
# Callback: returning Google user (google_subject already in DB)
# ---------------------------------------------------------------------------


def test_callback_returning_google_user_issues_tokens(enabled):
    user = _make_user(google_subject="goog-123")
    member = _make_member()
    # First User query (by google_subject) → found
    db = FakeDB(
        side_effects={
            User: [[user]],
        },
        rows={WorkspaceMember: [member]},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert "access_token=" in location
    assert "refresh_token=" in location
    assert "is_new_user=" not in location
    types_added = [type(o).__name__ for o in db.added]
    assert "User" not in types_added
    assert "AuthSession" in types_added


# ---------------------------------------------------------------------------
# Callback: Google token exchange failure
# ---------------------------------------------------------------------------


def test_callback_google_token_exchange_failure_returns_502(enabled):
    _use_db(FakeDB())

    token_resp = MagicMock()
    token_resp.status_code = 400
    token_resp.json.return_value = {"error": "invalid_grant"}

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp
        mock_client_cls.return_value = ctx1

        resp = client.get(f"/auth/google/callback?code=bad-code&state={_valid_state()}")

    assert resp.status_code == 502


# ---------------------------------------------------------------------------
# Callback: unverified Google email
# ---------------------------------------------------------------------------


def test_callback_unverified_email_returns_400(enabled):
    _use_db(FakeDB())

    _, userinfo_resp = _google_http_mocks(
        userinfo={
            "sub": "goog-456",
            "email": "bob@example.com",
            "email_verified": False,
            "name": "Bob",
        }
    )
    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "goog-at"}

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=x&state={_valid_state()}")

    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# NUM-772 Eval 2 — Re-login determinism (Google OAuth path)
#
# Repro for the production bug: a returning OAuth user with >1 workspace
# memberships was minted into the OLDEST workspace by created_at, not the
# one referenced by users.active_workspace_id. If that oldest workspace
# was unattested, the consent gate fired and (combined with Bug A) the
# dashboard rendered blank.
#
# Fix: auth_google.google_callback now prefers user.active_workspace_id
# when the user is still a member, falling back to the oldest membership
# only when active_workspace_id is null/stale.
# ---------------------------------------------------------------------------


WORKSPACE2_ID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")


class _MembershipsFakeQuery:
    """Smart fake: distinguishes the active_workspace_id lookup (filter
    includes a workspace_id == X clause) from the fallback oldest
    membership lookup (filter is user_id only)."""

    def __init__(self, active_member, oldest_member):
        self._active = active_member
        self._oldest = oldest_member
        self._filters_have_workspace_id = False

    def filter(self, *args, **kwargs):
        for clause in args:
            try:
                left = getattr(clause, "left", None)
                if left is not None and "workspace_id" in str(left):
                    self._filters_have_workspace_id = True
            except Exception:
                pass
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._active if self._filters_have_workspace_id else self._oldest


class _ReloginFakeDB(FakeDB):
    """FakeDB variant that wires WorkspaceMember queries through
    _MembershipsFakeQuery so we can verify the Google callback prefers
    active_workspace_id over the oldest-membership fallback."""

    def __init__(self, *, user, active_member, oldest_member):
        super().__init__(
            side_effects={User: [[user]]},
            rows={WorkspaceMember: []},
        )
        self._active_member = active_member
        self._oldest_member = oldest_member

    def query(self, model: Any):
        if model is WorkspaceMember:
            return _MembershipsFakeQuery(self._active_member, self._oldest_member)
        return super().query(model)

    def get(self, model, pk):  # noqa: ARG002 — stub for SQLAlchemy 2.0 get()
        return None


def _decode_callback_token(location: str) -> dict:
    """Pull access_token out of a callback Location URL and decode claims."""
    from urllib.parse import parse_qs, urlparse

    from jose import jwt as jose_jwt

    qs = parse_qs(urlparse(location).query)
    access_token = qs["access_token"][0]
    return jose_jwt.decode(
        access_token, _SECRET, algorithms=["HS256"], audience="numi-app"
    )


def test_callback_prefers_active_workspace_over_oldest_membership(enabled):
    """User with two memberships (oldest=W0 non-active, active+attested=W1).
    After Google re-login the issued access_token must carry workspace_id=W1.
    """
    user = _make_user(google_subject="goog-123")
    user.active_workspace_id = WORKSPACE2_ID
    oldest = _make_member(workspace_id=WORKSPACE_ID, role="rep")
    active = _make_member(workspace_id=WORKSPACE2_ID, role="manager")

    db = _ReloginFakeDB(user=user, active_member=active, oldest_member=oldest)
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(
            f"/auth/google/callback?code=mycode&state={_valid_state()}"
        )

    assert resp.status_code == 302
    claims = _decode_callback_token(resp.headers["location"])
    # Must be the active workspace (W1), NOT the oldest (W0).
    assert claims["workspace_id"] == str(WORKSPACE2_ID)
    assert claims["role"] == "manager"


def test_callback_falls_back_to_oldest_when_active_workspace_id_is_null(enabled):
    """When active_workspace_id is null, the oldest membership is used."""
    user = _make_user(google_subject="goog-123")
    user.active_workspace_id = None
    oldest = _make_member(workspace_id=WORKSPACE_ID, role="manager")

    db = _ReloginFakeDB(user=user, active_member=None, oldest_member=oldest)
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(
            f"/auth/google/callback?code=mycode&state={_valid_state()}"
        )

    assert resp.status_code == 302
    claims = _decode_callback_token(resp.headers["location"])
    assert claims["workspace_id"] == str(WORKSPACE_ID)


# ---------------------------------------------------------------------------
# NUM-1400 signup kill switch: only NEW account creation is refused
# ---------------------------------------------------------------------------


def test_callback_new_user_blocked_when_signup_closed(enabled, monkeypatch):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    db = FakeDB(
        side_effects={
            User: [[], []],
        },
        rows={WorkspaceMember: []},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    assert "error=signup_closed" in resp.headers["location"]
    types_added = [type(o).__name__ for o in db.added]
    assert "User" not in types_added


def test_callback_returning_user_logs_in_when_signup_closed(enabled, monkeypatch):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    user = _make_user(google_subject="goog-123")
    db = FakeDB(
        side_effects={
            User: [[user]],
        },
        rows={WorkspaceMember: []},
    )
    _use_db(db)

    token_resp, userinfo_resp = _google_http_mocks()

    with patch("app.api.auth_google.httpx.Client") as mock_client_cls:
        ctx1 = MagicMock()
        ctx1.__enter__ = MagicMock(return_value=ctx1)
        ctx1.__exit__ = MagicMock(return_value=False)
        ctx1.post.return_value = token_resp

        ctx2 = MagicMock()
        ctx2.__enter__ = MagicMock(return_value=ctx2)
        ctx2.__exit__ = MagicMock(return_value=False)
        ctx2.get.return_value = userinfo_resp

        mock_client_cls.side_effect = [ctx1, ctx2]

        resp = client.get(f"/auth/google/callback?code=mycode&state={_valid_state()}")

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert "error=" not in location
    assert "onboarding_token=" in location
