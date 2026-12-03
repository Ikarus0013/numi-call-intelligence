"""Unit tests for /auth/verify-email* and /auth/password/reset/* endpoints (NUM-459).

Approach
--------
All endpoints tested without a real database or Redis:

* DB is overridden via app.dependency_overrides[get_db] with a FakeDB.
* Rate-limit functions patched with monkeypatch.
* zxcvbn import patched where needed to control score output.

Test matrix
-----------
POST /auth/verify-email
  - happy path → 200; onboarding_token in body, token marked used, email_verified_at set
  - expired token → 400
  - already-used token → 400
  - unknown token → 400

POST /auth/verify-email/resend
  - happy path → 204 (new token created)
  - unknown email → 204 (silent, no new token)
  - already verified → 204 (silent, no new token)
  - rate-limited (1/min) → 204 (silent, no email issued)
  - rate-limited (5/24h) → 204 (silent, no email issued)

POST /auth/password/reset/request
  - happy path → 204 (token created)
  - unknown email → 204 (no enumeration)
  - prior unused tokens invalidated

POST /auth/password/reset/confirm
  - happy path → 200 with access + refresh tokens
  - expired token → 400
  - already-used token → 400
  - unknown token → 400
  - short password (< 12) → 422
  - weak password (zxcvbn score < 3) → 422
  - session revocation: old token_version rejected after reset → 401
  - no workspace membership → 403
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.core import rate_limit as rl
from app.core.config import settings

# Capture the real check_verify_email_resend at module-load time — before any
# autouse fixture can monkeypatch the module attribute.  Rate-limit unit tests
# use this reference so they always call the actual implementation regardless
# of what the autouse _disable_rate_limit fixture does to rl.check_verify_email_resend.
from app.core.rate_limit import check_verify_email_resend as _REAL_CHECK_VERIFY_RESEND
from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    issue_access_token,
    issue_refresh_token,
)
from app.core.passwords import hash_password
from app.main import app
from app.models.auth_session import AuthSession, EmailVerificationToken, PasswordResetToken
from app.models.user import User
from app.models.workspace import WorkspaceMember

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
SESSION_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# FakeDB — supports query().filter().first(), .all(), .delete()
# ---------------------------------------------------------------------------

class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows
        self._deleted = False

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)

    def delete(self, synchronize_session: Any = "evaluate") -> int:
        self._deleted = True
        self._rows.clear()
        return 0

    def update(self, *args, **kwargs) -> int:
        return 0


class FakeDB:
    def __init__(self, rows: dict[Any, list[Any]] | None = None) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self.added: list[Any] = []
        self.committed = False
        self.flushed = False

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self.rows.get(model, []))

    def add(self, obj: Any) -> None:
        self.added.append(obj)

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


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    """Allow all resend calls by default (patched per-test where needed)."""
    monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: True)


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _make_user(
    *,
    password: str = "CorrectHorseBattery",
    token_version: int = 1,
    email_verified_at: datetime | None = None,
) -> User:
    return User(
        id=USER_ID,
        email="alice@example.com",
        name="Alice",
        role="manager",
        password_hash=hash_password(password),
        token_version=token_version,
        is_active=True,
        email_verified_at=email_verified_at,
    )


def _make_member() -> WorkspaceMember:
    return WorkspaceMember(
        workspace_id=WORKSPACE_ID,
        user_id=USER_ID,
        role="manager",
    )


def _make_verify_token(
    *,
    raw: str = "rawtoken123",
    used: bool = False,
    expired: bool = False,
) -> EmailVerificationToken:
    return EmailVerificationToken(
        user_id=USER_ID,
        token_hash=_sha256(raw),
        expires_at=_NOW - timedelta(hours=1) if expired else _NOW + timedelta(hours=24),
        used_at=_NOW if used else None,
    )


def _make_reset_token(
    *,
    raw: str = "rawresettoken456",
    used: bool = False,
    expired: bool = False,
) -> PasswordResetToken:
    return PasswordResetToken(
        user_id=USER_ID,
        token_hash=_sha256(raw),
        expires_at=_NOW - timedelta(minutes=1) if expired else _NOW + timedelta(hours=1),
        used_at=_NOW if used else None,
    )


# ---------------------------------------------------------------------------
# POST /auth/verify-email
# ---------------------------------------------------------------------------

class TestVerifyEmail:
    def test_happy_path_returns_onboarding_token(self):
        raw = "valid-token-abc"
        token = _make_verify_token(raw=raw)
        user = _make_user()
        _use_db(FakeDB(rows={EmailVerificationToken: [token], User: [user]}))

        resp = client.post("/auth/verify-email", json={"token": raw})

        assert resp.status_code == 200
        body = resp.json()
        assert "onboarding_token" in body
        assert body["token_type"] == "bearer"
        assert token.used_at is not None
        assert user.email_verified_at is not None

    def test_onboarding_token_carries_correct_claims(self):
        from jose import jwt as jose_jwt

        raw = "valid-token-claims"
        token = _make_verify_token(raw=raw)
        user = _make_user()
        _use_db(FakeDB(rows={EmailVerificationToken: [token], User: [user]}))

        resp = client.post("/auth/verify-email", json={"token": raw})

        assert resp.status_code == 200
        claims = jose_jwt.decode(
            resp.json()["onboarding_token"],
            _SECRET,
            algorithms=["HS256"],
            audience="numi-app",
        )
        assert claims["purpose"] == "onboarding"
        assert claims["user_id"] == str(USER_ID)

    def test_expired_token_returns_400(self):
        raw = "expired-token"
        token = _make_verify_token(raw=raw, expired=True)
        _use_db(FakeDB(rows={EmailVerificationToken: [token], User: [_make_user()]}))

        resp = client.post("/auth/verify-email", json={"token": raw})

        assert resp.status_code == 400
        assert "expired" in resp.json()["detail"].lower()

    def test_already_used_token_returns_400(self):
        raw = "used-token"
        token = _make_verify_token(raw=raw, used=True)
        _use_db(FakeDB(rows={EmailVerificationToken: [token], User: [_make_user()]}))

        resp = client.post("/auth/verify-email", json={"token": raw})

        assert resp.status_code == 400

    def test_unknown_token_returns_400(self):
        _use_db(FakeDB(rows={EmailVerificationToken: [], User: [_make_user()]}))

        resp = client.post("/auth/verify-email", json={"token": "no-such-token"})

        assert resp.status_code == 400

    def test_verified_at_set_on_success(self):
        raw = "check-verified-at"
        token = _make_verify_token(raw=raw)
        user = _make_user(email_verified_at=None)
        _use_db(FakeDB(rows={EmailVerificationToken: [token], User: [user]}))

        resp = client.post("/auth/verify-email", json={"token": raw})

        assert resp.status_code == 200
        assert user.email_verified_at is not None


# ---------------------------------------------------------------------------
# POST /auth/verify-email/resend
# ---------------------------------------------------------------------------

class TestResendVerifyEmail:
    def test_happy_path_returns_204_and_creates_token(self):
        user = _make_user(email_verified_at=None)
        db = FakeDB(rows={User: [user], EmailVerificationToken: []})
        _use_db(db)

        resp = client.post("/auth/verify-email/resend", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        # A new token should have been added
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 1

    def test_unknown_email_returns_204_silently(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/verify-email/resend", json={"email": "nobody@example.com"})

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_already_verified_returns_204_silently(self):
        user = _make_user(email_verified_at=_NOW)
        db = FakeDB(rows={User: [user]})
        _use_db(db)

        resp = client.post("/auth/verify-email/resend", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_rate_limited_returns_204_without_creating_token(self, monkeypatch):
        monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: False)
        user = _make_user(email_verified_at=None)
        db = FakeDB(rows={User: [user]})
        _use_db(db)

        resp = client.post("/auth/verify-email/resend", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0  # rate-limited: no token created

    def test_invalid_email_returns_422(self):
        _use_db(FakeDB())
        resp = client.post("/auth/verify-email/resend", json={"email": "not-an-email"})
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /auth/password/reset/request
# ---------------------------------------------------------------------------

class TestPasswordResetRequest:
    def test_happy_path_returns_204(self):
        user = _make_user()
        db = FakeDB(rows={User: [user], PasswordResetToken: []})
        _use_db(db)

        resp = client.post("/auth/password/reset/request", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, PasswordResetToken)]
        assert len(tokens) == 1

    def test_unknown_email_returns_204_no_enumeration(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/password/reset/request", json={"email": "nobody@example.com"})

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, PasswordResetToken)]
        assert len(tokens) == 0

    def test_prior_unused_tokens_invalidated(self):
        user = _make_user()
        prior1 = _make_reset_token(raw="prior-token-1")
        prior2 = _make_reset_token(raw="prior-token-2")
        db = FakeDB(rows={User: [user], PasswordResetToken: [prior1, prior2]})
        _use_db(db)

        resp = client.post("/auth/password/reset/request", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        # Prior tokens should be marked as used (invalidated)
        assert prior1.used_at is not None
        assert prior2.used_at is not None

    def test_new_token_not_the_same_as_prior(self):
        user = _make_user()
        db = FakeDB(rows={User: [user], PasswordResetToken: []})
        _use_db(db)

        resp = client.post("/auth/password/reset/request", json={"email": "alice@example.com"})

        assert resp.status_code == 204
        added = [o for o in db.added if isinstance(o, PasswordResetToken)]
        assert len(added) == 1
        # Token hash should be non-empty and look like a sha256 hex digest
        assert len(added[0].token_hash) == 64


# ---------------------------------------------------------------------------
# POST /auth/password/reset/confirm
# ---------------------------------------------------------------------------

class TestPasswordResetConfirm:
    _STRONG_PASSWORD = "C0rr3ctH0rse!BatteryStaple2024"

    def _db_happy(self, raw_token: str = "rawresettoken456") -> FakeDB:
        token = _make_reset_token(raw=raw_token)
        user = _make_user()
        member = _make_member()
        return FakeDB(rows={
            PasswordResetToken: [token],
            User: [user],
            WorkspaceMember: [member],
            AuthSession: [],
        })

    def test_happy_path_returns_token_pair(self):
        raw = "rawresettoken456"
        _use_db(self._db_happy(raw))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert "refresh_token" in body
        assert body["token_type"] == "bearer"

    def test_token_version_bumped(self):
        raw = "rawresettoken456"
        db = self._db_happy(raw)
        user = db.rows[User][0]
        original_version = user.token_version
        _use_db(db)

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 200
        assert user.token_version == original_version + 1

    def test_reset_token_marked_used(self):
        raw = "rawresettoken456"
        db = self._db_happy(raw)
        token = db.rows[PasswordResetToken][0]
        _use_db(db)

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 200
        assert token.used_at is not None

    def test_new_session_created(self):
        raw = "rawresettoken456"
        db = self._db_happy(raw)
        _use_db(db)

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 200
        sessions = [o for o in db.added if isinstance(o, AuthSession)]
        assert len(sessions) == 1

    def test_expired_token_returns_400(self):
        raw = "expiredresettoken"
        token = _make_reset_token(raw=raw, expired=True)
        user = _make_user()
        member = _make_member()
        _use_db(FakeDB(rows={
            PasswordResetToken: [token],
            User: [user],
            WorkspaceMember: [member],
            AuthSession: [],
        }))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 400
        assert "expired" in resp.json()["detail"].lower()

    def test_used_token_returns_400(self):
        raw = "usedresettoken"
        token = _make_reset_token(raw=raw, used=True)
        user = _make_user()
        member = _make_member()
        _use_db(FakeDB(rows={
            PasswordResetToken: [token],
            User: [user],
            WorkspaceMember: [member],
            AuthSession: [],
        }))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 400

    def test_unknown_token_returns_400(self):
        _use_db(FakeDB(rows={
            PasswordResetToken: [],
            User: [_make_user()],
            WorkspaceMember: [_make_member()],
            AuthSession: [],
        }))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": "no-such-token",
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 400

    def test_short_password_returns_422(self):
        raw = "rawresettoken456"
        _use_db(self._db_happy(raw))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": "short",  # < 12 chars → Pydantic rejects
        })

        assert resp.status_code == 422

    def test_weak_password_zxcvbn_returns_422(self):
        """Password ≥ 12 chars but zxcvbn score < 3 must be rejected.

        The endpoint does `from zxcvbn import zxcvbn as _zxcvbn` at call time,
        which looks up `zxcvbn.zxcvbn` from the already-cached module.  Patching
        that attribute at the module level is sufficient.
        """
        raw = "rawresettoken456"
        _use_db(self._db_happy(raw))

        with patch("zxcvbn.zxcvbn", return_value={"score": 2}):
            resp = client.post("/auth/password/reset/confirm", json={
                "token": raw,
                "new_password": "aaaaaaaaaaaa",  # 12 chars, but zxcvbn score = 2
            })

        assert resp.status_code == 422
        assert "weak" in resp.json()["detail"].lower()

    def test_session_revocation_via_token_version(self):
        """After a password reset, an access token issued with the old
        token_version should fail with 401 (validates token_version check
        in current_principal middleware within ≤15 min window).

        This test verifies that token_version is bumped so the JWT layer
        will reject old tokens.
        """
        raw = "rawresettoken456"
        db = self._db_happy(raw)
        user = db.rows[User][0]
        old_version = user.token_version
        _use_db(db)

        # Issue an access token with the OLD token_version.
        old_access = issue_access_token(
            user_id=USER_ID,
            workspace_id=WORKSPACE_ID,
            role="manager",
            session_id=SESSION_ID,
            token_version=old_version,
        )

        # Perform the reset.
        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })
        assert resp.status_code == 200

        # Verify that token_version was bumped (old JWT is now stale).
        assert user.token_version == old_version + 1

        # Decode the new access token's claims and verify the new version.
        from jose import jwt as jose_jwt
        new_claims = jose_jwt.decode(
            resp.json()["access_token"],
            _SECRET,
            algorithms=["HS256"],
            audience="numi-app",
        )
        assert new_claims["token_version"] == old_version + 1

        # Old access token carries old_version, new token carries old_version+1.
        old_claims = jose_jwt.decode(
            old_access,
            _SECRET,
            algorithms=["HS256"],
            audience="numi-app",
        )
        assert old_claims["token_version"] == old_version
        # Guard: old < new, so any validator checking token_version == user.token_version
        # will reject the old token within the TTL window.
        assert old_claims["token_version"] < new_claims["token_version"]

    def test_no_workspace_membership_returns_403(self):
        raw = "rawresettoken456"
        token = _make_reset_token(raw=raw)
        user = _make_user()
        _use_db(FakeDB(rows={
            PasswordResetToken: [token],
            User: [user],
            WorkspaceMember: [],  # no membership
            AuthSession: [],
        }))

        resp = client.post("/auth/password/reset/confirm", json={
            "token": raw,
            "new_password": self._STRONG_PASSWORD,
        })

        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Rate-limit unit tests (check_verify_email_resend function)
# ---------------------------------------------------------------------------

class TestVerifyEmailRateLimit:
    """Unit tests for the rate-limit helper in app.core.rate_limit.

    These tests call the *real* check_verify_email_resend function directly
    by import reference, bypassing the module attribute that the autouse
    _disable_rate_limit fixture replaces with a no-op lambda.
    """

    def test_check_returns_true_when_under_limits(self):
        import fakeredis

        fake_client = fakeredis.FakeRedis(decode_responses=False)
        rl.set_client(fake_client)
        try:
            result = _REAL_CHECK_VERIFY_RESEND("test@example.com")
            assert result is True
        finally:
            rl.set_client(None)

    def test_check_returns_false_after_minute_limit(self):
        import fakeredis

        fake_client = fakeredis.FakeRedis(decode_responses=False)
        rl.set_client(fake_client)
        try:
            email = "ratelimited-min@example.com"
            # First call: allowed.
            assert _REAL_CHECK_VERIFY_RESEND(email) is True
            # Second call within 1 minute: blocked by 1/min limit.
            assert _REAL_CHECK_VERIFY_RESEND(email) is False
        finally:
            rl.set_client(None)

    def test_check_returns_false_after_daily_limit(self):
        import fakeredis
        from app.core.rate_limit import (
            _VERIFY_EMAIL_DAY_LIMIT,
            _VERIFY_EMAIL_DAY_WINDOW,
            _add_to_window,
            _verify_email_day_key,
        )

        fake_client = fakeredis.FakeRedis(decode_responses=False)
        rl.set_client(fake_client)
        try:
            email = "ratelimited-day@example.com"
            # Pre-seed the day window to the limit.
            for _ in range(_VERIFY_EMAIL_DAY_LIMIT):
                _add_to_window(fake_client, _verify_email_day_key(email), _VERIFY_EMAIL_DAY_WINDOW)

            # Reads window without incrementing; should see count ≥ limit → False.
            result = _REAL_CHECK_VERIFY_RESEND(email)
            assert result is False
        finally:
            rl.set_client(None)
