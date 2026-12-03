"""Unit tests for /onboarding/* endpoints (NUM-611).

Approach
--------
* DB is overridden via ``app.dependency_overrides[get_db]`` with a
  ``FakeDB`` that stores incoming rows and replays queries the
  handlers run.
* The onboarding-JWT FastAPI dep is overridden to return a fixed
  user_id, except for the explicit expired-JWT case which exercises
  the real decode path.
* Outbound email is monkeypatched out (``send_invite_email``) so the
  invite branch never touches the network.

Test matrix
-----------
POST /onboarding/workspace
  - happy path → 201; paywall trio set; access + refresh tokens issued
  - missing consent → 422 (refuses to create workspace)
  - slug conflict → 409 once fallback exhausted
  - expired onboarding JWT → 401
  - email not yet verified → 403

POST /onboarding/invites
  - happy path → 200 with invites list + loops.so call dispatched
  - skip (empty list) → 200 with empty invites
  - already-registered email silently dropped → 200 without leak

GET /onboarding/call-sources
  - returns the three supported sources

POST /onboarding/call-source
  - manual_upload → 200, no redirect_url, completed=true
  - aircall → 200, redirect_url populated, completed=false

POST /onboarding/complete
  - happy path → 200, onboarded_at stamped, redirect_url to /dashboard
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_onboarding_user_id, get_db
from app.core.config import settings
from app.core.jwt import (
    ACCESS_TOKEN_TTL,
    ISSUER,
    AUDIENCE,
)
from jose import jwt as _jose_jwt
from app.main import app
from app.models.consent_attestation import ConsentAttestation
from app.models.auth_session import AuthSession
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.models.workspace_integration_interest import WorkspaceIntegrationInterest


# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

USER_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
WORKSPACE_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")

_NOW = datetime.now(timezone.utc)

client = TestClient(app)


# ---------------------------------------------------------------------------
# Fake DB
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = list(rows)

    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class FakeDB:
    """Lightweight fake session.

    The onboarding handlers add new rows and re-read them later in the
    same request, so ``add`` appends to the per-model bucket and
    subsequent ``query(Model)`` calls see them.
    """

    def __init__(self, rows: dict[type, list[Any]] | None = None) -> None:
        self.rows: dict[type, list[Any]] = rows or {}
        self.committed = False
        self.flushed = False
        self.fail_on_flush = False

    def query(self, target) -> _FakeQuery:
        # Support both query(Model) and query(Model.col) — the invites
        # handler reads existing User.email values via a column query.
        if hasattr(target, "class_"):
            model = target.class_
            rows = self.rows.get(model, [])
            attr = target.key
            return _FakeQuery([(getattr(r, attr),) for r in rows])
        return _FakeQuery(self.rows.get(target, []))

    def add(self, obj: Any) -> None:
        self.rows.setdefault(type(obj), []).append(obj)

    def flush(self) -> None:
        if self.fail_on_flush:
            from sqlalchemy.exc import IntegrityError

            raise IntegrityError("flush", {}, Exception("uq_slug"))
        self.flushed = True

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        # Pop the most-recent Workspace insert so the slug-retry loop in
        # create_workspace can try its next candidate.
        if Workspace in self.rows and self.rows[Workspace]:
            self.rows[Workspace].pop()

    def refresh(self, obj: Any) -> None:
        return None

    def close(self) -> None:
        return None

    def execute(self, _statement, _params=None):
        """Swallow raw-SQL side effects (NUM-1192).

        `activation.stamp_first_session` fires a raw UPDATE ... RETURNING as a
        best-effort analytics stamp. This fake had no `execute`, so every
        onboarding test that reached it died with an AttributeError — including
        the two that assert a new workspace reports the right `product_mode`,
        i.e. the coverage for "a fresh account lands in meeting mode".
        Returning an empty result makes the stamp report "already stamped",
        which is the correct no-op for a fake with no real users table.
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
    monkeypatch.setattr(settings, "frontend_url", "https://app.numigtm.com")
    monkeypatch.setattr(settings, "app_base_url", "https://api.numigtm.com")


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(current_onboarding_user_id, None)


@pytest.fixture(autouse=True)
def _stub_posthog(monkeypatch):
    monkeypatch.setattr(
        "app.core.posthog_client.capture",
        lambda **kwargs: None,
        raising=False,
    )


