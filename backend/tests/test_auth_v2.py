"""Unit tests for /auth/v2/* endpoints (NUM-458).

Approach
--------
All five endpoints are tested without a real database or Redis:

* DB is overridden via ``app.dependency_overrides[get_db]`` with a
  ``FakeDB`` that returns preset rows.
* Rate-limit functions are patched with monkeypatch so no Redis connection
  is attempted.
* The ``current_principal`` FastAPI dep is overridden directly where needed
  (logout, switch-workspace).

Test matrix
-----------
register
  - happy path → 204
  - duplicate email → 409
  - weak password → 422

login
  - happy path → 200 with access + refresh tokens
  - user not found → 401 (constant-time dummy_verify called)
  - wrong password → 401
  - no password_hash (SSO stub) → 401
  - inactive user → 403
  - IP rate-limit exceeded → 429 with Retry-After
  - email rate-limit exceeded → 429 with Retry-After

refresh
  - happy path → 200 with new token pair; old refresh returns 401
  - bad jwt → 401
  - revoked session → 401
  - expired session → 401
  - token_version mismatch → 401

logout
  - happy path → 204 (session revoked)

switch-workspace
  - happy path → 200 with new access token
  - non-member workspace → 403
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal, get_db
from app.core import rate_limit as rl
from app.core.config import settings
from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)
from app.core.passwords import hash_password
from app.core.principal import Principal
from app.main import app
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

# ---------------------------------------------------------------------------
# Shared test constants
# ---------------------------------------------------------------------------

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
WORKSPACE2_ID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
SESSION_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# Fake ORM helpers
# ---------------------------------------------------------------------------

class _FakeQuery:
    """Minimal fake that supports .filter(...).first() chains."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def update(self, *args, **kwargs) -> int:
        return 0


