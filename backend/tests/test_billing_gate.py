"""Hard billing gate middleware (NUM-1739).

These tests drive the REAL middleware through a real ASGI request: a real
HS256 access token, the real path-exemption rules, the real 402 envelope.
Only two seams are stubbed, both because the middleware deliberately
sidesteps FastAPI's DI:

* ``app.core.billing_gate.SessionLocal`` — the middleware opens its own
  session (it runs outside the dependency graph), so it would never see
  the test transaction's uncommitted rows.
* ``current_principal`` — so an ALLOWED request reaches its handler
  instead of 401ing on a missing auth_sessions row. The gate itself never
  consults it; it reads workspace_id straight off the JWT.

The distinction that matters throughout: 402 means the gate fired, and
anything else means it did not.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal
from app.core.auth import get_principal as legacy_get_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import issue_access_token
from app.core.principal import Principal
from app.main import app
from app.models.subscription import WorkspaceSubscription
from app.models.workspace import Workspace

# A mounted, workspace-scoped product route. Any gated path would do; this
# one is on the (meet) surface that real users actually hit.
PRODUCT_PATH = "/meetings"


@pytest.fixture(autouse=True)
def _enforce(monkeypatch):
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    monkeypatch.setattr(settings, "billing_grandfather_before", "")
    # The local/CI env leaves JWT_SECRET empty, which makes decode_access_token
    # raise and the gate read NO workspace from the Authorization header — it
    # would then wave every request through and these tests would pass for
    # entirely the wrong reason. The gate's own JWT decode is part of what is
    # under test here, so give it a real secret.
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-for-billing-gate")


@pytest.fixture()
def seeded(db_session):
    """Workspace + user + a token that names them."""
    import bcrypt

    from app.models.user import User
    from app.models.workspace import WorkspaceMember

    workspace = Workspace(
        id=uuid.uuid4(),
        name="Gate WS",
        slug=f"gate-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    user = User(
        id=uuid.uuid4(),
        email=f"gate-{uuid.uuid4().hex[:8]}@example.com",
        name="Gate User",
        role="manager",
        password_hash=bcrypt.hashpw(b"x", bcrypt.gensalt()).decode(),
        token_version=1,
    )
    db_session.add_all([workspace, user])
    db_session.flush()
    db_session.add(
        WorkspaceMember(
            workspace_id=workspace.id, user_id=user.id, role="manager"
        )
    )
    db_session.flush()

    session_id = uuid.uuid4()
    token = issue_access_token(
        user_id=user.id,
        workspace_id=workspace.id,
        role="manager",
        session_id=session_id,
        token_version=1,
    )
    return workspace, user, token, session_id


@pytest.fixture()
def client(db_session, seeded, monkeypatch):
    """TestClient whose gate and handlers both see the test transaction."""
    workspace, user, _token, session_id = seeded

    # The middleware opens its own session outside the DI graph.
    monkeypatch.setattr(
        "app.core.billing_gate.SessionLocal", lambda: _NonClosing(db_session)
    )

    principal = Principal(
        user_id=user.id,
        workspace_id=workspace.id,
        role="manager",
        session_id=session_id,
    )
    app.dependency_overrides[get_db] = lambda: db_session
    # Two resolvers, both overridden: /meetings still depends on the legacy
    # app.core.auth.get_principal, while /billing and /auth/v2/me use the
    # modern app.api.deps.current_principal. Overriding only one leaves the
    # other 401ing, which is indistinguishable from the gate NOT firing.
    app.dependency_overrides[current_principal] = lambda: principal
    app.dependency_overrides[legacy_get_principal] = lambda: principal
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


class _NonClosing:
    """Proxy that forwards to the shared test session but ignores close().

    The middleware closes its session in a finally block; letting that
    close the shared transactional fixture would break every later
    assertion in the test.
    """

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _subscribe(db_session, workspace_id, status, **kwargs):
    row = WorkspaceSubscription(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        paddle_customer_id="ctm_1",
        paddle_subscription_id=f"sub_{uuid.uuid4().hex[:8]}",
        status=status,
        **kwargs,
    )
    db_session.add(row)
    db_session.flush()
    return row


# ---------------------------------------------------------------------------
# The gate fires
# ---------------------------------------------------------------------------


def test_workspace_without_a_subscription_is_402d(client, seeded):
    """The core requirement: no card, no product."""
    _ws, _user, token, _sid = seeded
    resp = client.get(PRODUCT_PATH, headers=_auth(token))
    assert resp.status_code == 402
    body = resp.json()
    assert body["error"] == "billing_required"
    assert body["reason"] == "no_subscription"
    assert body["billing"]["status"] == "none"
    assert body["billing"]["trial_days"] == settings.billing_trial_days


def test_canceled_workspace_is_402d(client, seeded, db_session):
    ws, _user, token, _sid = seeded
    _subscribe(db_session, ws.id, "canceled", canceled_at=datetime.now(timezone.utc))
    resp = client.get(PRODUCT_PATH, headers=_auth(token))
    assert resp.status_code == 402
    assert resp.json()["reason"] == "canceled"


def test_past_due_beyond_grace_is_402d(client, seeded, db_session, monkeypatch):
    monkeypatch.setattr(settings, "billing_past_due_grace_days", 7)
    ws, _user, token, _sid = seeded
    _subscribe(
        db_session,
        ws.id,
        "past_due",
        past_due_since=datetime.now(timezone.utc) - timedelta(days=30),
    )
    resp = client.get(PRODUCT_PATH, headers=_auth(token))
    assert resp.status_code == 402
    assert resp.json()["reason"] == "past_due_grace_elapsed"


# ---------------------------------------------------------------------------
# The gate stands down
# ---------------------------------------------------------------------------


def test_trialing_workspace_passes_the_gate(client, seeded, db_session):
    ws, _user, token, _sid = seeded
    _subscribe(
        db_session,
        ws.id,
        "trialing",
        trial_ends_at=datetime.now(timezone.utc) + timedelta(days=7),
    )
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code != 402


def test_active_workspace_passes_the_gate(client, seeded, db_session):
    ws, _user, token, _sid = seeded
    _subscribe(db_session, ws.id, "active")
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code != 402


def test_kill_switch_opens_the_gate_with_no_redeploy(
    client, seeded, monkeypatch
):
    """The ops lever the ticket asks for.

    Same process, same unsubscribed workspace, one env var: the gate stands
    down on the very next request. billing_enforced() is read per-request
    rather than captured at import, which is what makes this possible.
    """
    _ws, _user, token, _sid = seeded
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code == 402

    monkeypatch.setenv("BILLING_ENFORCED", "false")
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code != 402


def test_grandfathered_workspace_passes_the_gate(
    client, seeded, db_session, monkeypatch
):
    """Turning the gate on must not lock out accounts that predate Paddle."""
    ws, _user, token, _sid = seeded
    db_session.query(Workspace).filter(Workspace.id == ws.id).update(
        {"created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    )
    db_session.flush()
    monkeypatch.setattr(
        settings, "billing_grandfather_before", "2026-11-01T00:00:00Z"
    )
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code != 402


# ---------------------------------------------------------------------------
# Exemptions — a gated user must be able to pay their way out
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/auth/v2/me",
        "/billing/config",
        "/billing/subscription",
    ],
)
def test_escape_hatches_are_not_gated(client, seeded, path):
    """Without these a gated user is trapped: no identity, no price, no checkout."""
    _ws, _user, token, _sid = seeded
    assert client.get(path, headers=_auth(token)).status_code != 402


def test_health_is_not_gated(client):
    assert client.get("/health").status_code == 200


def test_webhook_path_is_not_gated(client):
    """Paddle carries no user JWT; gating it would deadlock the whole flow.

    402 would be fatal here: the gate would block the very events that
    clear the gate. 401 (bad signature) is the expected answer.
    """
    resp = client.post("/webhooks/paddle", json={"event_id": "x"})
    assert resp.status_code != 402


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-jwt"}, {"Authorization": "Basic nope"}],
    ids=["no-header", "garbage-jwt", "wrong-scheme"],
)
def test_gate_does_not_402_without_workspace_context(client, headers):
    """No readable workspace_id means the gate must stand down.

    Auth is not the gate's job: it must let the request fall through to the
    auth dependency so the caller gets a 401, rather than masking a broken
    token as a billing problem. (This asserts only the gate's half — the
    principal resolvers are overridden in this module, so the real 401
    cannot be observed here; tests/test_auth_* cover that.)
    """
    assert client.get(PRODUCT_PATH, headers=headers).status_code != 402


def test_token_for_a_different_workspace_is_judged_on_that_workspace(
    client, seeded, db_session
):
    """The gate reads workspace_id from the JWT, never from the overridden
    principal. A token naming an unsubscribed workspace is 402d even while
    the seeded workspace has an active subscription."""
    ws, user, _token, _sid = seeded
    _subscribe(db_session, ws.id, "active")

    other = Workspace(
        id=uuid.uuid4(),
        name="Unsubscribed",
        slug=f"unsub-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    db_session.add(other)
    db_session.flush()
    foreign = issue_access_token(
        user_id=user.id,
        workspace_id=other.id,
        role="manager",
        session_id=uuid.uuid4(),
        token_version=1,
    )
    assert client.get(PRODUCT_PATH, headers=_auth(foreign)).status_code == 402


def test_options_preflight_is_not_gated(client, seeded):
    """A gated 402 on preflight would show the browser a CORS error."""
    resp = client.options(
        PRODUCT_PATH,
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert resp.status_code != 402


def test_402_carries_cors_headers(client, seeded):
    """NUM-772 Bug A: CORS must wrap the gate or the browser sees only a
    CORS failure and can never render the checkout prompt."""
    _ws, _user, token, _sid = seeded
    resp = client.get(
        PRODUCT_PATH,
        headers={**_auth(token), "Origin": "http://localhost:3000"},
    )
    assert resp.status_code == 402
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_gate_fails_open_when_the_database_errors(client, seeded, monkeypatch):
    """The paywall must not become a second availability risk.

    If we cannot read the subscription we must not lock out a paying
    customer; the request will fail on its own DB access if the outage is
    real.
    """
    from sqlalchemy.exc import OperationalError

    def _boom(*_a, **_kw):
        raise OperationalError("SELECT 1", {}, Exception("db is down"))

    monkeypatch.setattr("app.services.billing.resolve_billing_state", _boom)
    _ws, _user, token, _sid = seeded
    assert client.get(PRODUCT_PATH, headers=_auth(token)).status_code != 402
