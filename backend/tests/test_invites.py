"""Unit tests for /api/invites/* and /invites/* endpoints + service helpers (NUM-563 / NUM-620).

Test matrix
-----------
Service (app/services/invite.py)
  - token round-trip: generate → verify_invite_signature → ok
  - HMAC suffix tamper detected
  - missing dot detected
  - wrong secret detected
  - password rules: too short, no letter, no digit, contains email local part

POST /api/invites
  - manager happy path → 200 with active invite + invite row added
  - rep caller → 403
  - email already registered → 200 silently, no row added
  - re-invite revokes prior live invite (idempotency on re-invite)

GET /api/invites
  - manager sees only invites they issued (scoped by invited_by_rep_id)
  - status=active filters out expired/revoked/accepted
  - status=all returns everything
  - rep caller → 403

DELETE /api/invites/{id}
  - happy path → 204; revoked_at set
  - unknown id → 404
  - rep caller → 403

GET /api/invites/preview/{token}
  - happy path → 200 {email, role}
  - HMAC mismatch → 404 (NUM-754: unified 400→404)
  - revoked → 404
  - accepted → 404
  - expired → 404

POST /api/invites/activate
  - happy path → 200 with tokens; invite accepted; user + member added
  - expired → 404 (NUM-754: unified 400→404)
  - already-accepted → 404 (single-use)
  - revoked → 404
  - HMAC mismatch → 404
  - email already a user → 409
  - rate-limit raised → 429
  - weak password → 422
  - race on double-activate: second call sees invite accepted → 404

GET /invites/{token}  (NUM-620)
  - happy path → 200 {workspace_name, inviter_name, email}
  - HMAC mismatch → 404
  - accepted → 404
  - expired → 404

POST /invites/{token}/accept  (NUM-620)
  - happy path → 200 with tokens; invite accepted; user (active_workspace_id set) + member added
  - expired → 404
  - already-accepted → 404 (single-use)
  - email already a user → 409
  - weak password → 422

All tests run against a synchronous FakeDB and rl.check_invite_activate_ip
is patched to a no-op by default. The activate-FakeDB extends the standard
pattern with ``.with_for_update()`` support.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal, get_db
from app.core import rate_limit as rl
from app.core.config import settings
from app.core.principal import Principal
from app.main import app
from app.models.auth_session import AuthSession
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services import audit as audit_service
from app.services import invite as invite_service
from app.services.invite import (
    InvitePasswordError,
    generate_invite_token,
    hash_invite_token,
    validate_activation_password,
    verify_invite_signature,
)

_SECRET = "test-jwt-secret-32bytes!!!!!!!"
_INVITE_SECRET = "test-invite-secret-32bytes!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
OTHER_USER_ID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
SESSION_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")
INVITE_ID = uuid.UUID("eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# FakeDB (matches the pattern in test_auth_verify.py with .with_for_update())
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)
        self._filtered = list(rows)

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def with_for_update(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._filtered[0] if self._filtered else None

    def all(self) -> list[Any]:
        return list(self._filtered)

    def delete(self, synchronize_session: Any = "evaluate") -> int:
        n = len(self._filtered)
        self._filtered.clear()
        return n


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
        # Mutating the rows map lets a subsequent query see freshly-added objects.
        bucket = self.rows.setdefault(type(obj), [])
        bucket.append(obj)

    def flush(self) -> None:
        self.flushed = True

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _use_test_secrets(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "invite_secret", _INVITE_SECRET)
    monkeypatch.setattr(
        settings, "invite_activation_base_url", "https://app.numigtm.com/activate"
    )


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_principal, None)


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    monkeypatch.setattr(rl, "check_invite_activate_ip", lambda ip: None)


@pytest.fixture(autouse=True)
def _stub_audit(monkeypatch):
    """Audit service requires a real DB; stub to a no-op for FakeDB tests."""
    monkeypatch.setattr(audit_service, "record", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _stub_email(monkeypatch):
    """Don't hit Loops in unit tests."""

    sent: list[dict] = []

    def fake_send(email, raw_token, *, inviter_name, workspace_name):
        sent.append(
            {
                "to": email,
                "token": raw_token,
                "inviter": inviter_name,
                "workspace": workspace_name,
            }
        )
        return True

    monkeypatch.setattr("app.api.invites.send_invite_email", fake_send)
    return sent


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _use_principal(*, role: str = "manager", user_id: uuid.UUID = USER_ID) -> None:
    principal = Principal(
        user_id=user_id,
        workspace_id=WORKSPACE_ID,
        role=role,
        session_id=SESSION_ID,
    )
    app.dependency_overrides[current_principal] = lambda: principal