class FakeDB:
    """Fake sync session.

    ``rows`` maps model class → list of objects.  ``query(Model)``
    returns a _FakeQuery over those rows.  ``add``, ``flush``, ``commit``
    are no-ops (or tracked via ``added``).
    """

    def __init__(self, rows: dict[Any, list[Any]] | None = None) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self.added: list[Any] = []
        self.committed = False
        self.flushed = False

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self.rows.get(model, []))

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def get(self, model: Any, pk: Any) -> Any | None:
        """Mimic ``Session.get``: row whose primary key equals ``pk``, else None.

        The login path does ``db.get(Workspace, member.workspace_id)`` before
        stamping the first session; with no Workspace rows seeded the stamp is
        (correctly) skipped.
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
    app.dependency_overrides.pop(current_principal, None)


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    """Disable Redis rate-limit calls for all unit tests by default."""
    monkeypatch.setattr(rl, "check_ip", lambda ip: None)
    monkeypatch.setattr(rl, "check_email_limit", lambda email: None)
    monkeypatch.setattr(rl, "record_email_failure", lambda email: None)
    monkeypatch.setattr(rl, "reset_email_bucket", lambda email: None)


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _use_principal(principal: Principal) -> None:
    app.dependency_overrides[current_principal] = lambda: principal


def _make_user(
    *,
    email: str = "alice@example.com",
    password: str = "correcthorse",
    token_version: int = 1,
    is_active: bool = True,
    has_password: bool = True,
    email_verified: bool = False,
) -> User:
    return User(
        id=USER_ID,
        email=email,
        name="Alice",
        role="manager",
        password_hash=hash_password(password) if has_password else None,
        token_version=token_version,
        is_active=is_active,
        email_verified_at=_NOW if email_verified else None,
    )


def _make_member(workspace_id=WORKSPACE_ID, role="manager") -> WorkspaceMember:
    return WorkspaceMember(
        workspace_id=workspace_id,
        user_id=USER_ID,
        role=role,
    )


def _make_session(
    *,
    revoked: bool = False,
    expires_in: timedelta = REFRESH_TOKEN_TTL,
    refresh_hash: str = "x" * 64,
) -> AuthSession:
    return AuthSession(
        id=SESSION_ID,
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        refresh_token_hash=refresh_hash,
        expires_at=_NOW + expires_in,
        revoked_at=_NOW if revoked else None,
    )


def _make_principal(workspace_id=WORKSPACE_ID) -> Principal:
    return Principal(
        user_id=USER_ID,
        workspace_id=workspace_id,
        role="manager",
        session_id=SESSION_ID,
    )


# ---------------------------------------------------------------------------
# POST /auth/v2/register
# ---------------------------------------------------------------------------

class TestRegister:
    def test_happy_path_returns_204(self):
        db = FakeDB(rows={User: []})  # no existing user
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "new@example.com",
            "password": "strongpass1",
            "workspace_name": "Acme Corp",
        })
        assert resp.status_code == 204
        # A User, Workspace, WorkspaceMember, and EmailVerificationToken were added.
        types = [type(obj).__name__ for obj in db.added]
        assert "User" in types
        assert "Workspace" in types
        assert "WorkspaceMember" in types
        assert "EmailVerificationToken" in types
        assert db.committed

    def test_duplicate_email_returns_409(self):
        existing = _make_user()
        db = FakeDB(rows={User: [existing]})
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "alice@example.com",
            "password": "strongpass1",
            "workspace_name": "Acme",
        })
        assert resp.status_code == 409

    def test_weak_password_returns_422(self):
        db = FakeDB(rows={User: []})
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "new@example.com",
            "password": "short",
            "workspace_name": "Acme",
        })
        assert resp.status_code == 422

    def test_blank_workspace_name_returns_422(self):
        db = FakeDB(rows={User: []})
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "new@example.com",
            "password": "strongpass1",
            "workspace_name": "   ",
        })
        assert resp.status_code == 422

    def test_member_role_is_manager(self):
        # NUM-720: workspace creator must be role="manager" so the
        # _require_manager helpers on /dashboard, /audit, /invites return 200.
        db = FakeDB(rows={User: []})
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "creator@example.com",
            "password": "strongpass1",
            "workspace_name": "Acme",
        })
        assert resp.status_code == 204
        member = next(o for o in db.added if isinstance(o, WorkspaceMember))
        assert member.role == "manager"

    def test_name_defaults_to_email_prefix(self):
        db = FakeDB(rows={User: []})
        _use_db(db)
        resp = client.post("/auth/v2/register", json={
            "email": "bob@example.com",
            "password": "strongpass1",
            "workspace_name": "Bob's WS",
        })
        assert resp.status_code == 204
        user_obj = next(o for o in db.added if isinstance(o, User))
        assert user_obj.name == "bob"


# ---------------------------------------------------------------------------
# POST /auth/v2/login
# ---------------------------------------------------------------------------

class TestLogin:
    _EMAIL = "alice@example.com"
    _PASS = "correcthorse"

    def _db_happy(self):
        user = _make_user(email=self._EMAIL, password=self._PASS)
        member = _make_member()
        return FakeDB(rows={
            User: [user],
            WorkspaceMember: [member],
            AuthSession: [],
        })

    def test_happy_path_returns_tokens(self):
        _use_db(self._db_happy())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL,
            "password": self._PASS,
        })
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert "refresh_token" in body
        assert body["token_type"] == "bearer"

    def test_unverified_user_logs_in_with_email_verified_false(self):
        # NUM-1343: unverified users are NOT hard-blocked (migration risk);
        # the 200 response carries email_verified=False so the FE can
        # auto-surface the resend affordance (NUM-1330 A4).
        _use_db(self._db_happy())  # _make_user defaults to unverified
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL,
            "password": self._PASS,
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body["email_verified"] is False
        assert body["access_token"]  # still a full session — no lockout

    def test_verified_user_logs_in_with_email_verified_true(self):
        user = _make_user(email=self._EMAIL, password=self._PASS, email_verified=True)
        _use_db(FakeDB(rows={
            User: [user],
            WorkspaceMember: [_make_member()],
            AuthSession: [],
        }))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL,
            "password": self._PASS,
        })
        assert resp.status_code == 200
        assert resp.json()["email_verified"] is True

    def test_access_token_carries_correct_claims(self):
        from jose import jwt as jose_jwt

        _use_db(self._db_happy())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200
        claims = jose_jwt.decode(
            resp.json()["access_token"],
            _SECRET,
            algorithms=["HS256"],
            audience="numi-app",
        )
        assert claims["user_id"] == str(USER_ID)
        assert claims["workspace_id"] == str(WORKSPACE_ID)
        assert claims["role"] == "manager"

    def test_user_not_found_returns_401(self):
        _use_db(FakeDB(rows={User: [], WorkspaceMember: []}))
        with patch("app.api.auth_v2.dummy_verify") as mock_dv:
            resp = client.post("/auth/v2/login", json={
                "email": "noone@example.com", "password": "anything",
            })
        assert resp.status_code == 401
        mock_dv.assert_called_once()

    def test_wrong_password_returns_401(self):
        _use_db(FakeDB(rows={User: [_make_user()], WorkspaceMember: [_make_member()]}))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": "wrongpassword",
        })
        assert resp.status_code == 401

    def test_no_password_hash_returns_401(self):
        user = _make_user(has_password=False)
        _use_db(FakeDB(rows={User: [user], WorkspaceMember: [_make_member()]}))
        with patch("app.api.auth_v2.dummy_verify"):
            resp = client.post("/auth/v2/login", json={
                "email": self._EMAIL, "password": "anything",
            })
        assert resp.status_code == 401

    def test_inactive_user_returns_403(self):
        user = _make_user(is_active=False)
        _use_db(FakeDB(rows={User: [user], WorkspaceMember: [_make_member()]}))
        with patch("app.api.auth_v2.dummy_verify"):
            resp = client.post("/auth/v2/login", json={
                "email": self._EMAIL, "password": self._PASS,
            })
        assert resp.status_code == 403

    def test_no_workspace_member_returns_403(self):
        _use_db(FakeDB(rows={User: [_make_user()], WorkspaceMember: []}))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 403

    def test_ip_rate_limit_returns_429_with_retry_after(self, monkeypatch):
        monkeypatch.setattr(rl, "check_ip", lambda ip: (_ for _ in ()).throw(
            rl.RateLimitExceeded(120)
        ))
        _use_db(FakeDB(rows={User: []}))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 429
        assert resp.headers.get("retry-after") == "120"

    def test_email_rate_limit_returns_429_with_retry_after(self, monkeypatch):
        monkeypatch.setattr(rl, "check_email_limit", lambda email: (_ for _ in ()).throw(
            rl.RateLimitExceeded(300)
        ))
        _use_db(FakeDB(rows={User: []}))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 429
        assert resp.headers.get("retry-after") == "300"

    def test_both_rate_limits_return_same_shape(self, monkeypatch):
        """IP and email 429s must be indistinguishable in body."""
        results = {}
        for bucket, patch_fn, patch_pass in [
            ("ip", "check_ip", "check_email_limit"),
            ("email", "check_email_limit", "check_ip"),
        ]:
            monkeypatch.setattr(rl, patch_fn, lambda *a: (_ for _ in ()).throw(
                rl.RateLimitExceeded(60)
            ))
            monkeypatch.setattr(rl, patch_pass, lambda *a: None)
            _use_db(FakeDB(rows={User: []}))
            resp = client.post("/auth/v2/login", json={
                "email": self._EMAIL, "password": self._PASS,
            })
            results[bucket] = resp.json()

        assert results["ip"]["detail"] == results["email"]["detail"]

    def test_email_failure_recorded_on_wrong_password(self, monkeypatch):
        failures = []
        monkeypatch.setattr(rl, "record_email_failure", lambda e: failures.append(e))
        _use_db(FakeDB(rows={User: [_make_user()], WorkspaceMember: [_make_member()]}))
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": "wrongpassword",
        })
        assert resp.status_code == 401
        assert len(failures) == 1

    def test_email_bucket_reset_on_success(self, monkeypatch):
        resets = []
        monkeypatch.setattr(rl, "reset_email_bucket", lambda e: resets.append(e))
        _use_db(self._db_happy())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200
        assert self._EMAIL in resets


# ---------------------------------------------------------------------------
# NUM-783: ONBOARDING_FORCE_EMAILS test affordance
# ---------------------------------------------------------------------------

class TestForceOnboardingHelper:
    """Pure unit tests for the env-driven allowlist matcher (NUM-783).

    The default unset case is the load-bearing safety property — if this
    regresses, the test affordance silently activates for real users.
    """

    def test_empty_env_returns_false_for_any_email(self, monkeypatch):
        from app.core.config import is_force_onboarding_email

        monkeypatch.setattr(settings, "onboarding_force_emails", "")
        assert is_force_onboarding_email("alice@example.com") is False

    def test_match_is_case_insensitive_and_trimmed(self, monkeypatch):
        from app.core.config import is_force_onboarding_email

        monkeypatch.setattr(
            settings, "onboarding_force_emails", "  RON@x.com  , other@x.com "
        )
        assert is_force_onboarding_email("ron@x.com") is True
        assert is_force_onboarding_email("RON@X.COM") is True
        assert is_force_onboarding_email("other@x.com") is True
        assert is_force_onboarding_email("third@x.com") is False

    def test_missing_email_returns_false(self, monkeypatch):
        from app.core.config import is_force_onboarding_email

        monkeypatch.setattr(settings, "onboarding_force_emails", "ron@x.com")
        assert is_force_onboarding_email(None) is False
        assert is_force_onboarding_email("") is False


class TestForceOnboardingLogin:
    """Allow-listed emails get re-routed through the onboarding wizard on
    every login. The hijack returns BEFORE workspace resolution so we
    never touch existing workspace flags.
    """

    _EMAIL = "ron-test@example.com"
    _PASS = "correcthorse"

    def _db(self):
        user = _make_user(email=self._EMAIL, password=self._PASS)
        return FakeDB(rows={
            User: [user],
            WorkspaceMember: [_make_member()],
            AuthSession: [],
        })

    def test_force_email_returns_onboarding_token_no_session(self, monkeypatch):
        monkeypatch.setattr(
            settings, "onboarding_force_emails", f"other@x.com, {self._EMAIL}"
        )
        _use_db(self._db())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200
        body = resp.json()
        assert body["onboarding_token"]
        assert body["access_token"] == ""
        assert body["refresh_token"] == ""

    def test_force_match_is_case_insensitive(self, monkeypatch):
        monkeypatch.setattr(
            settings, "onboarding_force_emails", "RON-TEST@EXAMPLE.COM"
        )
        _use_db(self._db())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200
        assert resp.json()["onboarding_token"]

    def test_force_path_skips_session_persistence(self, monkeypatch):
        # Force-list users must NOT have a workspace session created — the
        # onboarding wizard re-issues one at POST /onboarding/workspace.
        monkeypatch.setattr(settings, "onboarding_force_emails", self._EMAIL)
        db = self._db()
        _use_db(db)
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200
        assert not any(isinstance(o, AuthSession) for o in db.added)

    def test_force_email_still_requires_correct_password(self, monkeypatch):
        # Override must NOT bypass auth — wrong password is still 401.
        monkeypatch.setattr(settings, "onboarding_force_emails", self._EMAIL)
        _use_db(self._db())
        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": "wrong",
        })
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /auth/v2/refresh
# ---------------------------------------------------------------------------

class TestRefresh:
    def _make_refresh_token(self, *, session_id=SESSION_ID, token_version=1):
        return issue_refresh_token(
            user_id=USER_ID,
            session_id=session_id,
            token_version=token_version,
        )

    def _db_with_session(self, raw_token: str, *, revoked=False, expires_in=REFRESH_TOKEN_TTL):
        token_hash = hash_refresh_token(raw_token)
        session = AuthSession(
            id=SESSION_ID,
            user_id=USER_ID,
            workspace_id=WORKSPACE_ID,
            refresh_token_hash=token_hash,
            expires_at=_NOW + expires_in,
            revoked_at=_NOW if revoked else None,
        )
        user = _make_user()
        member = _make_member()
        return FakeDB(rows={
            AuthSession: [session],
            User: [user],
            WorkspaceMember: [member],
        })

    def test_happy_path_returns_new_token_pair(self):
        raw = self._make_refresh_token()
        _use_db(self._db_with_session(raw))
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert "refresh_token" in body
        # new refresh token must differ from old
        assert body["refresh_token"] != raw

    def test_bad_jwt_returns_401(self):
        _use_db(FakeDB())
        resp = client.post("/auth/v2/refresh", json={"refresh_token": "not.a.jwt"})
        assert resp.status_code == 401

    def test_revoked_session_returns_401(self):
        raw = self._make_refresh_token()
        _use_db(self._db_with_session(raw, revoked=True))
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 401

    def test_expired_session_returns_401(self):
        raw = self._make_refresh_token()
        _use_db(self._db_with_session(raw, expires_in=timedelta(seconds=-1)))
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 401

    def test_wrong_hash_returns_401(self):
        """Tampered refresh token bytes → hash mismatch → session not found.

        The endpoint looks up by BOTH session_id AND refresh_token_hash.
        FakeDB ignores filters, so we simulate "hash mismatch → not found"
        by returning an empty AuthSession list — equivalent to the real DB
        returning no rows when neither field matches.
        """
        raw = self._make_refresh_token()
        user = _make_user()
        # No session row returned → simulates hash mismatch
        _use_db(FakeDB(rows={AuthSession: [], User: [user], WorkspaceMember: [_make_member()]}))
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 401

    def test_token_version_mismatch_returns_401(self):
        raw = self._make_refresh_token(token_version=1)
        # User's token_version bumped to 2 (e.g., password changed)
        user = _make_user(token_version=2)
        token_hash = hash_refresh_token(raw)
        session = AuthSession(
            id=SESSION_ID, user_id=USER_ID, workspace_id=WORKSPACE_ID,
            refresh_token_hash=token_hash,
            expires_at=_NOW + REFRESH_TOKEN_TTL, revoked_at=None,
        )
        _use_db(FakeDB(rows={AuthSession: [session], User: [user], WorkspaceMember: [_make_member()]}))
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 401

    def test_deactivated_user_returns_403_account_deactivated(self):
        """NUM-1490: a deactivated account must not keep rotating sessions.

        The detail is machine-readable on purpose: the web app maps it to the
        "deactivated" sign-out reason the desktop sign-in shell surfaces.
        """
        raw = self._make_refresh_token()
        user = _make_user(is_active=False)
        token_hash = hash_refresh_token(raw)
        session = AuthSession(
            id=SESSION_ID, user_id=USER_ID, workspace_id=WORKSPACE_ID,
            refresh_token_hash=token_hash,
            expires_at=_NOW + REFRESH_TOKEN_TTL, revoked_at=None,
        )
        db = FakeDB(rows={AuthSession: [session], User: [user], WorkspaceMember: [_make_member()]})
        _use_db(db)
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 403
        assert resp.json()["detail"] == "account_deactivated"
        # The check runs BEFORE the rotation revokes the old session, so
        # re-activating the account restores the existing sign-in.
        assert db.rows[AuthSession][0].revoked_at is None

    def test_old_refresh_after_rotation_returns_401(self):
        """After a successful rotation the old token must not work again."""
        raw = self._make_refresh_token()
        db = self._db_with_session(raw)
        _use_db(db)
        # First rotation succeeds.
        resp = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp.status_code == 200

        # Now the old session is revoked.  Re-use old raw → should 401.
        # The FakeDB's session row has revoked_at set by the endpoint.
        session_row = db.rows[AuthSession][0]
        assert session_row.revoked_at is not None

        resp2 = client.post("/auth/v2/refresh", json={"refresh_token": raw})
        assert resp2.status_code == 401


# ---------------------------------------------------------------------------
# POST /auth/v2/logout
# ---------------------------------------------------------------------------

class TestLogout:
    def test_happy_path_revokes_session(self):
        principal = _make_principal()
        _use_principal(principal)
        session = _make_session()
        _use_db(FakeDB(rows={
            AuthSession: [session],
        }))
        resp = client.post("/auth/v2/logout")
        assert resp.status_code == 204
        assert session.revoked_at is not None

    def test_already_revoked_session_is_idempotent(self):
        principal = _make_principal()
        _use_principal(principal)
        session = _make_session(revoked=True)
        _use_db(FakeDB(rows={AuthSession: [session]}))
        resp = client.post("/auth/v2/logout")
        assert resp.status_code == 204

    def test_missing_session_still_returns_204(self):
        """No-session logout does not error; it's already gone."""
        principal = _make_principal()
        _use_principal(principal)
        _use_db(FakeDB(rows={AuthSession: []}))
        resp = client.post("/auth/v2/logout")
        assert resp.status_code == 204


