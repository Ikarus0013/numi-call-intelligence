"""NUM-603 §1 Acquisition events.

Each [S] event is fired through ``app.services.analytics.capture`` and
must carry the workspace/rep/plan props the taxonomy promises.

The auto-use mock in :mod:`tests.conftest` puts the posthog SDK in
``disabled`` mode for every test, so these assertions monkeypatch the
``capture`` symbol directly on the modules that import it lazily inside
the request handlers.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_onboarding_user_id, get_db
from app.core import rate_limit as rl
from app.core.config import settings
from app.core.passwords import hash_password
from app.legal.avv import AVV_DOCUMENT
from app.main import app
from app.models.auth_session import EmailVerificationToken
from app.models.user import User
from app.models.workspace import Workspace

_SECRET = "test-jwt-secret-32bytes!!!!!!!"
_NOW = datetime.now(timezone.utc)
_STRONG_PASS = "CorrectHorse!Battery1"

client = TestClient(app)


# ---------------------------------------------------------------------------
# Minimal FakeDB — mirrors tests/test_auth_signup.FakeDB but trimmed.
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def filter(self, *a, **kw) -> "_FakeQuery":
        return self

    def order_by(self, *a, **kw) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)

    def delete(self, synchronize_session: Any = "evaluate") -> int:
        self._rows.clear()
        return 0


class FakeDB:
    def __init__(self, rows: dict[Any, list[Any]] | None = None) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self.added: list[Any] = []
        self.committed = False

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self.rows.get(model, []))

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        cls = type(obj)
        self.rows.setdefault(cls, []).append(obj)

    def flush(self) -> None:
        # Real Session.flush applies Python-side scalar column defaults on
        # INSERT (e.g. Workspace.plan default="free"), so post-flush reads
        # in the handler see them. Mimic that for added rows.
        for obj in self.added:
            for col in type(obj).__table__.columns:
                default = getattr(col, "default", None)
                if (
                    default is not None
                    and default.is_scalar
                    and getattr(obj, col.key, None) is None
                ):
                    setattr(obj, col.key, default.arg)

    def commit(self) -> None:
        self.committed = True

    def refresh(self, obj: Any) -> None:
        pass

    def close(self) -> None:
        pass

    def execute(self, _statement, _params=None):
        """Swallow raw-SQL side effects (NUM-1192 house style).

        `activation.stamp_first_session` fires a raw UPDATE ... RETURNING
        during workspace creation. Returning an empty result makes the
        stamp report "already stamped" — the correct no-op for a fake with
        no real users table — so only `signup_completed` is captured and
        not a spurious `app_first_opened`.
        """

        class _EmptyResult:
            def first(self):
                return None

            def fetchone(self):
                return None

            @property
            def rowcount(self):
                return 0

        return _EmptyResult()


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
    app.dependency_overrides.pop(current_onboarding_user_id, None)


@pytest.fixture(autouse=True)
def _allow_resend(monkeypatch):
    monkeypatch.setattr(rl, "check_verify_email_resend", lambda email: True)


@pytest.fixture(autouse=True)
def _allow_signup_ip(monkeypatch):
    # NUM-1400: signup now checks a Redis IP bucket; guardrail behaviour has
    # its own suite (test_signup_guardrails.py) — no-op it here.
    monkeypatch.setattr(rl, "check_signup_ip", lambda ip: None)


@pytest.fixture()
def capture_mock(monkeypatch):
    """Mock the analytics.capture symbol — recording every call."""
    import app.services.analytics as analytics

    mock = MagicMock()
    monkeypatch.setattr(analytics, "capture", mock)
    return mock


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


# ---------------------------------------------------------------------------
# signup_failed
# ---------------------------------------------------------------------------


class TestSignupFailed:
    def test_duplicate_unverified_fires_signup_failed(self, capture_mock):
        existing = User(
            id=uuid.uuid4(),
            email="alice@example.com",
            name="Alice",
            role="manager",
            password_hash=hash_password(_STRONG_PASS),
            token_version=1,
            is_active=True,
            email_verified_at=None,
        )
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        resp = client.post(
            "/auth/signup",
            json={"email": "alice@example.com", "password": _STRONG_PASS},
        )

        assert resp.status_code == 204
        capture_mock.assert_called_once()
        args, kwargs = capture_mock.call_args
        assert args[0] == "signup_failed"
        assert kwargs["workspace_id"] is None
        assert kwargs["rep_id"] == str(existing.id)
        assert kwargs["reason"] == "duplicate_email"
        assert kwargs["email_domain"] == "example.com"

    def test_duplicate_verified_fires_signup_failed(self, capture_mock):
        existing = User(
            id=uuid.uuid4(),
            email="bob@example.com",
            name="Bob",
            role="manager",
            password_hash=hash_password(_STRONG_PASS),
            token_version=1,
            is_active=True,
            email_verified_at=_NOW,
        )
        db = FakeDB(rows={User: [existing]})
        _use_db(db)

        resp = client.post(
            "/auth/signup",
            json={"email": "bob@example.com", "password": _STRONG_PASS},
        )

        assert resp.status_code == 204
        capture_mock.assert_called_once()
        args, kwargs = capture_mock.call_args
        assert args[0] == "signup_failed"
        assert kwargs["reason"] == "duplicate_email"
        assert kwargs["email_domain"] == "example.com"

    def test_new_user_does_not_fire_signup_failed(self, capture_mock):
        db = FakeDB(rows={User: []})
        _use_db(db)

        resp = client.post(
            "/auth/signup",
            json={"email": "fresh@example.com", "password": _STRONG_PASS},
        )

        assert resp.status_code == 204
        # NUM-1542: fresh signups now fire user_registered; only signup_failed
        # must stay absent on the success path.
        fired = [c.args[0] for c in capture_mock.call_args_list]
        assert fired == ["user_registered"]


# ---------------------------------------------------------------------------
# email_verified
# ---------------------------------------------------------------------------


class TestEmailVerified:
    def test_verify_email_fires_email_verified_with_time(self, capture_mock):
        user_id = uuid.uuid4()
        user_created = _NOW - timedelta(minutes=42, seconds=10)
        user = User(
            id=user_id,
            email="alice@example.com",
            name="Alice",
            role="manager",
            password_hash=hash_password(_STRONG_PASS),
            token_version=1,
            is_active=True,
            email_verified_at=None,
            created_at=user_created,
        )

        # Pre-built verification token (sha256-hashed).
        import hashlib

        raw_token = "verify-token-abc"
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        token_row = EmailVerificationToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=_NOW + timedelta(hours=1),
        )

        db = FakeDB(
            rows={
                User: [user],
                EmailVerificationToken: [token_row],
            }
        )
        _use_db(db)

        resp = client.post("/auth/verify-email", json={"token": raw_token})

        assert resp.status_code == 200
        capture_mock.assert_called_once()
        args, kwargs = capture_mock.call_args
        assert args[0] == "email_verified"
        assert kwargs["workspace_id"] is None
        assert kwargs["rep_id"] == str(user_id)
        # ≥42m and a small margin for execution time.
        assert kwargs["time_to_verify_seconds"] >= 42 * 60


# ---------------------------------------------------------------------------
# signup_completed (onboarding/workspace)
# ---------------------------------------------------------------------------


class TestSignupCompleted:
    def test_create_workspace_fires_signup_completed_and_syncs(
        self, monkeypatch
    ):
        """Patch sync_* and capture together; assert all three fire."""
        import app.services.analytics as analytics

        capture_mock = MagicMock()
        sync_ws_mock = MagicMock()
        sync_rep_mock = MagicMock()
        monkeypatch.setattr(analytics, "capture", capture_mock)
        monkeypatch.setattr(analytics, "sync_workspace_props", sync_ws_mock)
        monkeypatch.setattr(analytics, "sync_rep_props", sync_rep_mock)

        user_id = uuid.uuid4()
        user = User(
            id=user_id,
            email="founder@acme.com",
            name="Founder",
            role="manager",
            password_hash=hash_password(_STRONG_PASS),
            token_version=1,
            is_active=True,
            email_verified_at=_NOW,
            created_at=_NOW - timedelta(minutes=2),
        )

        db = FakeDB(rows={User: [user]})
        # Workspace creation does a flush after each candidate slug; the
        # FakeDB.flush no-ops, so the first slug wins.
        _use_db(db)
        app.dependency_overrides[current_onboarding_user_id] = lambda: user_id

        resp = client.post(
            "/onboarding/workspace",
            json={
                "name": "Acme",
                "consent_attested": True,
                "consent_text_version": "2026-05-v1",
                "locale": "en",
            },
        )

        assert resp.status_code == 201, resp.text

        sync_ws_mock.assert_called_once()
        sync_rep_mock.assert_called_once()
        capture_mock.assert_called_once()
        args, kwargs = capture_mock.call_args
        assert args[0] == "signup_completed"
        assert kwargs["rep_id"] == str(user_id)
        assert uuid.UUID(kwargs["workspace_id"])  # well-formed
        assert kwargs["email_domain"] == "acme.com"
        # plan defaults to "free" on workspace creation
        assert kwargs["plan"] == "free"
        assert kwargs["consent_attested"] is True
