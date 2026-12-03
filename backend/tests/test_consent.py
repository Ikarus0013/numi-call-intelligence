"""Tests for the workspace consent endpoint + gate middleware (NUM-583)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.consent import CONSENT_COPY_VERSION
from app.core import jwt as jwtmod  # noqa: F401 — symbol kept for parity with other tests
from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import issue_access_token
from app.main import app
from app.models.auth_session import AuthSession
from app.models.consent_attestation import ConsentAttestation
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

client = TestClient(app)

_SECRET = "middleware-test-secret-32bytes!!"

USER_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
WORKSPACE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SESSION_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


class _FakeQuery:
    def __init__(self, db, model):
        self._db = db
        self._model = model

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        # Workspace.consent_attested column passes through as Workspace row.
        if isinstance(self._model, type):
            return self._db.rows.get(self._model.__name__)
        return None

    def scalar(self):
        ws = self._db.rows.get("Workspace")
        if ws is None:
            return None
        return ws.consent_attested

    def all(self):
        return []


class FakeDB:
    def __init__(self, *, user=None, member=None, session=None, workspace=None):
        self.rows = {
            "User": user,
            "WorkspaceMember": member,
            "AuthSession": session,
            "Workspace": workspace,
        }
        self.added: list = []
        self.committed = False

    def query(self, model_or_col):
        # Allow query(Workspace.consent_attested) — the column's parent is Workspace.
        if hasattr(model_or_col, "__name__"):
            model = model_or_col
        else:
            model = Workspace
        return _FakeQuery(self, model)

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed = True

    def refresh(self, obj):
        return obj

    def close(self):
        pass


def _user():
    return User(
        id=USER_ID, email="u@example.com", name="U", role="rep",
        token_version=1, is_active=True,
    )


def _member(role="manager"):
    return WorkspaceMember(workspace_id=WORKSPACE_ID, user_id=USER_ID, role=role)


def _session():
    return AuthSession(
        id=SESSION_ID,
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        refresh_token_hash="x" * 64,
        expires_at=datetime.now(timezone.utc) + timedelta(days=14),
        revoked_at=None,
    )


def _workspace(*, attested=False, copy_version=None):
    ws = Workspace(
        id=WORKSPACE_ID,
        name="Acme",
        consent_attested=attested,
        consent_copy_version=copy_version,
        # In production this column is NOT NULL DEFAULT 'generic_discovery'
        # (migration 0018, server_default) — a detached ORM object never
        # receives the server default, so seed it explicitly like
        # test_coaching_settings_api.py does. Without it GET /coaching/settings
        # 500s on CoachingSettingsOut(default_rubric_template_id=None), which
        # would mask the gate behavior this file actually tests.
        default_rubric_template_id="generic_discovery",
    )
    return ws


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


@pytest.fixture(autouse=True)
def _stub_session_local(monkeypatch):
    """Route the consent-gate middleware's SessionLocal() to the active FakeDB."""
    holder: dict = {}

    def factory():
        return holder.get("db") or FakeDB(workspace=_workspace(attested=True))

    monkeypatch.setattr("app.core.consent_gate.SessionLocal", factory)
    yield holder


def _use_db(db, holder):
    app.dependency_overrides[get_db] = lambda: db
    holder["db"] = db


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)


def _token(**overrides):
    kwargs = dict(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="manager",
        session_id=SESSION_ID,
        token_version=1,
    )
    kwargs.update(overrides)
    return issue_access_token(**kwargs)


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# POST /api/workspaces/{id}/consent
# ---------------------------------------------------------------------------


