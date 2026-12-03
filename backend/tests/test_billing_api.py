"""Billing HTTP surface + Paddle webhook receiver (NUM-1739).

Covers the parts that only exist at the HTTP layer and so cannot be
reached from tests/test_billing_service.py: raw-body signature handling,
the status-code contract that decides whether Paddle retries, and the
role checks on the mutating routes.

The status codes are the contract worth protecting. Paddle retries
anything that is not 2xx, so:

* applied / duplicate / stale / ignored  -> 200 (terminal, retry is futile)
* bad signature                          -> 401 (never retry a forgery)
* no webhook secret configured           -> 503 (retry MIGHT work later)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.principal import Principal
from app.main import app
from app.models.workspace import Workspace
from app.services import billing

SECRET = "pdl_ntfset_01_testsecret"


@pytest.fixture()
def ws(db_session):
    workspace = Workspace(
        id=uuid.uuid4(),
        name="API WS",
        slug=f"api-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    db_session.add(workspace)
    db_session.flush()
    return workspace


@pytest.fixture()
def principal(ws):
    """One STABLE manager principal for the whole test.

    Built once rather than inside the override lambda: a fresh uuid4 per
    call would mean every request arrived as a different user, so anything
    that seeds a row keyed on user_id (e.g. /auth/v2/me) could never find it.
    """
    return Principal(
        user_id=uuid.uuid4(),
        workspace_id=ws.id,
        role="manager",
        session_id=uuid.uuid4(),
    )


@pytest.fixture()
def client(db_session, ws, principal, monkeypatch):
    """TestClient with the gate OFF — these routes are exempt anyway, and
    leaving it on would only add noise to unrelated assertions."""
    monkeypatch.setenv("BILLING_ENFORCED", "false")
    monkeypatch.setattr(settings, "paddle_webhook_secret", SECRET)

    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[current_principal] = lambda: principal
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _signed(body: dict, *, secret: str = SECRET, ts: int | None = None):
    """Serialise once and sign THOSE bytes.

    Signing a separate serialisation of the same dict would be a test that
    cannot fail: the signature must cover the exact bytes on the wire.
    """
    raw = json.dumps(body).encode()
    stamp = ts if ts is not None else int(datetime.now(timezone.utc).timestamp())
    digest = hmac.new(
        secret.encode(), str(stamp).encode() + b":" + raw, hashlib.sha256
    ).hexdigest()
    return raw, {
        "Paddle-Signature": f"ts={stamp};h1={digest}",
        "Content-Type": "application/json",
    }


def _envelope(workspace_id, *, event_id, event_type, status, occurred_at=None):
    occurred = occurred_at or datetime.now(timezone.utc)
    return {
        "event_id": event_id,
        "event_type": event_type,
        "occurred_at": occurred.isoformat().replace("+00:00", "Z"),
        "data": {
            "id": "sub_http",
            "status": status,
            "customer_id": "ctm_http",
            "custom_data": {"workspace_id": str(workspace_id)},
            "items": [{"quantity": 1, "price": {"id": "pri_http"}}],
            "next_billed_at": (occurred + timedelta(days=7))
            .isoformat()
            .replace("+00:00", "Z"),
        },
    }


# ---------------------------------------------------------------------------
# POST /webhooks/paddle
# ---------------------------------------------------------------------------


def test_signed_webhook_is_applied(client, db_session, ws):
    env = _envelope(
        ws.id,
        event_id="evt_http_1",
        event_type="subscription.trialing",
        status="trialing",
    )
    raw, headers = _signed(env)
    resp = client.post("/webhooks/paddle", content=raw, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["applied"] is True

    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "trialing"


def test_unsigned_webhook_is_401(client, ws):
    env = _envelope(
        ws.id,
        event_id="evt_http_2",
        event_type="subscription.activated",
        status="active",
    )
    resp = client.post("/webhooks/paddle", json=env)
    assert resp.status_code == 401
    assert resp.json()["error"] == "invalid_signature"


def test_forged_webhook_cannot_grant_access(client, db_session, ws):
    """The attack this endpoint exists to stop.

    A forged subscription.activated is the cheapest possible path to free
    access, so it must be rejected AND leave no projection behind.
    """
    env = _envelope(
        ws.id,
        event_id="evt_forged",
        event_type="subscription.activated",
        status="active",
    )
    raw, headers = _signed(env, secret="attacker-guessed-this")
    resp = client.post("/webhooks/paddle", content=raw, headers=headers)
    assert resp.status_code == 401
    assert billing.get_subscription_row(db_session, ws.id) is None


def test_body_tampered_after_signing_is_401(client, ws):
    """Signature must cover the body, not just exist alongside it."""
    env = _envelope(
        ws.id,
        event_id="evt_tamper",
        event_type="subscription.trialing",
        status="trialing",
    )
    _raw, headers = _signed(env)
    env["data"]["status"] = "active"
    resp = client.post("/webhooks/paddle", content=json.dumps(env).encode(), headers=headers)
    assert resp.status_code == 401


def test_stale_timestamp_is_401(client, ws):
    env = _envelope(
        ws.id,
        event_id="evt_old",
        event_type="subscription.trialing",
        status="trialing",
    )
    raw, headers = _signed(
        env, ts=int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp())
    )
    assert client.post("/webhooks/paddle", content=raw, headers=headers).status_code == 401


def test_missing_secret_is_503_so_paddle_retries(client, monkeypatch, ws):
    """503 is deliberate: once ops sets the secret, a retry succeeds."""
    monkeypatch.setattr(settings, "paddle_webhook_secret", "")
    env = _envelope(
        ws.id,
        event_id="evt_nosecret",
        event_type="subscription.trialing",
        status="trialing",
    )
    raw, headers = _signed(env)
    resp = client.post("/webhooks/paddle", content=raw, headers=headers)
    assert resp.status_code == 503


def test_duplicate_delivery_is_200_not_an_error(client, ws):
    """Paddle retries on non-2xx; a duplicate must terminate the retry."""
    env = _envelope(
        ws.id,
        event_id="evt_http_dup",
        event_type="subscription.trialing",
        status="trialing",
    )
    raw, headers = _signed(env)
    assert client.post("/webhooks/paddle", content=raw, headers=headers).status_code == 200

    raw2, headers2 = _signed(env)
    second = client.post("/webhooks/paddle", content=raw2, headers=headers2)
    assert second.status_code == 200
    assert second.json()["duplicate"] is True


def test_signed_but_malformed_json_is_acked(client):
    """Retrying unparseable JSON would loop forever, so ack it."""
    raw = b"{not json"
    stamp = int(datetime.now(timezone.utc).timestamp())
    digest = hmac.new(
        SECRET.encode(), str(stamp).encode() + b":" + raw, hashlib.sha256
    ).hexdigest()
    resp = client.post(
        "/webhooks/paddle",
        content=raw,
        headers={
            "Paddle-Signature": f"ts={stamp};h1={digest}",
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["error"] == "malformed_json"


def test_signed_envelope_without_event_id_is_acked(client):
    raw, headers = _signed({"event_type": "subscription.activated", "data": {}})
    resp = client.post("/webhooks/paddle", content=raw, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["error"] == "malformed_envelope"


def test_full_lifecycle_over_http(client, db_session, ws, monkeypatch):
    """trialing -> active -> canceled, each as a signed delivery.

    This is the webhook half of the ticket's Done-when, driven end to end
    through the real endpoint rather than the service function.
    """
    t0 = datetime.now(timezone.utc)
    # The client fixture leaves the gate off; the final assertion is about
    # the gate's verdict, so it has to be on for that to mean anything.
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    monkeypatch.setattr(settings, "billing_grandfather_before", "")
    for idx, (event_type, status, offset) in enumerate(
        [
            ("subscription.trialing", "trialing", timedelta(0)),
            ("subscription.activated", "active", timedelta(days=7)),
            ("subscription.canceled", "canceled", timedelta(days=40)),
        ]
    ):
        env = _envelope(
            ws.id,
            event_id=f"evt_life_{idx}",
            event_type=event_type,
            status=status,
            occurred_at=t0 + offset,
        )
        raw, headers = _signed(env)
        resp = client.post("/webhooks/paddle", content=raw, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["applied"] is True
        assert billing.get_subscription_row(db_session, ws.id).status == status

    row = billing.get_subscription_row(db_session, ws.id)
    state = billing.check_workspace_billing(ws, row, now=t0 + timedelta(days=41))
    assert state.allowed is False and state.deny_reason == "canceled"


# ---------------------------------------------------------------------------
# GET /billing/config
# ---------------------------------------------------------------------------


def test_config_reports_unconfigured_when_paddle_is_not_set_up(client, monkeypatch):
    """The frontend must not render a trial button it cannot fulfil."""
    monkeypatch.setattr(settings, "paddle_client_token", "")
    monkeypatch.setattr(settings, "paddle_price_id", "")
    body = client.get("/billing/config").json()
    assert body["configured"] is False


def test_config_exposes_what_paddle_js_needs(client, monkeypatch):
    monkeypatch.setattr(settings, "paddle_client_token", "test_abc123")
    monkeypatch.setattr(settings, "paddle_price_id", "pri_abc123")
    body = client.get("/billing/config").json()
    assert body["configured"] is True
    assert body["client_token"] == "test_abc123"
    assert body["price_id"] == "pri_abc123"
    assert body["environment"] == settings.paddle_environment
    assert body["trial_days"] == settings.billing_trial_days
    assert body["price_cents"] == settings.billing_price_cents


def test_config_never_leaks_the_server_api_key(client, monkeypatch):
    """Belt and braces: the publishable token is fine, the API key is not."""
    monkeypatch.setattr(settings, "paddle_api_key", "pdl_sdbx_apikey_SUPERSECRET")
    monkeypatch.setattr(settings, "paddle_webhook_secret", "pdl_ntfset_SUPERSECRET")
    raw = client.get("/billing/config").text
    assert "SUPERSECRET" not in raw


# ---------------------------------------------------------------------------
# GET /billing/subscription  +  POST /billing/checkout-complete
# ---------------------------------------------------------------------------


def test_subscription_route_reports_no_subscription(client):
    body = client.get("/billing/subscription").json()["billing"]
    assert body["status"] == "none"
    assert body["allowed"] is True  # gate is off in this fixture
    assert body["enforced"] is False


def test_subscription_route_agrees_with_the_gate(client, db_session, ws, monkeypatch):
    """The UI must never claim access the gate will refuse."""
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    monkeypatch.setattr(settings, "billing_grandfather_before", "")
    body = client.get("/billing/subscription").json()["billing"]
    assert body["allowed"] is False
    assert body["deny_reason"] == "no_subscription"


def test_checkout_complete_records_ids_without_granting_access(
    client, db_session, ws, monkeypatch
):
    """A client-supplied id must not be a self-serve route to free access."""
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    monkeypatch.setattr(settings, "billing_grandfather_before", "")
    resp = client.post(
        "/billing/checkout-complete",
        json={"paddle_customer_id": "ctm_fe", "paddle_subscription_id": "sub_fe"},
    )
    assert resp.status_code == 200
    body = resp.json()["billing"]
    assert body["status"] == "none"
    assert body["allowed"] is False

    row = billing.get_subscription_row(db_session, ws.id)
    assert row.paddle_customer_id == "ctm_fe"


# ---------------------------------------------------------------------------
# POST /billing/cancel  +  /billing/portal
# ---------------------------------------------------------------------------


def test_cancel_without_a_subscription_is_409(client):
    assert client.post("/billing/cancel", json={}).status_code == 409


def test_portal_without_a_customer_is_409(client):
    assert client.post("/billing/portal", json={}).status_code == 409


def test_cancel_requires_manager_role(client, ws):
    """A rep must not be able to cancel the workspace's billing."""
    app.dependency_overrides[current_principal] = lambda: Principal(
        user_id=uuid.uuid4(),
        workspace_id=ws.id,
        role="rep",
        session_id=uuid.uuid4(),
    )
    assert client.post("/billing/cancel", json={}).status_code == 403


