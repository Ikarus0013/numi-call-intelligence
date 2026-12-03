"""app/services/paddle_client.py — thin Paddle Billing API client (NUM-1739).

Covers only the four server-side calls the product needs. Checkout itself
is client-side (Paddle.js opens an overlay against the price id), so there
is deliberately no "create subscription" call here — the subscription is
born from a completed checkout and reaches us via webhook.

* :func:`get_subscription`    — reconcile our projection against Paddle
* :func:`cancel_subscription` — in-app cancellation
* :func:`create_portal_session` — Paddle-hosted portal link (update card,
  self-serve cancel, invoice history). Cheaper and more correct than
  rebuilding any of that ourselves, since Paddle is the merchant of record.
* :func:`activate_subscription` — ends a trial immediately and charges.
  This is the ONLY way to prove day-7 conversion in sandbox without
  waiting seven days, so it exists for the e2e, not for product code.

Empty ``PADDLE_API_KEY`` raises :class:`PaddleNotConfigured` rather than
issuing an unauthenticated request, so a missing secret surfaces as a
clear 503 instead of a confusing Paddle 403.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import settings

log = logging.getLogger(__name__)

_SANDBOX_BASE = "https://sandbox-api.paddle.com"
_PRODUCTION_BASE = "https://api.paddle.com"

_TIMEOUT = httpx.Timeout(20.0)


class PaddleError(RuntimeError):
    """A Paddle API call failed. ``status_code`` is None on transport errors."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PaddleNotConfigured(PaddleError):
    """PADDLE_API_KEY is empty — refuse rather than call unauthenticated."""


def api_base() -> str:
    """Host for the configured environment.

    Sandbox and production are entirely separate Paddle tenants with
    separate ids and separate keys; nothing crosses between them.
    """
    return (
        _PRODUCTION_BASE
        if settings.paddle_environment == "production"
        else _SANDBOX_BASE
    )


def _headers() -> dict[str, str]:
    key = settings.paddle_api_key
    if not key:
        raise PaddleNotConfigured(
            "PADDLE_API_KEY is not set; refusing to call the Paddle API "
            "unauthenticated."
        )
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _request(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
) -> Any:
    """Issue one Paddle call and unwrap its ``data`` envelope.

    Paddle wraps every success in ``{"data": ..., "meta": ...}`` and every
    failure in ``{"error": {"code", "detail", ...}}``. The error detail is
    propagated into the exception message because Paddle's codes
    (``subscription_update_when_canceled``, ``price_trial_period_...``) are
    the fastest route to diagnosing a misconfigured price.

    Returns a dict for entity reads and a LIST for list endpoints, hence
    the loose return type. Note the ``or {}`` fallback below coerces an
    empty list to ``{}``, so list callers must normalise (see
    :func:`list_completed_transactions`).
    """
    url = f"{api_base()}{path}"
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.request(method, url, headers=_headers(), json=json_body)
    except httpx.HTTPError as exc:
        raise PaddleError(f"Paddle request to {path} failed: {exc}") from exc

    if resp.status_code >= 400:
        detail = resp.text
        try:
            body = resp.json()
            err = body.get("error") or {}
            detail = f"{err.get('code', '?')}: {err.get('detail', resp.text)}"
        except ValueError:
            pass
        raise PaddleError(
            f"Paddle {method} {path} returned {resp.status_code} — {detail}",
            status_code=resp.status_code,
        )

    try:
        return resp.json().get("data") or {}
    except ValueError as exc:
        raise PaddleError(
            f"Paddle {method} {path} returned non-JSON body"
        ) from exc


def get_subscription(subscription_id: str) -> dict[str, Any]:
    """Fetch one subscription — the reconciliation read path."""
    return _request("GET", f"/subscriptions/{subscription_id}")


def cancel_subscription(
    subscription_id: str, *, immediately: bool = False
) -> dict[str, Any]:
    """Cancel a subscription.

    Default (``immediately=False``) schedules the cancellation for the end
    of the paid period: the customer keeps the access they have already
    paid for and Paddle reports a ``scheduled_change`` until the date
    elapses. This is the correct consumer-facing default and the one the
    in-app cancel button uses.

    ``immediately=True`` ends access now. Cancelling a *trialing*
    subscription is always effectively immediate — nothing has been paid
    for, so there is no paid period to honour.
    """
    return _request(
        "POST",
        f"/subscriptions/{subscription_id}/cancel",
        json_body={"effective_from": "immediately" if immediately else "next_billing_period"},
    )


def create_portal_session(
    customer_id: str, *, subscription_ids: list[str] | None = None
) -> dict[str, Any]:
    """Mint a short-lived Paddle customer-portal session.

    Returns the full session object; the useful fields are
    ``urls.general.overview`` and, when ``subscription_ids`` is passed,
    per-subscription deep links under ``urls.subscriptions``. The links
    expire, so they must be minted on demand and never cached in our DB.
    """
    body: dict[str, Any] = {}
    if subscription_ids:
        body["subscription_ids"] = subscription_ids
    return _request(
        "POST", f"/customers/{customer_id}/portal-sessions", json_body=body
    )


def get_price(price_id: str) -> dict[str, Any]:
    """Fetch one price.

    Used by the go-live preflight to assert the trial length and the
    card-required flag, both of which live on the PRICE in Paddle rather
    than on our checkout call. A price without ``trial_period`` charges
    immediately, which is the single most consequential misconfiguration
    available here, so it is worth a dedicated read.
    """
    return _request("GET", f"/prices/{price_id}")


def list_completed_transactions(subscription_id: str) -> list[dict[str, Any]]:
    """Completed transactions for a subscription, newest first.

    The proof that money actually moved. A subscription flipping to
    ``active`` is not that proof: the status can advance while no charge
    succeeded, which would look fine in the UI and bill nobody.
    """
    data = _request(
        "GET",
        f"/transactions?subscription_id={subscription_id}&status=completed"
        "&order_by=created_at[DESC]",
    )
    # Paddle's list endpoints return an array under `data`; _request already
    # unwrapped it, but it coerces a missing value to {} so normalise here.
    if isinstance(data, list):
        return data
    return []


def activate_subscription(subscription_id: str) -> dict[str, Any]:
    """End a trial immediately and charge the card on file.

    SANDBOX E2E AFFORDANCE. This is how day-7 conversion is proven without
    waiting seven days: Paddle has no "advance the clock" control, and
    `PATCH next_billed_at` must be at least 30 minutes in the future, so
    activation is the only same-minute path from `trialing` to `active`
    plus a real `transaction.*`.

    Paddle requires automatic collection and a payment method on file —
    both guaranteed here, because the price requires a card at checkout.
    """
    return _request("POST", f"/subscriptions/{subscription_id}/activate")