# ---------------------------------------------------------------------------
# POST /auth/v2/switch-workspace
# ---------------------------------------------------------------------------

class TestSwitchWorkspace:
    def test_happy_path_returns_new_access_token(self):
        principal = _make_principal(workspace_id=WORKSPACE_ID)
        _use_principal(principal)
        member2 = WorkspaceMember(
            workspace_id=WORKSPACE2_ID,
            user_id=USER_ID,
            role="member",
        )
        session = _make_session()
        user = _make_user()
        _use_db(FakeDB(rows={
            WorkspaceMember: [member2],
            AuthSession: [session],
            User: [user],
        }))
        resp = client.post("/auth/v2/switch-workspace", json={
            "workspace_id": str(WORKSPACE2_ID),
        })
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert "token_type" in body
        # refresh_token must NOT appear in switch-workspace response
        assert "refresh_token" not in body

    def test_new_token_has_new_workspace_id(self):
        from jose import jwt as jose_jwt

        principal = _make_principal(workspace_id=WORKSPACE_ID)
        _use_principal(principal)
        member2 = WorkspaceMember(workspace_id=WORKSPACE2_ID, user_id=USER_ID, role="admin")
        session = _make_session()
        user = _make_user()
        _use_db(FakeDB(rows={
            WorkspaceMember: [member2],
            AuthSession: [session],
            User: [user],
        }))
        resp = client.post("/auth/v2/switch-workspace", json={
            "workspace_id": str(WORKSPACE2_ID),
        })
        assert resp.status_code == 200
        claims = jose_jwt.decode(
            resp.json()["access_token"], _SECRET, algorithms=["HS256"], audience="numi-app",
        )
        assert claims["workspace_id"] == str(WORKSPACE2_ID)
        assert claims["role"] == "admin"
        # session_id preserved
        assert claims["session_id"] == str(SESSION_ID)

    def test_non_member_workspace_returns_403(self):
        principal = _make_principal(workspace_id=WORKSPACE_ID)
        _use_principal(principal)
        # No membership row for WORKSPACE2_ID
        session = _make_session()
        user = _make_user()
        _use_db(FakeDB(rows={
            WorkspaceMember: [],  # no membership
            AuthSession: [session],
            User: [user],
        }))
        resp = client.post("/auth/v2/switch-workspace", json={
            "workspace_id": str(WORKSPACE2_ID),
        })
        assert resp.status_code == 403

    def test_session_workspace_id_updated_after_switch(self):
        """The session row's workspace_id must point to the new workspace
        so future current_principal calls pass the workspace-match check."""
        principal = _make_principal(workspace_id=WORKSPACE_ID)
        _use_principal(principal)
        member2 = WorkspaceMember(workspace_id=WORKSPACE2_ID, user_id=USER_ID, role="member")
        session = _make_session()
        user = _make_user()
        _use_db(FakeDB(rows={
            WorkspaceMember: [member2],
            AuthSession: [session],
            User: [user],
        }))
        resp = client.post("/auth/v2/switch-workspace", json={
            "workspace_id": str(WORKSPACE2_ID),
        })
        assert resp.status_code == 200
        # session.workspace_id should have been updated in-place
        assert session.workspace_id == WORKSPACE2_ID