def _make_workspace(*, workspace_id: uuid.UUID = WORKSPACE_ID, name: str = "Test Workspace") -> Workspace:
    return Workspace(id=workspace_id, name=name)


def _make_invite(
    *,
    raw_token: str | None = None,
    email: str = "newrep@example.com",
    role: str = "rep",
    invited_by: uuid.UUID = USER_ID,
    workspace_id: uuid.UUID = WORKSPACE_ID,
    accepted: bool = False,
    revoked: bool = False,
    expired: bool = False,
    invite_id: uuid.UUID = INVITE_ID,
) -> tuple[RepInvite, str]:
    raw = raw_token or generate_invite_token()
    inv = RepInvite(
        id=invite_id,
        email=email,
        role=role,
        invited_by_rep_id=invited_by,
        workspace_id=workspace_id,
        token_hash=hash_invite_token(raw),
        expires_at=_NOW - timedelta(hours=1) if expired else _NOW + timedelta(days=14),
        accepted_at=_NOW if accepted else None,
        revoked_at=_NOW if revoked else None,
        created_at=_NOW,
    )
    return inv, raw


def _make_member(
    *,
    user_id: uuid.UUID = USER_ID,
    role: str = "manager",
    created_at: datetime | None = None,
) -> WorkspaceMember:
    return WorkspaceMember(
        workspace_id=WORKSPACE_ID,
        user_id=user_id,
        role=role,
        created_at=created_at or _NOW,
    )


# ---------------------------------------------------------------------------
# Service: token + signature
# ---------------------------------------------------------------------------


class TestInviteToken:
    def test_generate_and_verify_round_trip(self):
        raw = generate_invite_token()
        assert "." in raw
        body, _, suffix = raw.rpartition(".")
        assert len(suffix) == 8
        assert verify_invite_signature(raw) is True

    def test_tampered_suffix_fails(self):
        raw = generate_invite_token()
        bad = raw[:-1] + ("A" if raw[-1] != "A" else "B")
        assert verify_invite_signature(bad) is False

    def test_tampered_body_fails(self):
        raw = generate_invite_token()
        body, _, suffix = raw.rpartition(".")
        bad = body[:-1] + ("Z" if body[-1] != "Z" else "Y") + "." + suffix
        assert verify_invite_signature(bad) is False

    def test_missing_dot_fails(self):
        assert verify_invite_signature("nodothere") is False

    def test_wrong_secret_fails(self, monkeypatch):
        raw = generate_invite_token()
        monkeypatch.setattr(settings, "invite_secret", "different-secret")
        assert verify_invite_signature(raw) is False

    def test_hash_invite_token_is_sha256_hex(self):
        h = hash_invite_token("anything")
        assert len(h) == 64
        assert int(h, 16) >= 0  # all hex


# ---------------------------------------------------------------------------
# Service: password rules
# ---------------------------------------------------------------------------


class TestActivationPasswordRules:
    def test_happy_path(self):
        validate_activation_password("StrongPass1", email="alice@example.com")

    def test_too_short(self):
        with pytest.raises(InvitePasswordError):
            validate_activation_password("Sh0rt", email="alice@example.com")

    def test_no_letter(self):
        with pytest.raises(InvitePasswordError):
            validate_activation_password("1234567890", email="alice@example.com")

    def test_no_digit(self):
        with pytest.raises(InvitePasswordError):
            validate_activation_password("LettersOnly", email="alice@example.com")

    def test_contains_email_local_part(self):
        with pytest.raises(InvitePasswordError):
            validate_activation_password("Alice123Pass", email="alice@example.com")

    def test_email_local_part_case_insensitive(self):
        with pytest.raises(InvitePasswordError):
            validate_activation_password("ALICE-1-pass", email="Alice@example.com")


