"""app/api/deps.py — `current_principal()` auth dependency (NUM-456, plan §2).

A single FastAPI dependency resolves the authenticated caller on every
protected route and runs the six middleware checks in order:

1. ``Authorization: Bearer <jwt>`` present                  → 401 if missing
2. decode + verify signature / iss / aud / exp / iat        → 401 if invalid
3. ``token_version`` matches ``users.token_version``        → 401 if mismatch
4. membership ``(user_id, workspace_id)`` exists and active → 403 if missing
5. ``session_id`` row present, not revoked, not expired     → 401 otherwise
6. build :class:`Principal` and stash on ``request.state``

The result is stashed on ``request.state.principal`` so the repo layer can
read it without re-deriving auth context.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.jwt import TokenError, decode_access_token, decode_onboarding_token
from app.core.principal import Principal
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import WorkspaceMember

# ---------------------------------------------------------------------------
# Public-route allowlist (plan §2). Everything not listed requires a Principal.
# Exact paths plus prefix families. Consumed by a future global enforcement
# middleware (NUM-458); current_principal is also applied per-route via Depends.
# ---------------------------------------------------------------------------
PUBLIC_ROUTES: frozenset[str] = frozenset(
    {
        "/auth/login",
        "/auth/register",
        "/auth/verify-email",
        "/health",
        # NUM-1699: external model-vendor liveness. Scraped from outside the
        # network by num1743-vendor-health-monitor.yml, which is why it is
        # public: a monitor that has to be inside the VPN cannot watch the edge.
        # Reports reachability only - never a key, a quota, or a spend figure.
        "/healthz/model-vendors",
        # v2 unauthenticated endpoints
        "/auth/v2/register",
        "/auth/v2/login",
        "/auth/v2/refresh",
        # NUM-1740: one-click lifecycle-email unsubscribe. Token-authenticated
        # (signed single-purpose JWT in the query), clicked from a mail client
        # with no session.
        "/lifecycle/unsubscribe",
    }
)

PUBLIC_ROUTE_PREFIXES: tuple[str, ...] = (
    "/auth/password/reset/",
    "/webhooks/",
    # NUM-563: invite preview + activate are token-authenticated, not Bearer.
    "/api/invites/preview/",
    "/api/invites/activate",
    # NUM-611: onboarding wizard endpoints use the onboarding JWT, not the
    # workspace access token. The route handlers validate the onboarding
    # token via current_onboarding_user_id.
    "/onboarding/",
)


def is_public_route(path: str) -> bool:
    """True if *path* is on the unauthenticated allowlist."""
    if path in PUBLIC_ROUTES:
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_ROUTE_PREFIXES)


def _unauthorized(detail: str = "Invalid or expired token") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization")
    if not header:
        raise _unauthorized("Missing Authorization header")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("Malformed Authorization header")
    return token.strip()


def current_principal(
    request: Request,
    db: Session = Depends(get_db),
) -> Principal:
    """Resolve and return the :class:`Principal` for the current request."""
    # 1. Header present
    token = _bearer_token(request)

    # 2. Decode + verify signature / iss / aud / exp / iat
    try:
        claims = decode_access_token(token)
    except TokenError:
        raise _unauthorized()

    try:
        user_id = uuid.UUID(claims["sub"])
        workspace_id = uuid.UUID(claims["workspace_id"])
        session_id = uuid.UUID(claims["session_id"])
        token_version = int(claims["token_version"])
    except (KeyError, ValueError, TypeError):
        raise _unauthorized("Token is missing required claims")

    # 3. token_version match (revocation on password change / forced logout)
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise _unauthorized()
    if user.token_version != token_version:
        raise _unauthorized("Token has been revoked")

    # 4. Membership exists and is active (workspace role is authoritative here)
    if not user.is_active:
        raise _forbidden("User account is not active")
    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
        .first()
    )
    if member is None:
        raise _forbidden("User is not a member of this workspace")

    # 5. Session present, not revoked, not expired. AuthSession is
    #    workspace-scoped, so the workspace_id filter also satisfies the guard.
    auth_session = (
        db.query(AuthSession)
        .filter(
            AuthSession.id == session_id,
            AuthSession.workspace_id == workspace_id,
        )
        .first()
    )
    if auth_session is None or auth_session.revoked_at is not None:
        raise _unauthorized("Session is no longer valid")
    if auth_session.expires_at <= datetime.now(timezone.utc):
        raise _unauthorized("Session has expired")

    # 6. Build Principal and stash on request.state for the repo layer.
    principal = Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role=member.role,
        session_id=session_id,
        acl_user_id=user_id,  # NUM-1362: a JWT caller's ACL identity is itself
    )
    request.state.principal = principal
    return principal


def current_onboarding_user_id(
    request: Request,
    db: Session = Depends(get_db),
) -> uuid.UUID:
    """Resolve the user_id from an onboarding JWT (NUM-611).

    The onboarding token is issued by /auth/verify-email and the Google
    OAuth callback after the user verifies their email. It carries no
    workspace_id / role / session_id — the user has not yet created a
    workspace. The four /onboarding/* endpoints depend on this resolver
    instead of :func:`current_principal`.

    Raises 401 on missing/invalid/expired token or wrong purpose claim, 403
    when the user row has been deactivated since the token was issued.
    """
    token = _bearer_token(request)
    try:
        claims = decode_onboarding_token(token)
    except TokenError:
        raise _unauthorized("Invalid or expired onboarding token")

    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, ValueError, TypeError):
        raise _unauthorized("Onboarding token is missing required claims")

    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise _unauthorized("Invalid or expired onboarding token")
    if not user.is_active:
        raise _forbidden("User account is not active")
    return user_id


def require_role(role: str) -> Callable[[Principal], Principal]:
    """Return a FastAPI dependency that 403s unless the principal has *role*.

    Roles are workspace-scoped (read from ``WorkspaceMember.role`` by
    :func:`current_principal`), so the same user can be a manager in one
    workspace and a rep in another.
    """

    def _checker(principal: Principal = Depends(current_principal)) -> Principal:
        if principal.role != role:
            raise _forbidden(f"{role.capitalize()} access required")
        return principal

    return _checker