def test_reconcile_requires_manager_role(client, ws):
    app.dependency_overrides[current_principal] = lambda: Principal(
        user_id=uuid.uuid4(),
        workspace_id=ws.id,
        role="rep",
        session_id=uuid.uuid4(),
    )
    assert client.post("/billing/reconcile", json={}).status_code == 403


def test_cancel_calls_paddle_and_reflects_the_result(
    client, db_session, ws, monkeypatch
):
    """Cancel must actually reach Paddle, and the response must be truthful."""
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_c",
        paddle_subscription_id="sub_c",
    )
    db_session.flush()

    calls: list[tuple[str, bool]] = []

    def _fake_cancel(subscription_id, *, immediately=False):
        calls.append((subscription_id, immediately))
        return {"id": subscription_id, "status": "canceled"}

    def _fake_get(subscription_id):
        return {
            "id": subscription_id,
            "status": "canceled",
            "customer_id": "ctm_c",
            "updated_at": datetime.now(timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "items": [{"quantity": 1, "price": {"id": "pri_c"}}],
            "custom_data": {"workspace_id": str(ws.id)},
        }

    monkeypatch.setattr("app.services.paddle_client.cancel_subscription", _fake_cancel)
    monkeypatch.setattr("app.services.paddle_client.get_subscription", _fake_get)

    resp = client.post("/billing/cancel", json={"immediately": True})
    assert resp.status_code == 200
    assert calls == [("sub_c", True)]
    assert resp.json()["billing"]["status"] == "canceled"
    assert billing.get_subscription_row(db_session, ws.id).status == "canceled"


def test_cancel_surfaces_a_paddle_failure_as_502(client, db_session, ws, monkeypatch):
    """A failed cancel must never be reported to the user as success."""
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_e",
        paddle_subscription_id="sub_e",
    )
    db_session.flush()

    def _boom(subscription_id, *, immediately=False):
        from app.services.paddle_client import PaddleError

        raise PaddleError("subscription_update_when_canceled", status_code=400)

    monkeypatch.setattr("app.services.paddle_client.cancel_subscription", _boom)
    assert client.post("/billing/cancel", json={}).status_code == 502