def test_attest_consent_success_writes_ledger_and_flags(_stub_session_local):
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)

    resp = client.post(
        f"/api/workspaces/{WORKSPACE_ID}/consent",
        json={"copyVersion": CONSENT_COPY_VERSION, "locale": "en-US"},
        headers=_auth(_token()),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["consent_attested"] is True
    assert body["consent_copy_version"] == CONSENT_COPY_VERSION

    # Workspace flags flipped.
    ws = db.rows["Workspace"]
    assert ws.consent_attested is True
    assert ws.consent_copy_version == CONSENT_COPY_VERSION
    assert ws.consent_attested_by_user_id == USER_ID
    assert ws.consent_attested_at is not None

    # Ledger row appended with locale + copy version.
    ledger_rows = [o for o in db.added if isinstance(o, ConsentAttestation)]
    assert len(ledger_rows) == 1
    row = ledger_rows[0]
    assert row.workspace_id == WORKSPACE_ID
    assert row.user_id == USER_ID
    assert row.copy_version == CONSENT_COPY_VERSION
    assert row.locale == "en-US"
    # IP / UA captured (TestClient supplies a synthetic UA).
    assert row.user_agent is not None
    assert db.committed is True


def test_attest_consent_non_manager_forbidden(_stub_session_local):
    # NUM-720: post-rationalization, the workspace-admin role is
    # "manager" — reps must be rejected.
    db = FakeDB(
        user=_user(),
        member=_member(role="rep"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)

    resp = client.post(
        f"/api/workspaces/{WORKSPACE_ID}/consent",
        json={"copyVersion": CONSENT_COPY_VERSION, "locale": "en-US"},
        headers=_auth(_token(role="rep")),
    )
    assert resp.status_code == 403
    assert "manager" in resp.json()["detail"].lower()
    assert not [o for o in db.added if isinstance(o, ConsentAttestation)]


def test_attest_consent_wrong_workspace_in_url_forbidden(_stub_session_local):
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)
    other = uuid.uuid4()
    resp = client.post(
        f"/api/workspaces/{other}/consent",
        json={"copyVersion": CONSENT_COPY_VERSION, "locale": "en-US"},
        headers=_auth(_token()),
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Gate middleware
# ---------------------------------------------------------------------------


def test_gate_blocks_workspace_route_when_not_attested(_stub_session_local):
    # /coaching/settings is a representative workspace-scoped route.
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)

    resp = client.get("/coaching/settings", headers=_auth(_token()))
    assert resp.status_code == 403
    assert resp.json() == {"detail": "consent_required"}


def test_gate_allows_workspace_route_when_attested(_stub_session_local):
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=True, copy_version=CONSENT_COPY_VERSION),
    )
    _use_db(db, _stub_session_local)

    # /coaching/settings is a representative workspace-scoped route that
    # may or may not be wired in this slice. The gate's contract is to NOT
    # 403 with consent_required when the workspace has attested — the
    # downstream handler's behavior is out of scope here.
    resp = client.get("/coaching/settings", headers=_auth(_token()))
    assert resp.status_code != 403 or resp.json() != {"detail": "consent_required"}


def test_gate_exempts_bootstrap_me(_stub_session_local):
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)
    # /me must succeed pre-attestation so the frontend can render the modal.
    resp = client.get("/me", headers=_auth(_token()))
    assert resp.status_code == 200


def test_gate_exempts_consent_endpoint_itself(_stub_session_local):
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)
    resp = client.post(
        f"/api/workspaces/{WORKSPACE_ID}/consent",
        json={"copyVersion": CONSENT_COPY_VERSION, "locale": "en-US"},
        headers=_auth(_token()),
    )
    # Endpoint executes (200), not blocked by the gate (403 consent_required).
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# NUM-772 Eval 1 — CORS-on-gated-403
#
# Repro for the production bug: a returning user landed on a blank dashboard
# because the consent gate's 403 had no Access-Control-Allow-Origin header,
# so the browser reported a CORS failure and the frontend never read
# `consent_required` (the attestation modal never rendered).
#
# Fix: in app/main.py CORSMiddleware is now added AFTER ConsentGateMiddleware
# (Starlette: last-added = outermost), so CORS wraps the gate and stamps
# Access-Control-Allow-Origin on the gate's 403 too.
# ---------------------------------------------------------------------------


def test_gate_403_carries_cors_headers(_stub_session_local):
    """The consent gate's 403 MUST carry Access-Control-Allow-Origin so the
    browser surfaces `consent_required` to the frontend instead of reporting
    a CORS failure. Flips the header from absent to present.
    """
    db = FakeDB(
        user=_user(),
        member=_member(role="manager"),
        session=_session(),
        workspace=_workspace(attested=False),
    )
    _use_db(db, _stub_session_local)

    # The CORS allowlist is computed at app-import time from
    # settings.cors_allow_origins, which defaults to http://localhost:3000.
    origin = "http://localhost:3000"
    resp = client.get(
        "/coaching/settings",
        headers={**_auth(_token()), "Origin": origin},
    )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "consent_required"}
    assert resp.headers.get("access-control-allow-origin") == origin
    assert resp.headers.get("access-control-allow-credentials") == "true"
