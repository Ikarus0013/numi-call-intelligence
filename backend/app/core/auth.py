"""Legacy auth helpers — now delegating to the v2 token verifier (NUM-719).

The 16 routers still importing ``get_current_user`` / ``get_principal`` from
this module used to decode JWTs via ``jose.jwt.decode(token, secret, algorithms=...)``
with no ``audience=`` argument. python-jose rejects any token that carries an
``aud`` claim when no audience is supplied, which meant every v2 access token
(issued with ``aud="numi-app"``) failed legacy decoding with 401, while the v2
deps (``app.api.deps.current_principal``) accepted the same token.

Result on staging: ``/auth/v2/me`` worked but ``/calls``, ``/dashboard``, etc.
returned 401 on every request. NUM-719.

Fix: route all decoding here through :func:`app.core.jwt.decode_access_token`,
which validates iss/aud/exp/iat, supports secret rotation, and accepts the
clock-skew leeway. The Principal is built from the verified claims so the
workspace_id and role match what auth_v2 minted into the JWT — no more "first
membership wins" lookup that ignored the user's active workspace.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.jwt import TokenError, decode_access_token
from app.core.principal import Principal as _V2Principal
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import WorkspaceMember

# Re-export the v2 Principal so existing ``from app.core.auth import Principal``
# call sites keep working. The shape (user_id / workspace_id / role / session_id)
# is the one routes already consume via ``principal.user_id`` etc.
Principal = _V2Principal

_bearer = HTTPBearer()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _claims_from_bearer(credentials: HTTPAuthorizationCredentials) -> dict:
    try:
        return decode_access_token(credentials.credentials)
    except TokenError:
        raise _unauthorized()


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)],
    db: Session = Depends(get_db),
) -> User:
    claims = _claims_from_bearer(credentials)
    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, ValueError, TypeError):
        raise _unauthorized()
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise _unauthorized()
    return user


def require_manager(current_user: Annotated[User, Depends(get_current_user)]) -> User:
    if current_user.role != "manager":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Manager access required")
    return current_user


def get_principal(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)],
    db: Session = Depends(get_db),
) -> Principal:
    """Resolve the caller from the verified v2 access token.

    The previous implementation derived ``workspace_id`` from "oldest
    WorkspaceMember row" because v1 tokens carried only ``sub``. v2 tokens
    embed the active workspace and the workspace-scoped role directly, so
    we trust them — after confirming the membership still exists and is
    consistent with the token (token_version + user is_active).
    """
    claims = _claims_from_bearer(credentials)
    try:
        user_id = uuid.UUID(claims["sub"])
        workspace_id = uuid.UUID(claims["workspace_id"])
        session_id = uuid.UUID(claims["session_id"])
        token_version = int(claims["token_version"])
        role = claims["role"]
    except (KeyError, ValueError, TypeError):
        raise _unauthorized()

    user = db.query(User).filter(User.id == user_id).first()
    if user is None or not user.is_active or user.token_version != token_version:
        raise _unauthorized()

    member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
        .first()
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not a member of this workspace",
        )

    auth_session = (
        db.query(AuthSession)
        .filter(
            AuthSession.id == session_id,
            AuthSession.workspace_id == workspace_id,
        )
        .first()
    )
    if auth_session is None or auth_session.revoked_at is not None:
        raise _unauthorized()
    if auth_session.expires_at <= datetime.now(timezone.utc):
        raise _unauthorized()

    return Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role=role,
        session_id=session_id,
        acl_user_id=user_id,  # NUM-1362: a JWT caller's ACL identity is itself
    )