def test_cancel_without_an_api_key_is_503(client, db_session, ws, monkeypatch):
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_n",
        paddle_subscription_id="sub_n",
    )
    db_session.flush()
    monkeypatch.setattr(settings, "paddle_api_key", "")
    assert client.post("/billing/cancel", json={}).status_code == 503


def test_portal_returns_the_subscription_deep_link(client, db_session, ws, monkeypatch):
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_p",
        paddle_subscription_id="sub_p",
    )
    db_session.flush()

    monkeypatch.setattr(
        "app.services.paddle_client.create_portal_session",
        lambda customer_id, subscription_ids=None: {
            "urls": {
                "general": {"overview": "https://portal.paddle.com/overview"},
                "subscriptions": [
                    {
                        "id": "sub_p",
                        "update_subscription_payment_method": "https://portal.paddle.com/update-card",
                    }
                ],
            }
        },
    )
    body = client.post("/billing/portal", json={}).json()
    assert body["url"] == "https://portal.paddle.com/update-card"


def test_portal_falls_back_to_the_overview_link(client, db_session, ws, monkeypatch):
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_p2",
        paddle_subscription_id="sub_p2",
    )
    db_session.flush()
    monkeypatch.setattr(
        "app.services.paddle_client.create_portal_session",
        lambda customer_id, subscription_ids=None: {
            "urls": {"general": {"overview": "https://portal.paddle.com/overview"}}
        },
    )
    body = client.post("/billing/portal", json={}).json()
    assert body["url"] == "https://portal.paddle.com/overview"