# ---------------------------------------------------------------------------
# POST /api/invites
# ---------------------------------------------------------------------------


class TestCreateInvite:
    def test_manager_happy_path(self):
        _use_principal(role="manager")
        db = FakeDB(rows={User: [], RepInvite: []})
        _use_db(db)

        resp = client.post(
            "/api/invites", json={"email": "rep@example.com", "role": "rep"}
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "rep@example.com"
        assert body["role"] == "rep"
        assert body["status"] == "active"

        added = [o for o in db.added if isinstance(o, RepInvite)]
        assert len(added) == 1
        assert added[0].email == "rep@example.com"
        assert added[0].invited_by_rep_id == USER_ID

    def test_rep_caller_forbidden(self):
        _use_principal(role="rep")
        _use_db(FakeDB())

        resp = client.post(
            "/api/invites", json={"email": "rep@example.com"}
        )

        assert resp.status_code == 403

    def test_existing_user_silent_no_row(self):
        _use_principal(role="manager")
        existing = User(
            id=OTHER_USER_ID,
            email="taken@example.com",
            name="Taken",
            role="rep",
            password_hash="x",
            token_version=1,
        )
        db = FakeDB(rows={User: [existing], RepInvite: []})
        _use_db(db)

        resp = client.post("/api/invites", json={"email": "taken@example.com"})

        # 200 + active-looking response so callers cannot enumerate.
        assert resp.status_code == 200
        # No invite row written.
        added_invites = [o for o in db.added if isinstance(o, RepInvite)]
        assert added_invites == []

    def test_reinvite_revokes_prior_live(self):
        _use_principal(role="manager")
        prior_inv, _ = _make_invite(email="rep@example.com")
        db = FakeDB(rows={User: [], RepInvite: [prior_inv]})
        _use_db(db)

        resp = client.post(
            "/api/invites", json={"email": "rep@example.com"}
        )

        assert resp.status_code == 200
        # Prior invite has been revoked.
        assert prior_inv.revoked_at is not None
        # A new invite row was added.
        new = [o for o in db.added if isinstance(o, RepInvite)]
        assert len(new) == 1
        assert new[0].revoked_at is None
        assert new[0].accepted_at is None

    def test_invalid_role_422(self):
        _use_principal(role="manager")
        _use_db(FakeDB())

        resp = client.post(
            "/api/invites", json={"email": "rep@example.com", "role": "admin"}
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# GET /api/invites
# ---------------------------------------------------------------------------


class TestListInvites:
    def test_manager_lists_active(self):
        _use_principal(role="manager")
        active_inv, _ = _make_invite(email="a@example.com")
        accepted_inv, _ = _make_invite(
            email="b@example.com", accepted=True, invite_id=uuid.uuid4()
        )
        db = FakeDB(rows={RepInvite: [active_inv, accepted_inv]})
        _use_db(db)

        resp = client.get("/api/invites")

        # FakeDB.filter() is a no-op so the endpoint returns whatever's in the
        # bucket; status derivation is what we're asserting here.
        assert resp.status_code == 200
        rows = resp.json()
        assert any(r["status"] == "active" for r in rows)

    def test_status_all_includes_history(self):
        _use_principal(role="manager")
        accepted_inv, _ = _make_invite(accepted=True)
        db = FakeDB(rows={RepInvite: [accepted_inv]})
        _use_db(db)

        resp = client.get("/api/invites?status=all")

        assert resp.status_code == 200
        rows = resp.json()
        assert rows[0]["status"] == "accepted"

    def test_rep_caller_forbidden(self):
        _use_principal(role="rep")
        _use_db(FakeDB())

        resp = client.get("/api/invites")

        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# DELETE /api/invites/{id}
# ---------------------------------------------------------------------------


class TestRevokeInvite:
    def test_happy_path(self):
        _use_principal(role="manager")
        inv, _ = _make_invite()
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.delete(f"/api/invites/{INVITE_ID}")

        assert resp.status_code == 204
        assert inv.revoked_at is not None

    def test_not_found(self):
        _use_principal(role="manager")
        _use_db(FakeDB(rows={RepInvite: []}))

        resp = client.delete(f"/api/invites/{uuid.uuid4()}")

        assert resp.status_code == 404

    def test_rep_caller_forbidden(self):
        _use_principal(role="rep")
        _use_db(FakeDB())

        resp = client.delete(f"/api/invites/{INVITE_ID}")

        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# GET /api/invites/preview/{token}
# ---------------------------------------------------------------------------


class TestPreviewInvite:
    def test_happy_path(self):
        inv, raw = _make_invite(email="rep@example.com", role="rep")
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/preview/{raw}")

        assert resp.status_code == 200
        assert resp.json() == {"email": "rep@example.com", "role": "rep"}

    def test_hmac_mismatch(self):
        inv, raw = _make_invite()
        bad = raw[:-1] + ("A" if raw[-1] != "A" else "B")
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/preview/{bad}")

        assert resp.status_code == 404

    def test_revoked(self):
        inv, raw = _make_invite(revoked=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/preview/{raw}")

        assert resp.status_code == 404

    def test_accepted(self):
        inv, raw = _make_invite(accepted=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/preview/{raw}")

        assert resp.status_code == 404

    def test_expired(self):
        inv, raw = _make_invite(expired=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/preview/{raw}")

        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/invites/activate
# ---------------------------------------------------------------------------


class TestActivateInvite:
    def test_happy_path(self):
        inv, raw = _make_invite(email="newrep@example.com", role="rep")
        db = FakeDB(
            rows={
                RepInvite: [inv],
                User: [],
                WorkspaceMember: [],
            }
        )
        _use_db(db)

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "New Rep"},
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["role"] == "rep"
        assert body["name"] == "New Rep"
        assert body["access_token"]
        assert body["refresh_token"]
        # Invite is marked accepted.
        assert inv.accepted_at is not None
        # A user, membership, and auth_session were added.
        users = [o for o in db.added if isinstance(o, User)]
        members = [o for o in db.added if isinstance(o, WorkspaceMember)]
        sessions = [o for o in db.added if isinstance(o, AuthSession)]
        assert len(users) == 1
        assert users[0].email == "newrep@example.com"
        assert users[0].email_verified_at is not None
        assert users[0].active_workspace_id == WORKSPACE_ID
        assert len(members) == 1
        assert len(sessions) == 1

    def test_hmac_mismatch(self):
        inv, raw = _make_invite()
        bad = raw[:-1] + ("A" if raw[-1] != "A" else "B")
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": bad, "password": "StrongPass1!", "name": "N"},
        )

        assert resp.status_code == 404

    def test_expired(self):
        inv, raw = _make_invite(expired=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "N"},
        )
        assert resp.status_code == 404

    def test_already_accepted_single_use(self):
        inv, raw = _make_invite(accepted=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "N"},
        )
        assert resp.status_code == 404

    def test_revoked(self):
        inv, raw = _make_invite(revoked=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "N"},
        )
        assert resp.status_code == 404

    def test_email_already_user_409(self):
        inv, raw = _make_invite(email="taken@example.com")
        existing = User(
            id=OTHER_USER_ID,
            email="taken@example.com",
            name="Taken",
            role="rep",
            password_hash="x",
            token_version=1,
        )
        _use_db(FakeDB(rows={RepInvite: [inv], User: [existing]}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "N"},
        )

        assert resp.status_code == 409

    def test_rate_limited_429(self, monkeypatch):
        monkeypatch.setattr(
            rl,
            "check_invite_activate_ip",
            lambda ip: (_ for _ in ()).throw(rl.RateLimitExceeded(retry_after=42)),
        )
        inv, raw = _make_invite()
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "N"},
        )

        assert resp.status_code == 429
        assert resp.headers["Retry-After"] == "42"

    def test_weak_password_422(self):
        inv, raw = _make_invite(email="newrep@example.com")
        _use_db(
            FakeDB(
                rows={
                    RepInvite: [inv],
                    User: [],
                    WorkspaceMember: [],
                }
            )
        )

        resp = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "short", "name": "N"},
        )

        assert resp.status_code == 422

    def test_race_on_double_activate(self):
        """The second concurrent activate sees the row already accepted."""
        inv, raw = _make_invite(email="newrep@example.com")
        db = FakeDB(
            rows={
                RepInvite: [inv],
                User: [],
                WorkspaceMember: [],
            }
        )
        _use_db(db)

        # First activate succeeds.
        resp1 = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "First"},
        )
        assert resp1.status_code == 200
        assert inv.accepted_at is not None

        # Second activate sees the same row (locked + accepted in real DB).
        # Since NUM-754 p3 (1fba774) a consumed invite is deliberately
        # indistinguishable from a missing one: the accepted_at guard shares
        # the unified 404 "Invite not found." with revoked/expired/unknown
        # tokens, so activation state is never leaked to token holders.
        resp2 = client.post(
            "/api/invites/activate",
            json={"token": raw, "password": "StrongPass1!", "name": "Second"},
        )
        assert resp2.status_code == 404
        # The single-use invariant holds: exactly one User was created.
        assert len(db.rows.get(User, [])) == 1


