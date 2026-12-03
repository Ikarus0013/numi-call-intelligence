"""Tests for the copy-link workspace teammate invites (NUM-1365).

The surface behind the manager-only "Invite Teammates" sidebar button. These
run against the same self-contained ``FakeDB`` the rep-invite tests use — no
live Postgres. ``_FakeQuery.filter`` is a no-op, so workspace/email scoping in
the SQL is not exercised here (it is plain, correct query construction); what we
assert is the gating, the copy-link response shape, the no-SMTP guarantee, the
7-day expiry, idempotent re-invite, and that a minted token joins the workspace
as a *member* via the existing accept flow (single-use).

The "invitee sees ONLY shared meetings" half of the Done-when is enforced and
tested by the meeting ACL (NUM-1359/1360, ``test_meetings_acl_read.py``): this
endpoint only ever creates a plain ``WorkspaceMember(role="member")``, and
``visible_meetings_clause`` limits that member to workspace-visible + explicitly
shared recordings. It opens no meeting-read surface of its own.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal, get_db
from app.core.config import settings
from app.core.principal import Principal
from app.main import app
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services.invite import (
    generate_invite_token,
    hash_invite_token,
    verify_invite_signature,
)

_INVITE_SECRET = "test-invite-secret-32bytes!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
SESSION_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")
INVITE_ID = uuid.UUID("eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# FakeDB (mirrors tests/test_invites.py)
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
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


class FakeDB:
    def __init__(self, rows: dict[Any, list[Any]] | None = None) -> None:
        self.rows: dict[Any, list[Any]] = rows or {}
        self.added: list[Any] = []
        self.committed = False

    def query(self, model) -> _FakeQuery:
        return _FakeQuery(self.rows.get(model, []))

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        self.rows.setdefault(type(obj), []).append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _use_test_secrets(monkeypatch):
    monkeypatch.setattr(settings, "invite_secret", _INVITE_SECRET)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_principal, None)


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    # The shared accept flow rate-limits by IP; stub it for the join test.
    from app.core import rate_limit as rl

    monkeypatch.setattr(rl, "check_invite_activate_ip", lambda ip: None)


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


def _make_invite(
    *,
    raw_token: str | None = None,
    email: str = "teammate@example.com",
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
        role="rep",
        invited_by_rep_id=USER_ID,
        workspace_id=workspace_id,
        token_hash=hash_invite_token(raw),
        expires_at=_NOW - timedelta(hours=1) if expired else _NOW + timedelta(days=7),
        accepted_at=_NOW if accepted else None,
        revoked_at=_NOW if revoked else None,
        created_at=_NOW,
    )
    return inv, raw


# ---------------------------------------------------------------------------
# POST /api/workspace/invites — gating
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["rep", "member"])
def test_create_forbidden_for_non_manager(role):
    _use_db(FakeDB())
    _use_principal(role=role)
    r = client.post("/api/workspace/invites", json={"email": "x@example.com"})
    assert r.status_code == 403


@pytest.mark.parametrize("role", ["manager", "owner"])
def test_create_allowed_for_manager_and_owner(role):
    # Owner must pass: meeting-assistant workspaces run "owner" as the top role,
    # and the FE gates the button on (manager | owner) — the API must agree.
    _use_db(FakeDB())
    _use_principal(role=role)
    r = client.post("/api/workspace/invites", json={"email": "new@example.com"})
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# POST /api/workspace/invites — behaviour
# ---------------------------------------------------------------------------


def test_create_returns_copy_link_and_persists_member_invite():
    db = FakeDB()
    _use_db(db)
    _use_principal(role="manager")

    r = client.post("/api/workspace/invites", json={"email": "New@Example.com"})
    assert r.status_code == 200
    body = r.json()

    # Copy-link is present and valid, and the path is what the FE prefixes with
    # window.location.origin.
    token = body["token"]
    assert body["invite_path"] == f"/invite/{token}"
    assert verify_invite_signature(token) is True
    assert body["email"] == "new@example.com"  # normalised to lower-case
    assert body["status"] == "active"

    # Exactly one RepInvite persisted, as a member (role="rep") with the caller's
    # workspace, and its hash matches the returned raw token.
    invites = [o for o in db.added if isinstance(o, RepInvite)]
    assert len(invites) == 1
    inv = invites[0]
    assert inv.role == "rep"
    assert inv.workspace_id == WORKSPACE_ID
    assert inv.token_hash == hash_invite_token(token)
    assert db.committed is True


def test_create_expiry_is_seven_days():
    db = FakeDB()
    _use_db(db)
    _use_principal(role="manager")

    client.post("/api/workspace/invites", json={"email": "a@example.com"})
    inv = next(o for o in db.added if isinstance(o, RepInvite))
    assert inv.expires_at - inv.created_at == timedelta(days=7)


def test_create_no_smtp_dependency():
    # v1 is copy-link only: the module must not import an email transport, so a
    # broken/absent SMTP setup can never fail an invite.
    import app.api.workspace_invites as mod

    assert not hasattr(mod, "send_invite_email")


def test_create_conflicts_when_email_already_registered():
    existing = User(
        id=uuid.uuid4(),
        email="taken@example.com",
        name="Taken",
        role="member",
    )
    db = FakeDB(rows={User: [existing]})
    _use_db(db)
    _use_principal(role="manager")

    r = client.post("/api/workspace/invites", json={"email": "taken@example.com"})
    assert r.status_code == 409
    # No invite row written on the conflict path.
    assert not [o for o in db.added if isinstance(o, RepInvite)]


def test_create_revokes_prior_live_invite():
    prior, _ = _make_invite(email="dup@example.com", invite_id=uuid.uuid4())
    db = FakeDB(rows={RepInvite: [prior]})
    _use_db(db)
    _use_principal(role="manager")

    r = client.post("/api/workspace/invites", json={"email": "dup@example.com"})
    assert r.status_code == 200
    assert prior.revoked_at is not None  # old link killed → one live invite/email


def test_create_rejects_invalid_email():
    _use_db(FakeDB())
    _use_principal(role="manager")
    r = client.post("/api/workspace/invites", json={"email": "not-an-email"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# GET /api/workspace/invites
# ---------------------------------------------------------------------------


def test_list_forbidden_for_non_manager():
    _use_db(FakeDB())
    _use_principal(role="member")
    assert client.get("/api/workspace/invites").status_code == 403


def test_list_returns_pending_without_token():
    inv, _ = _make_invite(email="p@example.com")
    db = FakeDB(rows={RepInvite: [inv]})
    _use_db(db)
    _use_principal(role="manager")

    r = client.get("/api/workspace/invites")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["email"] == "p@example.com"
    assert rows[0]["status"] == "active"
    # The list must never leak the secret — only create reveals it, once.
    assert "token" not in rows[0]
    assert "token_hash" not in rows[0]


# ---------------------------------------------------------------------------
# DELETE /api/workspace/invites/{id}
# ---------------------------------------------------------------------------


def test_revoke_forbidden_for_non_manager():
    _use_db(FakeDB())
    _use_principal(role="rep")
    assert (
        client.delete(f"/api/workspace/invites/{INVITE_ID}").status_code == 403
    )


def test_revoke_marks_revoked():
    inv, _ = _make_invite()
    db = FakeDB(rows={RepInvite: [inv]})
    _use_db(db)
    _use_principal(role="manager")

    r = client.delete(f"/api/workspace/invites/{INVITE_ID}")
    assert r.status_code == 204
    assert inv.revoked_at is not None
    assert db.committed is True


def test_revoke_missing_is_404():
    db = FakeDB()  # no rows → query.first() is None
    _use_db(db)
    _use_principal(role="manager")
    assert client.delete(f"/api/workspace/invites/{INVITE_ID}").status_code == 404


# ---------------------------------------------------------------------------
# End-to-end: a minted token joins the workspace as a MEMBER (single-use)
# ---------------------------------------------------------------------------


def test_minted_token_joins_workspace_as_member():
    """A workspace-invite token, accepted via the shared public flow, creates a
    ``WorkspaceMember(role="member")`` in the inviting workspace — the join half
    of the Done-when."""
    inv, raw = _make_invite(email="joiner@example.com")
    db = FakeDB(rows={RepInvite: [inv], User: [], WorkspaceMember: []})
    _use_db(db)

    r = client.post(
        f"/api/invites/{raw}/accept",
        json={"password": "Str0ngPass99", "name": "Joiner"},
    )
    assert r.status_code == 200

    members = [o for o in db.added if isinstance(o, WorkspaceMember)]
    assert len(members) == 1
    assert members[0].role == "member"
    assert members[0].workspace_id == WORKSPACE_ID
    assert inv.accepted_at is not None  # consumed


def test_accepted_token_is_single_use():
    inv, raw = _make_invite(email="once@example.com", accepted=True)
    db = FakeDB(rows={RepInvite: [inv], User: [], WorkspaceMember: []})
    _use_db(db)
    r = client.post(
        f"/api/invites/{raw}/accept",
        json={"password": "Str0ngPass99", "name": "Once"},
    )
    assert r.status_code == 404  # already consumed


def test_expired_token_is_rejected():
    inv, raw = _make_invite(email="old@example.com", expired=True)
    db = FakeDB(rows={RepInvite: [inv], User: [], WorkspaceMember: []})
    _use_db(db)
    r = client.post(
        f"/api/invites/{raw}/accept",
        json={"password": "Str0ngPass99", "name": "Old"},
    )
    assert r.status_code == 404  # expired
