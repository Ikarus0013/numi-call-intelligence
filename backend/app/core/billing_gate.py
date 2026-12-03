"""app/core/billing_gate.py — hard subscription gate (NUM-1739).

Short-circuits every workspace-scoped request with a 402
``billing_required`` envelope while the workspace has no usable Paddle
subscription. Modelled on :mod:`app.core.consent_gate`: a Starlette HTTP
middleware rather than a FastAPI dependency, so it covers every workspace
router uniformly, including ones added later, with no per-router opt-in.

This is the NEW hard gate the ticket calls for. It is NOT the NUM-670
free-tier quota, which counts processed calls and unlocks on a booked
pilot call; that remains a separate, independent usage meter.

Three ways through:

* ``BILLING_ENFORCED`` is false (default, and the ops kill switch) —
  see :func:`app.core.config.billing_enforced`.
* the path is exempt (below).
* the workspace is in good standing per
  :func:`app.services.billing.check_workspace_billing`.

Ordering note: this must be added BEFORE ``CORSMiddleware`` so CORS stays
outermost and stamps ``Access-Control-Allow-Origin`` on the 402. Without
that, a gated browser sees a generic CORS failure instead of the envelope
it needs to render the checkout gate (the NUM-772 Bug A footgun).
"""

from __future__ import annotations

import logging
import re
import uuid

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.api.deps import is_public_route
from app.core.config import billing_enforced
from app.core.database import SessionLocal
from app.core.jwt import TokenError, decode_access_token

log = logging.getLogger(__name__)

# Paths exempt from the gate even though they require auth. The rule is:
# a gated user must be able to read who they are, read WHY they are gated,
# open a checkout, pay, cancel, and log out. Anything beyond that is
# product surface and must be gated, or the paywall is decorative.
_EXEMPT_PATHS: frozenset[str] = frozenset(
    {
        "/me",
        "/auth/v2/me",
        "/auth/v2/logout",
        "/auth/v2/refresh",
        "/auth/v2/switch-workspace",
    }
)

# Everything under /billing (config, state, checkout-complete, cancel,
# portal) plus the webhook receiver, which carries no user JWT at all.
_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/billing/",
    "/webhooks/",
)

# NUM-583's attestation surface. A workspace can be consent-gated AND
# billing-gated at once; neither gate may trap the user behind the other
# with no way to satisfy it, so the attest POST stays reachable.
_CONSENT_POST_RE = re.compile(r"^/api/workspaces/[^/]+/consent/?$")


def _is_exempt(request: Request) -> bool:
    if request.method == "OPTIONS":
        return True
    path = request.url.path
    if is_public_route(path):
        return True
    if path in _EXEMPT_PATHS:
        return True
    if any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES):
        return True
    if request.method == "POST" and _CONSENT_POST_RE.match(path):
        return True
    return False


def _bearer_workspace_id(request: Request) -> uuid.UUID | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    try:
        claims = decode_access_token(token.strip())
        return uuid.UUID(claims["workspace_id"])
    except (TokenError, KeyError, ValueError, TypeError):
        return None


class BillingGateMiddleware(BaseHTTPMiddleware):
    """402 workspace-scoped requests while the workspace has no subscription."""

    async def dispatch(self, request: Request, call_next):
        # Cheapest check first, and read per-request so an incident flip of
        # BILLING_ENFORCED takes effect on the next request with no restart
        # beyond the compose env reload.
        if not billing_enforced():
            return await call_next(request)

        if _is_exempt(request):
            return await call_next(request)

        workspace_id = _bearer_workspace_id(request)
        if workspace_id is None:
            # No usable workspace context — let the downstream auth
            # dependency emit the proper 401 rather than masking it as 402.
            return await call_next(request)

        # Imported here, not at module scope: app.services.billing imports
        # the ORM models, and importing those while app.main is still
        # assembling its router graph risks a circular import.
        from app.services.billing import billing_402_body, resolve_billing_state

        db = SessionLocal()
        try:
            state = resolve_billing_state(db, workspace_id)
        except SQLAlchemyError:
            # Fail OPEN on a DB error. The gate exists to collect money,
            # not to be a second availability risk: if we cannot read the
            # subscription we must not lock a paying customer out, and the
            # request itself will fail on its own DB access anyway.
            log.exception(
                "billing gate: could not resolve state for workspace %s; "
                "allowing the request",
                workspace_id,
            )
            return await call_next(request)
        finally:
            db.close()

        if state.allowed:
            return await call_next(request)

        return JSONResponse(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            content=billing_402_body(state),
        )