@pytest.fixture
def email_calls(monkeypatch):
    calls: list[dict[str, Any]] = []

    def _fake_send(email, raw_token, *, inviter_name, workspace_name):
        calls.append(
            {
                "email": email,
                "raw_token": raw_token,
                "inviter_name": inviter_name,
                "workspace_name": workspace_name,
            }
        )
        return True

    monkeypatch.setattr("app.api.onboarding.send_invite_email", _fake_send)
    return calls


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


def _use_user(user_id: uuid.UUID = USER_ID) -> None:
    app.dependency_overrides[current_onboarding_user_id] = lambda: user_id


def _make_user(
    *,
    email_verified_at: datetime | None = _NOW,
    active_workspace_id: uuid.UUID | None = None,
    is_active: bool = True,
) -> User:
    return User(
        id=USER_ID,
        email="alice@example.com",
        name="Alice",
        role="manager",
        password_hash="x",
        token_version=1,
        is_active=is_active,
        email_verified_at=email_verified_at,
        active_workspace_id=active_workspace_id,
    )


def _make_workspace(
    *,
    name: str = "Acme",
    slug: str = "acme",
    paywall_enabled: bool = True,
    calls_processed: int = 0,
    first_call_at: datetime | None = None,
    onboarded_at: datetime | None = None,
) -> Workspace:
    return Workspace(
        id=WORKSPACE_ID,
        name=name,
        slug=slug,
        paywall_enabled=paywall_enabled,
        calls_processed=calls_processed,
        first_call_at=first_call_at,
        onboarded_at=onboarded_at,
        consent_attested=True,
        consent_attested_at=_NOW,
        consent_attested_by_user_id=USER_ID,
        consent_copy_version="consent.v1.2026-05-29",
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _onboarding_token(
    *,
    user_id: uuid.UUID = USER_ID,
    ttl: timedelta = ACCESS_TOKEN_TTL,
    now: datetime | None = None,
) -> str:
    moment = now or _NOW
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(user_id),
        "user_id": str(user_id),
        "purpose": "onboarding",
        "iat": int(moment.timestamp()),
        "exp": int((moment + ttl).timestamp()),
        "jti": str(uuid.uuid4()),
    }
    return _jose_jwt.encode(claims, _SECRET, algorithm="HS256")


# ---------------------------------------------------------------------------
# POST /onboarding/workspace
# ---------------------------------------------------------------------------


def test_create_workspace_happy_path():
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme GmbH",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
            "locale": "de",
        },
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["workspace"]["name"] == "Acme GmbH"
    assert body["workspace"]["slug"].startswith("acme-gmbh")
    # Paywall trio is the load-bearing contract of this slice.
    assert body["workspace"]["paywall_enabled"] is True
    assert body["workspace"]["calls_processed"] == 0
    assert body["workspace"]["first_call_at"] is None
    assert body["access_token"]
    assert body["refresh_token"]
    assert body["token_type"] == "bearer"

    # Side-effects: workspace, member, attestation, session were added.
    assert any(isinstance(r, Workspace) for r in db.rows.get(Workspace, []))
    member = next(iter(db.rows.get(WorkspaceMember, [])), None)
    assert member is not None
    assert member.role == "manager"
    attestation = next(iter(db.rows.get(ConsentAttestation, [])), None)
    assert attestation is not None
    assert attestation.copy_version == "consent.v1.2026-05-29"
    session_row = next(iter(db.rows.get(AuthSession, [])), None)
    assert session_row is not None
    # User row should have been stamped with active_workspace_id.
    assert db.rows[User][0].active_workspace_id == db.rows[Workspace][0].id


def test_create_workspace_missing_consent_rejected():
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme",
            "consent_attested": False,
            "consent_text_version": "consent.v1.2026-05-29",
        },
    )

    assert resp.status_code == 422
    assert "consent" in resp.json()["detail"].lower()
    # No workspace, no member, no session.
    assert not db.rows.get(Workspace)
    assert not db.rows.get(WorkspaceMember)
    assert not db.rows.get(AuthSession)


def test_create_workspace_email_not_verified_rejected():
    db = FakeDB(rows={User: [_make_user(email_verified_at=None)]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
        },
    )

    assert resp.status_code == 403
    assert "verified" in resp.json()["detail"].lower()


