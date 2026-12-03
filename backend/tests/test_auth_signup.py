"""Unit tests for POST /auth/signup and POST /auth/resend-verification (NUM-608).

Approach
--------
All endpoints tested without a real database or Redis:

* DB is overridden via app.dependency_overrides[get_db] with a FakeDB.
* Rate-limit check_verify_email_resend is patched with monkeypatch.
* PostHog and email_loops are imported lazily inside the handlers, so they
  run in no-op mode (LOOPS_API_KEY and POSTHOG_API_KEY are empty in tests).

Test matrix
-----------
POST /auth/signup
  - happy path → 204; user + EmailVerificationToken created
  - duplicate email, unverified → 204 (resend token, idempotent)
  - duplicate email, verified → 204 (silent, no new token)
  - duplicate email, unverified, rate-limited → 204 (silent, no new token)
  - weak password (< 12 chars) → 422
  - weak password (missing char classes) → 422
  - name defaults to email prefix when omitted

POST /auth/resend-verification
  - happy path → 204; new EmailVerificationToken created
  - unknown email → 204 (silent, no token)
  - already verified → 204 (silent, no token)
  - rate-limited → 204 (silent, no token)
  - invalid email → 422
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.core import rate_limit as rl
from app.core.config import settings
from app.core.passwords import hash_password
from app.main import app
from app.models.auth_session import EmailVerificationToken
from app.models.user import User

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# FakeDB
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

    def all(self) -> list[Any]:
        return list(self._rows)

    def delete(self, synchronize_session: Any = "evaluate") -> int:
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
def _allow_signup_ip(monkeypatch):
    # NUM-1400: the signup IP bucket needs Redis; guardrail behaviour has its
    # own suite (test_signup_guardrails.py) — here it must never interfere.
    monkeypatch.setattr(rl, "check_signup_ip", lambda ip: None)


@pytest.fixture(autouse=True)
def _allow_resend(monkeypatch):
    """Default: all resend rate-limit checks pass."""
    monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: True)


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _make_user(*, email_verified: bool = False) -> User:
    return User(
        id=USER_ID,
        email="alice@example.com",
        name="Alice",
        role="manager",
        password_hash=hash_password("CorrectHorse!Battery1"),
        token_version=1,
        is_active=True,
        email_verified_at=_NOW if email_verified else None,
    )


# ---------------------------------------------------------------------------
# POST /auth/signup
# ---------------------------------------------------------------------------


class TestSignup:
    _STRONG_PASS = "CorrectHorse!Battery1"

    def test_happy_path_returns_204_and_creates_user(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "new@example.com",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 204
        users = [o for o in db.added if isinstance(o, User)]
        assert len(users) == 1
        assert users[0].email == "new@example.com"
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 1
        assert db.committed

    def test_happy_path_fires_user_registered(self):
        # NUM-1542: the password path must emit the account-creation event —
        # before this, a new signup was invisible in PostHog until verify.
        db = FakeDB(rows={User: []})
        _use_db(db)

        with patch("app.api.auth_signup.analytics.capture") as capture:
            resp = client.post("/auth/signup", json={
                "email": "new@example.com",
                "password": self._STRONG_PASS,
            })

        assert resp.status_code == 204
        events = [c.args[0] for c in capture.call_args_list]
        assert "user_registered" in events
        kwargs = capture.call_args_list[events.index("user_registered")].kwargs
        assert kwargs["email"] == "new@example.com"
        assert kwargs["email_domain"] == "example.com"
        assert kwargs["method"] == "password"

    def test_duplicate_email_fires_signup_failed_not_user_registered(self):
        existing = _make_user(email_verified=True)
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        with patch("app.api.auth_signup.analytics.capture") as capture:
            resp = client.post("/auth/signup", json={
                "email": existing.email,
                "password": self._STRONG_PASS,
            })

        assert resp.status_code == 204
        events = [c.args[0] for c in capture.call_args_list]
        assert "user_registered" not in events
        assert "signup_failed" in events

    def test_name_defaults_to_email_prefix(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "bob@example.com",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 204
        user_obj = next(o for o in db.added if isinstance(o, User))
        assert user_obj.name == "bob"

    def test_name_used_when_provided(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "carol@example.com",
            "password": self._STRONG_PASS,
            "name": "Carol Smith",
        })

        assert resp.status_code == 204
        user_obj = next(o for o in db.added if isinstance(o, User))
        assert user_obj.name == "Carol Smith"

    def test_duplicate_unverified_email_returns_204_and_resends(self):
        existing = _make_user(email_verified=False)
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "alice@example.com",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 204
        # No new User created — only a new verification token.
        new_users = [o for o in db.added if isinstance(o, User)]
        assert len(new_users) == 0
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 1

    def test_duplicate_verified_email_returns_204_no_new_token(self):
        existing = _make_user(email_verified=True)
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "alice@example.com",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 204
        # Verified address — silent, no new tokens created.
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_duplicate_unverified_rate_limited_returns_204_no_new_token(
        self, monkeypatch
    ):
        monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: False)
        existing = _make_user(email_verified=False)
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "alice@example.com",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_weak_password_too_short_returns_422(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "new@example.com",
            "password": "Short1!",  # < 12 chars
        })

        assert resp.status_code == 422

    def test_weak_password_missing_char_classes_returns_422(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        # 12+ chars but only one character class (all lowercase)
        resp = client.post("/auth/signup", json={
            "email": "new@example.com",
            "password": "alllowercase!",  # lowercase + special = only 2 classes
        })

        # Still fails if we only have 2 classes
        assert resp.status_code == 422

    def test_password_with_3_char_classes_accepted(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        # lowercase + uppercase + digit = 3 classes, 12 chars → accepted
        resp = client.post("/auth/signup", json={
            "email": "new@example.com",
            "password": "CorrectHorse12",
        })

        assert resp.status_code == 204

    def test_invalid_email_returns_422(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post("/auth/signup", json={
            "email": "not-an-email",
            "password": self._STRONG_PASS,
        })

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /auth/resend-verification
# ---------------------------------------------------------------------------


class TestResendVerification:
    def test_happy_path_returns_204_and_creates_token(self):
        user = _make_user(email_verified=False)
        db = FakeDB(rows={User: [user]})
        _use_db(db)

        resp = client.post(
            "/auth/resend-verification", json={"email": "alice@example.com"}
        )

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 1

    def test_unknown_email_returns_204_no_token(self):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post(
            "/auth/resend-verification", json={"email": "nobody@example.com"}
        )

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_already_verified_returns_204_no_token(self):
        user = _make_user(email_verified=True)
        db = FakeDB(rows={User: [user]})
        _use_db(db)

        resp = client.post(
            "/auth/resend-verification", json={"email": "alice@example.com"}
        )

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_rate_limited_returns_204_no_token(self, monkeypatch):
        monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: False)
        user = _make_user(email_verified=False)
        db = FakeDB(rows={User: [user]})
        _use_db(db)

        resp = client.post(
            "/auth/resend-verification", json={"email": "alice@example.com"}
        )

        assert resp.status_code == 204
        tokens = [o for o in db.added if isinstance(o, EmailVerificationToken)]
        assert len(tokens) == 0

    def test_invalid_email_returns_422(self):
        _use_db(FakeDB())
        resp = client.post(
            "/auth/resend-verification", json={"email": "not-an-email"}
        )
        assert resp.status_code == 422