def test_portal_with_an_unusable_paddle_response_is_502(
    client, db_session, ws, monkeypatch
):
    """Better a clear 502 than handing the UI an undefined href."""
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_p3",
        paddle_subscription_id="sub_p3",
    )
    db_session.flush()
    monkeypatch.setattr(
        "app.services.paddle_client.create_portal_session",
        lambda customer_id, subscription_ids=None: {"urls": {}},
    )
    assert client.post("/billing/portal", json={}).status_code == 502


# ---------------------------------------------------------------------------
# /auth/v2/me carries billing state
# ---------------------------------------------------------------------------


def test_me_inlines_billing_state(client, db_session, ws, principal, monkeypatch):
    """The shell needs this on first paint to avoid a flash of product
    surface the gate would then 402."""
    from app.models.user import User
    from app.models.workspace import WorkspaceMember

    user = User(
        id=principal.user_id,
        email=f"me-{uuid.uuid4().hex[:8]}@example.com",
        name="Me",
        role="manager",
        password_hash="x",
        token_version=1,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(
        WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="manager")
    )
    db_session.flush()

    body = client.get("/auth/v2/me").json()
    assert "billing" in body
    assert body["billing"]["status"] == "none"
    assert body["billing"]["trial_days"] == settings.billing_trial_days