def test_create_workspace_slug_conflict_returns_409():
    db = FakeDB(rows={User: [_make_user()]})
    db.fail_on_flush = True
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
        },
    )

    assert resp.status_code == 409
    assert "slug" in resp.json()["detail"].lower()


def test_create_workspace_expired_onboarding_jwt_rejected():
    """Real JWT decode path — no current_onboarding_user_id override."""
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)

    expired = _onboarding_token(
        now=_NOW - timedelta(hours=2), ttl=timedelta(minutes=15)
    )
    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
        },
        headers=_bearer(expired),
    )

    assert resp.status_code == 401
    assert "onboarding" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# NUM-783: idempotent POST /onboarding/workspace for force-list users
# ---------------------------------------------------------------------------


def test_force_email_with_existing_workspace_returns_existing_not_new(monkeypatch):
    """Re-running the wizard against a force-list account must reuse the
    existing workspace + leave consent_attested_at / onboarded_at untouched,
    so the test loop never accumulates orphan workspaces.
    """
    monkeypatch.setattr(settings, "onboarding_force_emails", "alice@example.com")

    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace(onboarded_at=_NOW)
    original_consent_at = workspace.consent_attested_at
    original_onboarded_at = workspace.onboarded_at
    member = WorkspaceMember(
        workspace_id=WORKSPACE_ID, user_id=USER_ID, role="manager"
    )
    db = FakeDB(rows={
        User: [user],
        Workspace: [workspace],
        WorkspaceMember: [member],
    })
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Different Name GmbH",  # ignored — existing workspace kept
            "consent_attested": True,
            "consent_text_version": "consent.v2.NEW",
            "locale": "de",
        },
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    # Existing workspace identity preserved.
    assert body["workspace"]["id"] == str(WORKSPACE_ID)
    assert body["workspace"]["name"] == "Acme"  # NOT "Different Name GmbH"
    # Fresh session tokens issued so the wizard can continue.
    assert body["access_token"]
    assert body["refresh_token"]

    # Only ONE workspace row exists — no orphan.
    assert len(db.rows.get(Workspace, [])) == 1
    # Consent attestation + onboarded_at NOT mutated by the override
    # (load-bearing safety property from the issue acceptance criteria).
    assert workspace.consent_attested_at == original_consent_at
    assert workspace.onboarded_at == original_onboarded_at
    assert workspace.consent_copy_version == "consent.v1.2026-05-29"
    # No new ConsentAttestation ledger row written.
    assert not db.rows.get(ConsentAttestation, [])


def test_force_email_with_no_workspace_falls_through_to_normal_create(monkeypatch):
    """First-run force-list user still gets a fresh workspace — the override
    only kicks in when active_workspace_id is set.
    """
    monkeypatch.setattr(settings, "onboarding_force_emails", "alice@example.com")
    db = FakeDB(rows={User: [_make_user(active_workspace_id=None)]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme GmbH",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
            "locale": "de",
        },
    )

    assert resp.status_code == 201, resp.text
    # Normal create path: new workspace row + member + attestation written.
    assert len(db.rows.get(Workspace, [])) == 1
    assert db.rows.get(WorkspaceMember)
    assert db.rows.get(ConsentAttestation)


def test_non_force_email_with_existing_workspace_creates_second(monkeypatch):
    """Default no-op: a user NOT in the allowlist who somehow re-posts gets
    the original behaviour (a second workspace), proving the override is
    strictly opt-in and never triggers for real users by accident.
    """
    monkeypatch.setattr(settings, "onboarding_force_emails", "")

    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={
        User: [user],
        Workspace: [workspace],
    })
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Second WS",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
            "locale": "de",
        },
    )

    assert resp.status_code == 201
    # Two workspaces exist — original + new (no idempotency for non-force users).
    assert len(db.rows.get(Workspace, [])) == 2


# ---------------------------------------------------------------------------
# POST /onboarding/invites
# ---------------------------------------------------------------------------


def test_create_invites_happy_path(email_calls):
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/invites",
        json={
            "invites": [
                {"email": "bob@example.com", "role": "rep"},
                {"email": "carol@example.com", "role": "manager"},
            ]
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["invites"]) == 2
    emails = {i["email"] for i in body["invites"]}
    assert emails == {"bob@example.com", "carol@example.com"}
    # Loops emails dispatched for each new invite.
    sent = {c["email"] for c in email_calls}
    assert sent == {"bob@example.com", "carol@example.com"}
    # Workspace name carried into the template variables.
    assert all(c["workspace_name"] == "Acme" for c in email_calls)


