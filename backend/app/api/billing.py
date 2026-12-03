"""app/api/billing.py — Paddle billing surface (NUM-1739).

Endpoints
---------
GET  /billing/config            Paddle.js bootstrap: env, client token, price id.
GET  /billing/subscription      Current billing posture for the caller's workspace.
POST /billing/checkout-complete Latency hint recorded when the overlay closes.
POST /billing/cancel            Cancel the subscription (manager only).
POST /billing/portal            Mint a Paddle customer-portal link.
POST /billing/reconcile         Re-read Paddle and repair the projection (manager only).

Every route lives under ``/billing`` and is therefore exempt from the hard
gate (:mod:`app.core.billing_gate`) — a gated user must be able to read
why they are gated and pay their way out.

There is no "create checkout session" endpoint. Paddle overlay checkout
is opened client-side against a price id, so the server's only job is to
hand the frontend the price id plus the ``custom_data`` it must stamp.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_principal, require_role
from app.core.config import billing_enforced, settings
from app.core.database import get_db
from app.core.principal import Principal
from app.services import billing as billing_service
from app.services import paddle_client

log = logging.getLogger(__name__)

router = APIRouter(prefix="/billing", tags=["billing"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class BillingConfigResponse(BaseModel):
    # 'sandbox' | 'production'. The frontend passes this to
    # Paddle.Environment.set(); a mismatch against the token's environment
    # fails opaquely in the browser, which is why it is served rather than
    # duplicated in NEXT_PUBLIC_* env.
    environment: str
    # Client-side token. Paddle documents these as safe to publish.
    client_token: str
    price_id: str
    price_cents: int
    price_currency: str
    trial_days: int
    # False when the client token or price id is missing. The frontend must
    # NOT render a "Start trial" button it cannot fulfil.
    configured: bool
    enforced: bool


class BillingSubscriptionResponse(BaseModel):
    billing: dict


class CheckoutCompleteRequest(BaseModel):
    # Both are optional: Paddle.js surfaces them on the checkout.completed
    # event, but the webhook is the authoritative source and will arrive
    # with or without this call.
    paddle_customer_id: str | None = Field(default=None, max_length=128)
    paddle_subscription_id: str | None = Field(default=None, max_length=128)
    transaction_id: str | None = Field(default=None, max_length=128)


class CancelRequest(BaseModel):
    # Default False honours the paid-for remainder of the period. A
    # trialing subscription is always effectively immediate because
    # nothing has been paid for.
    immediately: bool = False


class PortalResponse(BaseModel):
    url: str


# ---------------------------------------------------------------------------
# GET /billing/config
# ---------------------------------------------------------------------------


@router.get("/config", response_model=BillingConfigResponse)
def get_billing_config(
    _principal: Annotated[Principal, Depends(current_principal)],
) -> BillingConfigResponse:
    """Everything the frontend needs to open a Paddle overlay checkout.

    Authenticated: the client token is publishable, but there is no reason
    to expose our pricing configuration to anonymous scrapers.
    """
    configured = bool(settings.paddle_client_token and settings.paddle_price_id)
    if not configured:
        log.warning(
            "billing: /config called while unconfigured "
            "(client_token set=%s, price_id set=%s)",
            bool(settings.paddle_client_token),
            bool(settings.paddle_price_id),
        )
    return BillingConfigResponse(
        environment=settings.paddle_environment,
        client_token=settings.paddle_client_token,
        price_id=settings.paddle_price_id,
        price_cents=settings.billing_price_cents,
        price_currency=settings.billing_price_currency,
        trial_days=settings.billing_trial_days,
        configured=configured,
        enforced=billing_enforced(),
    )


# ---------------------------------------------------------------------------
# GET /billing/subscription
# ---------------------------------------------------------------------------


@router.get("/subscription", response_model=BillingSubscriptionResponse)
def get_billing_subscription(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> BillingSubscriptionResponse:
    """Current billing posture for the caller's active workspace.

    Reads through the same :func:`check_workspace_billing` the gate uses,
    so the UI can never claim access the gate will refuse.
    """
    state = billing_service.resolve_billing_state(db, principal.workspace_id)
    return BillingSubscriptionResponse(billing=billing_service.billing_block(state))


# ---------------------------------------------------------------------------
# POST /billing/checkout-complete
# ---------------------------------------------------------------------------


@router.post("/checkout-complete", response_model=BillingSubscriptionResponse)
def checkout_complete(
    body: CheckoutCompleteRequest,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> BillingSubscriptionResponse:
    """Record the ids Paddle.js reports the moment the overlay closes.

    A convenience, not a source of truth: this never sets ``status``. Its
    only job is to close the few-second window between the customer
    entering their card and ``subscription.trialing`` arriving, during
    which the UI would otherwise still say "no subscription".

    Access is therefore NOT granted here. If the webhook never arrives the
    customer stays gated, which is correct: we would have no proof a
    subscription exists. ``POST /billing/reconcile`` is the repair path.
    """
    billing_service.mark_checkout_completed(
        db,
        principal.workspace_id,
        paddle_customer_id=body.paddle_customer_id,
        paddle_subscription_id=body.paddle_subscription_id,
    )
    db.commit()
    state = billing_service.resolve_billing_state(db, principal.workspace_id)
    return BillingSubscriptionResponse(billing=billing_service.billing_block(state))


# ---------------------------------------------------------------------------
# POST /billing/cancel
# ---------------------------------------------------------------------------


@router.post("/cancel", response_model=BillingSubscriptionResponse)
def cancel_subscription(
    body: CancelRequest,
    principal: Annotated[Principal, Depends(require_role("manager"))],
    db: Session = Depends(get_db),
) -> BillingSubscriptionResponse:
    """Cancel the workspace's subscription.

    Manager-only: a rep must not be able to cancel the workspace's billing.

    The local projection is deliberately NOT written here. Paddle responds
    with the updated subscription and then sends
    ``subscription.canceled`` / ``subscription.updated``; letting the
    webhook be the only writer keeps one code path owning access state.
    The response below is re-resolved after reconciling against Paddle's
    reply so the user sees the outcome immediately.
    """
    row = billing_service.get_subscription_row(db, principal.workspace_id)
    if row is None or not row.paddle_subscription_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This workspace has no Paddle subscription to cancel.",
        )

    try:
        paddle_client.cancel_subscription(
            row.paddle_subscription_id, immediately=body.immediately
        )
    except paddle_client.PaddleNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing is not configured on this environment.",
        ) from exc
    except paddle_client.PaddleError as exc:
        log.exception(
            "billing: cancel failed for subscription %s", row.paddle_subscription_id
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Paddle refused the cancellation: {exc}",
        ) from exc

    # Pull Paddle's post-cancel state straight into the projection so the
    # response is truthful without waiting for the webhook round-trip.
    try:
        billing_service.reconcile_from_paddle(db, principal.workspace_id)
        db.commit()
    except paddle_client.PaddleError:
        db.rollback()
        log.warning(
            "billing: cancel succeeded but reconcile failed for workspace %s; "
            "the webhook will correct the projection",
            principal.workspace_id,
        )

    state = billing_service.resolve_billing_state(db, principal.workspace_id)
    return BillingSubscriptionResponse(billing=billing_service.billing_block(state))


# ---------------------------------------------------------------------------
# POST /billing/portal
# ---------------------------------------------------------------------------


@router.post("/portal", response_model=PortalResponse)
def create_portal_link(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> PortalResponse:
    """Mint a Paddle-hosted customer-portal link.

    Paddle is the merchant of record, so invoice history, VAT receipts,
    card updates and self-serve cancellation all live on their side.
    Sessions are short-lived, so the link is minted per request and never
    cached in our DB.
    """
    row = billing_service.get_subscription_row(db, principal.workspace_id)
    if row is None or not row.paddle_customer_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This workspace has no Paddle customer yet.",
        )

    subscription_ids = (
        [row.paddle_subscription_id] if row.paddle_subscription_id else None
    )
    try:
        session_obj = paddle_client.create_portal_session(
            row.paddle_customer_id, subscription_ids=subscription_ids
        )
    except paddle_client.PaddleNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing is not configured on this environment.",
        ) from exc
    except paddle_client.PaddleError as exc:
        log.exception(
            "billing: portal session failed for customer %s",
            row.paddle_customer_id,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Paddle could not create a portal session: {exc}",
        ) from exc

    url = _portal_overview_url(session_obj)
    if not url:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Paddle returned a portal session with no usable URL.",
        )
    return PortalResponse(url=url)


def _portal_overview_url(session_obj: dict[str, Any]) -> str | None:
    """Pull the best available link out of a portal-session object.

    Prefers the subscription-specific deep link (lands the user straight on
    the subscription they want to manage) and falls back to the general
    overview. Defensive about shape because this is the one place a Paddle
    response change would otherwise hand the UI an ``undefined`` href.
    """
    urls = session_obj.get("urls")
    if not isinstance(urls, dict):
        return None

    subs = urls.get("subscriptions")
    if isinstance(subs, list):
        for entry in subs:
            if not isinstance(entry, dict):
                continue
            for key in ("update_subscription_payment_method", "cancel_subscription"):
                value = entry.get(key)
                if isinstance(value, str) and value:
                    return value

    general = urls.get("general")
    if isinstance(general, dict):
        overview = general.get("overview")
        if isinstance(overview, str) and overview:
            return overview
    return None


# ---------------------------------------------------------------------------
# POST /billing/reconcile
# ---------------------------------------------------------------------------


@router.post("/reconcile", response_model=BillingSubscriptionResponse)
def reconcile(
    principal: Annotated[Principal, Depends(require_role("manager"))],
    db: Session = Depends(get_db),
) -> BillingSubscriptionResponse:
    """Re-read the subscription from Paddle and overwrite the projection.

    The repair path for a missed webhook (a deploy during delivery, an
    outage, a signature-secret rotation mid-flight). Manager-only, and
    safe to call repeatedly: the synthetic event id is keyed on Paddle's
    own ``updated_at``, so re-running it is a no-op.
    """
    try:
        row = billing_service.reconcile_from_paddle(db, principal.workspace_id)
    except paddle_client.PaddleNotConfigured as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Billing is not configured on this environment.",
        ) from exc
    except paddle_client.PaddleError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Paddle read failed: {exc}",
        ) from exc

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This workspace has no Paddle subscription to reconcile.",
        )
    db.commit()
    state = billing_service.resolve_billing_state(db, principal.workspace_id)
    return BillingSubscriptionResponse(billing=billing_service.billing_block(state))


# ---------------------------------------------------------------------------
# POST /webhooks/paddle
# ---------------------------------------------------------------------------

webhook_router = APIRouter(tags=["billing"])


@webhook_router.post("/webhooks/paddle")
async def paddle_webhook(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    """Receive a Paddle notification and project it onto account state.

    Status-code contract matters more than usual here, because Paddle
    retries anything that is not a 2xx:

    * 200 — applied, duplicate, stale, or deliberately ignored. All four
      are terminal; retrying would not change the outcome.
    * 401 — bad signature. Never retry a forgery.
    * 503 — no webhook secret configured. A retry MIGHT succeed once ops
      sets the secret, so this one is deliberately retryable.
    * 500 — our bug. We want the retry.
    """
    raw_body = await request.body()

    if not settings.paddle_webhook_secret:
        # Refuse rather than trust an unsigned body: a forged
        # `subscription.activated` would grant a stranger free access.
        log.error("billing: PADDLE_WEBHOOK_SECRET is unset; refusing delivery")
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"error": "webhook_secret_not_configured"}

    try:
        billing_service.verify_webhook_signature(
            raw_body, request.headers.get("paddle-signature")
        )
    except billing_service.SignatureError as exc:
        log.warning("billing: rejected Paddle webhook — %s", exc)
        response.status_code = status.HTTP_401_UNAUTHORIZED
        return {"error": "invalid_signature"}

    try:
        envelope = json.loads(raw_body)
    except ValueError:
        # Signed by Paddle but unparseable. A retry cannot fix malformed
        # JSON, so ack it rather than inviting an infinite retry loop.
        log.error("billing: Paddle webhook body is not JSON")
        return {"received": True, "error": "malformed_json"}

    if not isinstance(envelope, dict):
        log.error("billing: Paddle webhook body is not a JSON object")
        return {"received": True, "error": "malformed_envelope"}

    try:
        result = billing_service.apply_webhook_event(db, envelope)
        db.commit()
    except ValueError as exc:
        db.rollback()
        log.error("billing: Paddle webhook envelope rejected — %s", exc)
        return {"received": True, "error": "malformed_envelope"}
    except Exception:
        db.rollback()
        # Our bug. Let Paddle retry.
        log.exception("billing: failed to apply Paddle webhook")
        raise

    return {
        "received": True,
        "applied": result.applied,
        "duplicate": result.duplicate,
        "stale": result.stale,
        "ignored_reason": result.ignored_reason,
    }
