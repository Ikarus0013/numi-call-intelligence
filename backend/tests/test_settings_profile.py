"""Tests for the Settings IA endpoints — PATCH /users/me + POST /auth/password/change (NUM-756).

PATCH /users/me
  - happy path: name update → 200; user.name mutated
  - happy path: locale update → 200; user.locale mutated
  - both fields at once → 200; both mutated
  - no fields → 400
  - unsupported locale → 422
  - blank name → 422
  - oversize name → 422
  - GET /auth/v2/me returns locale field

POST /auth/password/change
  - happy path → 200 with new access + refresh tokens
  - wrong current_password → 400
  - new_password equals current → 400
  - short new_password (<12) → 422
  - weak new_password (zxcvbn score <3) → 422
  - account has no password (oauth-only) → 400
  - token_version bumped (revokes old JWTs)
  - existing sessions deleted; new session added
"""

from __future__ import annotations

import itertools
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.core.config import settings
from app.core.jwt import issue_access_token
from app.core.passwords import hash_password
from app.main import app
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember


client = TestClient(app)

# NUM-1195: these tests run against the real app.main app on purpose. Until
# NUM-1195 fixed the router order, admin_router's PATCH /users/{rep_id}
# (prefix="/users", registered first) captured every PATCH /users/me as
# rep_id="me" — managers got 404, reps 403, and profile save was dead in
# production from the day NUM-756 shipped. Going through `client` (not a
# router-only test app) is what pins the route as actually reachable.

_SECRET = "settings-profile-test-secret-32!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
SESSION_ID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")