def test_create_invites_skip_empty_list(email_calls):
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/invites", json={"invites": []})

    assert resp.status_code == 200
    assert resp.json() == {"invites": []}
    assert email_calls == []


def test_create_invites_drops_existing_user_silently(email_calls):
    """Pre-existing email must not produce an invite row or leak via response."""
    existing = User(
        id=uuid.uuid4(),
        email="bob@example.com",
        name="Bob",
        role="rep",
        password_hash="x",
        token_version=1,
        is_active=True,
    )
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user, existing], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/invites",
        json={"invites": [{"email": "bob@example.com", "role": "rep"}]},
    )

    assert resp.status_code == 200
    assert resp.json()["invites"] == []
    assert email_calls == []


# ---------------------------------------------------------------------------
# GET /onboarding/call-sources
# ---------------------------------------------------------------------------


def test_list_call_sources_returns_supported_set():
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)
    _use_user()

    resp = client.get("/onboarding/call-sources")

    assert resp.status_code == 200
    ids = {s["id"] for s in resp.json()["sources"]}
    assert ids == {"aircall", "hubspot_calls", "manual_upload"}
    # manual_upload must be the only auth=none source.
    none_auth = [s for s in resp.json()["sources"] if s["auth"] == "none"]
    assert len(none_auth) == 1
    assert none_auth[0]["id"] == "manual_upload"


# ---------------------------------------------------------------------------
# POST /onboarding/call-source
# ---------------------------------------------------------------------------


def test_select_call_source_manual_upload_completes():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/call-source", json={"source_type": "manual_upload"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["completed"] is True
    assert body["redirect_url"] is None
    assert workspace.pending_call_source == "manual_upload"


def test_select_call_source_aircall_returns_redirect_url():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/call-source", json={"source_type": "aircall"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["completed"] is False
    assert body["redirect_url"]
    assert body["redirect_url"].startswith("https://api.numigtm.com/integrations/aircall/start")
    assert "workspace_id=" in body["redirect_url"]
    assert workspace.pending_call_source == "aircall"


# ---------------------------------------------------------------------------
# POST /onboarding/integration-interest
# ---------------------------------------------------------------------------


def _interest_rows(db: FakeDB) -> list[WorkspaceIntegrationInterest]:
    return db.rows.get(WorkspaceIntegrationInterest, [])


def test_integration_interest_records_rows():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/integration-interest",
        json={"tools": ["ms-teams", "zoom", "gong"]},
    )

    assert resp.status_code == 200
    assert resp.json()["recorded"] == ["ms-teams", "zoom", "gong"]
    rows = _interest_rows(db)
    assert {r.tool_slug for r in rows} == {"ms-teams", "zoom", "gong"}
    assert all(r.workspace_id == WORKSPACE_ID for r in rows)
    assert all(r.other_text is None for r in rows)
    assert db.committed is True


def test_integration_interest_other_stores_free_text_verbatim():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/integration-interest",
        json={"tools": ["other", "zoom"], "other_text": "  Talkdesk  "},
    )

    assert resp.status_code == 200
    rows = {r.tool_slug: r for r in _interest_rows(db)}
    assert rows["other"].other_text == "Talkdesk"
    # other_text only attaches to the `other` row, never to real slugs.
    assert rows["zoom"].other_text is None


def test_integration_interest_rejects_unknown_slug():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/integration-interest",
        json={"tools": ["zoom", "salesforce-dialer"]},
    )

    assert resp.status_code == 422
    assert _interest_rows(db) == []


def test_integration_interest_rejects_overlong_other_text():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/integration-interest",
        json={"tools": ["other"], "other_text": "x" * 101},
    )

    assert resp.status_code == 422
    assert _interest_rows(db) == []


