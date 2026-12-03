"""app/core/consent_gate.py — workspace consent gate middleware (NUM-583).

While `workspaces.consent_attested = false`, every workspace-scoped
route is short-circuited with a 403 `consent_required` envelope so the
frontend can render the attestation modal without first receiving real
workspace data. The attestation endpoint itself and the auth/bootstrap
surface are exempt so the owner can read enough state to attest.

The gate runs as a Starlette HTTP middleware (not a FastAPI dependency)
so it covers every workspace router uniformly — including ones added
later — without each router opting in.
"""

from __future__ import annotations

import re
import uuid

from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.api.deps import is_public_route
from app.core.database import SessionLocal
from app.core.jwt import TokenError, decode_access_token
from app.models.workspace import Workspace

# Paths exempt from the gate even though they require auth. Owners
# must be able to read identity + workspace list and POST consent
# before they have attested.
_EXEMPT_PATHS: frozenset[str] = frozenset(
    {
        "/me",
        "/auth/v2/me",
        "/auth/v2/logout",
        "/auth/v2/refresh",
        "/auth/v2/switch-workspace",
    }
)

_CONSENT_POST_RE = re.compile(r"^/api/workspaces/[^/]+/consent/?$")


def _is_exempt(request: Request) -> bool:
    if request.method == "OPTIONS":
        return True
    path = request.url.path
    if is_public_route(path):
        return True
    if path in _EXEMPT_PATHS:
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


def _consent_required_response() -> Response:
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": "consent_required"},
    )


class ConsentGateMiddleware(BaseHTTPMiddleware):
    """403 workspace-scoped requests until the workspace has attested."""

    async def dispatch(self, request: Request, call_next):
        if _is_exempt(request):
            return await call_next(request)

        workspace_id = _bearer_workspace_id(request)
        if workspace_id is None:
            # No usable workspace context — let the downstream auth
            # dependency emit the proper 401.
            return await call_next(request)

        db = SessionLocal()
        try:
            attested = (
                db.query(Workspace.consent_attested)
                .filter(Workspace.id == workspace_id)
                .scalar()
            )
        except SQLAlchemyError:
            attested = None
        finally:
            db.close()

        if attested is False:
            return _consent_required_response()
        # attested is None → unknown workspace; let downstream handle it.
        return await call_next(request)