# ---------------------------------------------------------------------------
# Fake DB — keyed by model name so the same fixture covers current_principal +
# the handler's own queries (User / WorkspaceMember / AuthSession / Workspace).
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, db: "FakeDB", models: tuple) -> None:
        self._db = db
        self._models = models

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def join(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def _rows(self) -> list[Any]:
        if len(self._models) == 1:
            return list(self._db.rows.get(self._models[0], []))
        # Entity-tuple query — /auth/v2/me does
        # query(WorkspaceMember, Workspace).join(...) to build the workspace
        # switcher. filter/join are no-ops here, so emulate the join as the
        # cross product of the per-model buckets; exact for the
        # single-workspace fixtures in this file.
        return [
            tuple(combo)
            for combo in itertools.product(
                *(self._db.rows.get(m, []) for m in self._models)
            )
        ]

    def first(self):
        rows = self._rows()
        return rows[0] if rows else None

    def all(self):
        return self._rows()

    def delete(self, synchronize_session: Any = "evaluate") -> int:
        rows = self._db.rows.get(self._models[0], [])
        n = len(rows)
        rows.clear()
        return n


class FakeDB:
    def __init__(self, rows: dict[type, list[Any]] | None = None) -> None:
        self.rows: dict[type, list[Any]] = rows or {}
        self.added: list[Any] = []
        self.committed = False

    def query(self, *targets):
        # Column queries (e.g. Workspace.consent_attested) — parent class is the
        # column owner. For the routes under test we only hit model-level queries.
        models = tuple(t if hasattr(t, "__name__") else Workspace for t in targets)
        return _FakeQuery(self, models)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.committed = True

    def refresh(self, obj: Any) -> None:
        return None

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _user(*, password: str = "C0rrectHorse!Battery2024", token_version: int = 1, locale: str | None = None) -> User:
    return User(
        id=USER_ID,
        email="alice@example.com",
        name="Alice",
        role="manager",
        password_hash=hash_password(password) if password else None,
        token_version=token_version,
        is_active=True,
        locale=locale,
    )


def _member(role: str = "manager") -> WorkspaceMember:
    return WorkspaceMember(workspace_id=WORKSPACE_ID, user_id=USER_ID, role=role)


def _session() -> AuthSession:
    return AuthSession(
        id=SESSION_ID,
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        refresh_token_hash="x" * 64,
        expires_at=datetime.now(timezone.utc) + timedelta(days=14),
        revoked_at=None,
    )


def _workspace() -> Workspace:
    ws = Workspace(id=WORKSPACE_ID, name="Acme")
    # consent_attested is referenced by /auth/v2/me; default-False shape is fine.
    ws.consent_attested = False
    # /auth/v2/me returns productMode: str; column defaults only apply on
    # flush, so set it explicitly on the fake row.
    ws.product_mode = "sales"
    return ws


def _token(**overrides) -> str:
    kwargs = dict(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="manager",
        session_id=SESSION_ID,
        token_version=1,
    )
    kwargs.update(overrides)
    return issue_access_token(**kwargs)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_db(**user_overrides) -> FakeDB:
    return FakeDB(
        rows={
            User: [_user(**user_overrides)],
            WorkspaceMember: [_member()],
            AuthSession: [_session()],
            Workspace: [_workspace()],
        }
    )


# ===========================================================================
# PATCH /users/me
# ===========================================================================


class TestUpdateMe:
    def test_update_name_happy_path(self):
        db = _build_db()
        _use_db(db)

        resp = client.patch("/users/me", json={"name": "Alice Updated"}, headers=_auth(_token()))

        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "Alice Updated"
        assert body["email"] == "alice@example.com"
        assert db.committed is True
        assert db.rows[User][0].name == "Alice Updated"

    def test_update_locale_happy_path(self):
        db = _build_db()
        _use_db(db)

        resp = client.patch("/users/me", json={"locale": "en"}, headers=_auth(_token()))

        assert resp.status_code == 200
        body = resp.json()
        assert body["locale"] == "en"
        assert db.rows[User][0].locale == "en"

    def test_update_locale_dutch_is_supported(self):
        # NUM-1332: NL pilots must be able to persist Dutch as their UI locale,
        # matching the Settings toggle (DE/EN/NL) and the nl.json message bundle.
        db = _build_db()
        _use_db(db)

        resp = client.patch("/users/me", json={"locale": "nl"}, headers=_auth(_token()))

        assert resp.status_code == 200
        body = resp.json()
        assert body["locale"] == "nl"
        assert db.rows[User][0].locale == "nl"

    def test_update_both_fields_at_once(self):
        db = _build_db()
        _use_db(db)

        resp = client.patch(
            "/users/me",
            json={"name": "Bob", "locale": "de"},
            headers=_auth(_token()),
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["name"] == "Bob"
        assert body["locale"] == "de"

    def test_empty_body_returns_400(self):
        _use_db(_build_db())

        resp = client.patch("/users/me", json={}, headers=_auth(_token()))

        assert resp.status_code == 400

    def test_unsupported_locale_returns_422(self):
        _use_db(_build_db())

        resp = client.patch("/users/me", json={"locale": "fr"}, headers=_auth(_token()))

        assert resp.status_code == 422

    def test_blank_name_returns_422(self):
        _use_db(_build_db())

        resp = client.patch("/users/me", json={"name": "   "}, headers=_auth(_token()))

        assert resp.status_code == 422

    def test_oversize_name_returns_422(self):
        _use_db(_build_db())

        resp = client.patch(
            "/users/me",
            json={"name": "x" * 81},
            headers=_auth(_token()),
        )

        assert resp.status_code == 422

    def test_unauthenticated_returns_401(self):
        _use_db(_build_db())
        resp = client.patch("/users/me", json={"name": "Alice"})
        assert resp.status_code == 401

    def test_name_is_stripped_before_save(self):
        db = _build_db()
        _use_db(db)

        resp = client.patch("/users/me", json={"name": "  Trimmed  "}, headers=_auth(_token()))

        assert resp.status_code == 200
        assert db.rows[User][0].name == "Trimmed"

    def test_auth_v2_me_returns_locale(self):
        db = _build_db(locale="en")
        _use_db(db)

        resp = client.get("/auth/v2/me", headers=_auth(_token()))

        assert resp.status_code == 200
        assert resp.json()["locale"] == "en"


# ===========================================================================
# POST /auth/password/change
# ===========================================================================


class TestPasswordChange:
    _STRONG = "C0rr3ctH0rse!BatteryStaple2024"
    _CURRENT = "C0rrectHorse!Battery2024"

    def test_happy_path_returns_token_pair(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": self._STRONG},
            headers=_auth(_token()),
        )

        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert "refresh_token" in body
        assert body["token_type"] == "bearer"

    def test_token_version_bumped(self):
        db = _build_db(password=self._CURRENT)
        user = db.rows[User][0]
        before = user.token_version
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": self._STRONG},
            headers=_auth(_token()),
        )

        assert resp.status_code == 200
        assert user.token_version == before + 1

    def test_existing_sessions_deleted_and_new_session_added(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": self._STRONG},
            headers=_auth(_token()),
        )

        assert resp.status_code == 200
        # The fake delete() empties the AuthSession rows; a fresh session is added.
        new_sessions = [o for o in db.added if isinstance(o, AuthSession)]
        assert len(new_sessions) == 1

    def test_wrong_current_password_returns_400(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": "wrong-password", "new_password": self._STRONG},
            headers=_auth(_token()),
        )

        assert resp.status_code == 400
        assert "current password" in resp.json()["detail"].lower()

    def test_new_equals_current_returns_400(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": self._CURRENT},
            headers=_auth(_token()),
        )

        assert resp.status_code == 400

    def test_short_new_password_returns_422(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": "short"},
            headers=_auth(_token()),
        )

        assert resp.status_code == 422

    def test_weak_new_password_returns_422(self):
        db = _build_db(password=self._CURRENT)
        _use_db(db)

        # 12+ chars but very common pattern → zxcvbn score < 3
        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": "password1234"},
            headers=_auth(_token()),
        )

        assert resp.status_code == 422

    def test_no_password_account_returns_400(self):
        db = _build_db(password="")
        # password="" → password_hash=None branch
        db.rows[User][0].password_hash = None
        _use_db(db)

        resp = client.post(
            "/auth/password/change",
            json={"current_password": "anything", "new_password": self._STRONG},
            headers=_auth(_token()),
        )

        assert resp.status_code == 400

    def test_unauthenticated_returns_401(self):
        _use_db(_build_db(password=self._CURRENT))
        resp = client.post(
            "/auth/password/change",
            json={"current_password": self._CURRENT, "new_password": self._STRONG},
        )
        assert resp.status_code == 401