# ---------------------------------------------------------------------------
# NUM-772 Eval 2 — Re-login determinism (email/password path)
#
# Repro for the production bug: a user with >1 workspace memberships
# re-logged in and got minted into the OLDEST workspace by created_at,
# not the one referenced by users.active_workspace_id. If that oldest
# workspace was unattested, the consent gate fired and (combined with
# Bug A) the dashboard rendered blank.
#
# Fix: auth_v2.login prefers user.active_workspace_id when the user is
# still a member, falling back to the oldest membership only when it's
# null/stale.
# ---------------------------------------------------------------------------


class _MembershipsFakeQuery:
    """Smart fake: distinguishes the active_workspace_id lookup
    (filter includes a workspace_id == X clause) from the fallback
    oldest-membership lookup (filter is user_id only)."""

    def __init__(self, active_member, oldest_member):
        self._active = active_member
        self._oldest = oldest_member
        self._filters_have_workspace_id = False

    def filter(self, *args, **kwargs):
        for clause in args:
            try:
                # Detect WorkspaceMember.workspace_id == X clauses.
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
    _MembershipsFakeQuery so we can observe whether the login path
    looked up by active_workspace_id or fell back to oldest-first.
    """

    def __init__(self, *, user, active_member, oldest_member):
        super().__init__(rows={User: [user], AuthSession: []})
        self._active_member = active_member
        self._oldest_member = oldest_member

    def query(self, model):
        if model is WorkspaceMember:
            return _MembershipsFakeQuery(self._active_member, self._oldest_member)
        return super().query(model)

    def get(self, model, pk):  # noqa: ARG002 — stub for SQLAlchemy 2.0 get()
        return None


class TestReloginDeterminism:
    """NUM-772 Eval 2: re-login mints a token whose workspace_id ==
    active_workspace_id when the user is still a member, regardless of
    membership creation order."""

    _EMAIL = "alice@example.com"
    _PASS = "correcthorse"

    def _user_with_active_w1(self):
        user = _make_user(email=self._EMAIL, password=self._PASS)
        # WORKSPACE_ID = W0 (oldest by created_at, unattested).
        # WORKSPACE2_ID = W1 (active + attested).
        user.active_workspace_id = WORKSPACE2_ID
        return user

    def test_login_prefers_active_workspace_over_oldest_membership(self):
        from jose import jwt as jose_jwt

        user = self._user_with_active_w1()
        oldest = _make_member(workspace_id=WORKSPACE_ID, role="rep")
        active = _make_member(workspace_id=WORKSPACE2_ID, role="manager")
        _use_db(_ReloginFakeDB(user=user, active_member=active, oldest_member=oldest))

        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200, resp.text

        claims = jose_jwt.decode(
            resp.json()["access_token"], _SECRET,
            algorithms=["HS256"], audience="numi-app",
        )
        # Must be the active workspace (W1), NOT the oldest (W0).
        assert claims["workspace_id"] == str(WORKSPACE2_ID)
        assert claims["role"] == "manager"

    def test_login_falls_back_to_oldest_when_active_workspace_id_is_null(self):
        from jose import jwt as jose_jwt

        user = _make_user(email=self._EMAIL, password=self._PASS)
        user.active_workspace_id = None
        oldest = _make_member(workspace_id=WORKSPACE_ID, role="manager")
        # No active membership to return — the lookup-by-workspace_id branch
        # must not run at all when active_workspace_id is None.
        _use_db(_ReloginFakeDB(user=user, active_member=None, oldest_member=oldest))

        resp = client.post("/auth/v2/login", json={
            "email": self._EMAIL, "password": self._PASS,
        })
        assert resp.status_code == 200, resp.text
        claims = jose_jwt.decode(
            resp.json()["access_token"], _SECRET,
            algorithms=["HS256"], audience="numi-app",
        )
        assert claims["workspace_id"] == str(WORKSPACE_ID)