def test_integration_interest_skips_duplicates_idempotently():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    existing = WorkspaceIntegrationInterest(
        id=uuid.uuid4(),
        workspace_id=WORKSPACE_ID,
        tool_slug="zoom",
        other_text=None,
    )
    db = FakeDB(
        rows={
            User: [user],
            Workspace: [workspace],
            WorkspaceIntegrationInterest: [existing],
        }
    )
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/integration-interest",
        json={"tools": ["zoom", "zoom", "pipedrive"]},
    )

    assert resp.status_code == 200
    assert resp.json()["recorded"] == ["pipedrive"]
    slugs = [r.tool_slug for r in _interest_rows(db)]
    assert sorted(slugs) == ["pipedrive", "zoom"]


def test_integration_interest_requires_at_least_one_tool():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace()
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/integration-interest", json={"tools": []})

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /onboarding/complete
# ---------------------------------------------------------------------------


def test_complete_stamps_onboarded_at_and_returns_redirect():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    # NUM-1520: explicit sales mode — the model default is now "meeting", and
    # the /dashboard landing exists only for sales workspaces while the
    # sales surface is enabled (conftest runs the suite with the flag on).
    workspace = _make_workspace(onboarded_at=None)
    workspace.product_mode = "sales"
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/complete")

    assert resp.status_code == 200
    assert resp.json()["redirect_url"] == "https://app.numigtm.com/dashboard"
    assert workspace.onboarded_at is not None
    assert db.committed is True


def test_complete_sales_workspace_lands_in_meetings_when_surface_killed(monkeypatch):
    """NUM-1520: with SALES_SURFACE_ENABLED off, even a sales-mode workspace
    is sent to /meetings — /dashboard has no backing API."""
    from app.core.config import settings as app_settings

    monkeypatch.setattr(app_settings, "sales_surface_enabled", False)
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace(onboarded_at=None)
    workspace.product_mode = "sales"
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/complete")

    assert resp.status_code == 200
    assert resp.json()["redirect_url"] == "https://app.numigtm.com/meetings"


def test_complete_idempotent_when_already_onboarded():
    already = _NOW - timedelta(days=1)
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace(onboarded_at=already)
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/complete")

    assert resp.status_code == 200
    # onboarded_at preserved at the original timestamp.
    assert workspace.onboarded_at == already


# NUM-1166: meeting-mode branch — the wizard reads product_mode from the
# workspace-creation response and the server-side complete redirect honours it.
def test_create_workspace_response_carries_product_mode():
    db = FakeDB(rows={User: [_make_user()]})
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Acme GmbH",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
            "locale": "de",
        },
    )

    assert resp.status_code == 201, resp.text
    # NUM-1192 (SProj3 D1): a brand-new account must land in the meeting
    # assistant, not the sales app — that is the first thing a trial user sees.
    # The assertion used to expect "sales" and was never reached, because this
    # test died in `activation.stamp_first_session` before getting here; it
    # went stale when NUM-1152 flipped the shipped default. Assert against the
    # setting AND pin the shipped value, so a config change that would strand
    # signups in the wrong shell fails here.
    assert settings.default_product_mode == "meeting"
    assert resp.json()["product_mode"] == settings.default_product_mode


def test_reuse_existing_meeting_workspace_returns_meeting_product_mode(monkeypatch):
    monkeypatch.setattr(settings, "onboarding_force_emails", "alice@example.com")
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace(onboarded_at=_NOW)
    workspace.product_mode = "meeting"
    member = WorkspaceMember(
        workspace_id=WORKSPACE_ID, user_id=USER_ID, role="manager"
    )
    db = FakeDB(rows={
        User: [user],
        Workspace: [workspace],
        WorkspaceMember: [member],
    })
    _use_db(db)
    _use_user()

    resp = client.post(
        "/onboarding/workspace",
        json={
            "name": "Whatever",
            "consent_attested": True,
            "consent_text_version": "consent.v1.2026-05-29",
            "locale": "en",
        },
    )

    assert resp.status_code == 201, resp.text
    assert resp.json()["product_mode"] == "meeting"


def test_complete_meeting_mode_redirects_to_meetings():
    user = _make_user(active_workspace_id=WORKSPACE_ID)
    workspace = _make_workspace(onboarded_at=None)
    workspace.product_mode = "meeting"
    db = FakeDB(rows={User: [user], Workspace: [workspace]})
    _use_db(db)
    _use_user()

    resp = client.post("/onboarding/complete")

    assert resp.status_code == 200
    assert resp.json()["redirect_url"] == "https://app.numigtm.com/meetings"
    assert workspace.onboarded_at is not None