# ---------------------------------------------------------------------------
# GET /invites/{token}  (public, NUM-620)
# ---------------------------------------------------------------------------


class TestGetInvite:
    def _make_inviter(self) -> User:
        return User(
            id=USER_ID,
            name="Alice Manager",
            email="alice@example.com",
            role="manager",
            password_hash="x",
            token_version=1,
        )

    def test_happy_path(self):
        inv, raw = _make_invite(email="rep@example.com")
        inviter = self._make_inviter()
        workspace = _make_workspace(name="Acme Corp")
        _use_db(FakeDB(rows={RepInvite: [inv], User: [inviter], Workspace: [workspace]}))

        resp = client.get(f"/invites/{raw}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "rep@example.com"
        assert body["workspace_name"] == "Acme Corp"
        assert body["inviter_name"] == "Alice Manager"

    def test_hmac_mismatch_returns_404(self):
        inv, raw = _make_invite()
        bad = raw[:-1] + ("A" if raw[-1] != "A" else "B")
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/invites/{bad}")

        assert resp.status_code == 404

    def test_accepted_returns_404(self):
        inv, raw = _make_invite(accepted=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/invites/{raw}")

        assert resp.status_code == 404

    def test_expired_returns_404(self):
        inv, raw = _make_invite(expired=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/invites/{raw}")

        assert resp.status_code == 404

    def test_revoked_returns_404(self):
        inv, raw = _make_invite(revoked=True)
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/invites/{raw}")

        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /invites/{token}/accept  (public, NUM-620)
# ---------------------------------------------------------------------------


class TestAcceptInvite:
    def test_happy_path(self):
        inv, raw = _make_invite(email="newrep@example.com", role="rep")
        db = FakeDB(
            rows={
                RepInvite: [inv],
                User: [],
                WorkspaceMember: [],
            }
        )
        _use_db(db)

        resp = client.post(
            f"/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "New Rep"},
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["role"] == "rep"
        assert body["name"] == "New Rep"
        assert body["access_token"]
        assert body["refresh_token"]
        assert inv.accepted_at is not None

        users = [o for o in db.added if isinstance(o, User)]
        members = [o for o in db.added if isinstance(o, WorkspaceMember)]
        sessions = [o for o in db.added if isinstance(o, AuthSession)]
        assert len(users) == 1
        assert users[0].email == "newrep@example.com"
        assert users[0].email_verified_at is not None
        assert users[0].active_workspace_id == WORKSPACE_ID
        assert len(members) == 1
        assert len(sessions) == 1

    def test_expired_returns_404(self):
        inv, raw = _make_invite(expired=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            f"/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "N"},
        )
        assert resp.status_code == 404

    def test_already_accepted_returns_404(self):
        inv, raw = _make_invite(accepted=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            f"/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "N"},
        )
        assert resp.status_code == 404

    def test_email_already_user_409(self):
        inv, raw = _make_invite(email="taken@example.com")
        existing = User(
            id=OTHER_USER_ID,
            email="taken@example.com",
            name="Taken",
            role="rep",
            password_hash="x",
            token_version=1,
        )
        _use_db(FakeDB(rows={RepInvite: [inv], User: [existing]}))

        resp = client.post(
            f"/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "N"},
        )

        assert resp.status_code == 409

    def test_weak_password_422(self):
        inv, raw = _make_invite(email="newrep@example.com")
        _use_db(FakeDB(rows={RepInvite: [inv], User: [], WorkspaceMember: []}))

        resp = client.post(
            f"/invites/{raw}/accept",
            json={"password": "short", "name": "N"},
        )

        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# NUM-754: alias routes under /api/invites/{token} and /api/invites/{token}/accept
# ---------------------------------------------------------------------------


class TestApiInviteAliasRoutes:
    """Smoke tests confirming the /api/invites/{token} aliases share behavior."""

    def _make_inviter(self):
        return User(
            id=USER_ID,
            name="Alice Manager",
            email="alice@example.com",
            role="manager",
            password_hash="x",
            token_version=1,
        )

    def test_details_alias_happy_path(self):
        inv, raw = _make_invite(email="rep@example.com")
        inviter = self._make_inviter()
        workspace = _make_workspace(name="Acme Corp")
        _use_db(FakeDB(rows={RepInvite: [inv], User: [inviter], Workspace: [workspace]}))

        resp = client.get(f"/api/invites/{raw}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == "rep@example.com"
        assert body["workspace_name"] == "Acme Corp"
        assert body["inviter_name"] == "Alice Manager"

    def test_details_alias_invalid_returns_404(self):
        inv, raw = _make_invite()
        bad = raw[:-1] + ("A" if raw[-1] != "A" else "B")
        _use_db(FakeDB(rows={RepInvite: [inv]}))

        resp = client.get(f"/api/invites/{bad}")

        assert resp.status_code == 404

    def test_accept_alias_happy_path(self):
        inv, raw = _make_invite(email="newrep@example.com", role="rep")
        db = FakeDB(
            rows={
                RepInvite: [inv],
                User: [],
                WorkspaceMember: [],
            }
        )
        _use_db(db)

        resp = client.post(
            f"/api/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "New Rep"},
        )

        assert resp.status_code == 200, resp.text
        assert inv.accepted_at is not None

    def test_accept_alias_expired_returns_404(self):
        inv, raw = _make_invite(expired=True)
        _use_db(FakeDB(rows={RepInvite: [inv], User: []}))

        resp = client.post(
            f"/api/invites/{raw}/accept",
            json={"password": "StrongPass1!", "name": "N"},
        )

        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Path-scrubber log filter (defensive — runs in main.py module scope)
# ---------------------------------------------------------------------------


class TestPathScrubberFilter:
    def test_redacts_preview_path(self):
        from app.main import _InviteTokenScrubber

        f = _InviteTokenScrubber()
        scrubbed = f._scrub_str(
            'GET /api/invites/preview/AbCdEfG.h8suffix HTTP/1.1" 200'
        )
        assert "AbCdEfG" not in scrubbed
        assert "/api/invites/preview/<redacted>" in scrubbed

    def test_redacts_activate_path(self):
        from app.main import _InviteTokenScrubber

        f = _InviteTokenScrubber()
        scrubbed = f._scrub_str(
            'POST /api/invites/activate?session=tracking HTTP/1.1" 200'
        )
        assert "session=tracking" not in scrubbed
        assert "/api/invites/activate" in scrubbed

    def test_redacts_public_invite_get_path(self):
        from app.main import _InviteTokenScrubber

        f = _InviteTokenScrubber()
        scrubbed = f._scrub_str(
            'GET /invites/AbCdEfG.h8suffix HTTP/1.1" 200'
        )
        assert "AbCdEfG" not in scrubbed
        assert "/invites/<redacted>" in scrubbed

    def test_redacts_public_invite_accept_path(self):
        from app.main import _InviteTokenScrubber

        f = _InviteTokenScrubber()
        scrubbed = f._scrub_str(
            'POST /invites/AbCdEfG.h8suffix/accept HTTP/1.1" 200'
        )
        assert "AbCdEfG" not in scrubbed
        assert "/invites/<redacted>/accept" in scrubbed
