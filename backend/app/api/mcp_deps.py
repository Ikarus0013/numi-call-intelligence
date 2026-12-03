"""app/api/mcp_deps.py — read-only API-token auth dependency (NUM-1066).

Resolves the caller of the sovereign meeting read surface (`/mcp/v1/...`, the
MCP server) from a long-lived ``numi_ro_`` bearer token instead of a JWT.

Why a separate dependency (not ``get_principal``): the read surface is consumed
by external tools (Claude via MCP, curl) that have no interactive session and
present a workspace-scoped, read-only credential. This resolver is the *only*
place that credential is accepted, and it mints a Principal whose role is
``mcp_readonly`` — the router it guards exposes GET routes only, so there is no
write path a token can reach.

The token itself carries no workspace claim; the workspace is discovered from
the ``meeting_api_tokens`` row the hash resolves to. That lookup runs against a
table that is intentionally NOT ``__workspace_scoped__`` (it is the auth
boundary), so the scope guard does not fire. Every read the returned Principal
then authorizes IS workspace-scoped by ``principal.workspace_id``.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.api_token import hash_token, looks_like_api_token
from app.core.database import get_db
from app.core.principal import Principal
from app.models.meeting_api_token import MeetingApiToken

# The synthetic workspace role carried by an API-token Principal. Distinct from
# "manager"/"rep" so nothing downstream mistakes a read-only token for a seat.
MCP_READONLY_ROLE = "mcp_readonly"


def _unauthorized(detail: str = "Invalid or expired API token") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer_token(request: Request) -> str:
    header = request.headers.get("Authorization")
    if not header:
        raise _unauthorized("Missing Authorization header")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("Malformed Authorization header")
    return token.strip()


def mcp_principal(
    request: Request,
    db: Session = Depends(get_db),
) -> Principal:
    """Resolve a read-only :class:`Principal` from a ``numi_ro_`` API token."""
    token = _bearer_token(request)
    if not looks_like_api_token(token):
        # Do not fall back to JWT verification here: this surface accepts API
        # tokens only, and a clear error beats a confusing JWT 401.
        raise _unauthorized("Not a read-only API token (expected numi_ro_ prefix)")

    row = (
        db.query(MeetingApiToken)
        .filter(MeetingApiToken.token_hash == hash_token(token))
        .first()
    )
    if row is None or row.revoked_at is not None:
        raise _unauthorized()

    # Best-effort last-used stamp; never block the read on the write.
    try:
        row.last_used_at = datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()

    principal = Principal(
        # No real user behind an API token; reuse the token id for both slots so
        # the frozen Principal shape holds. Only workspace_id is authoritative
        # for the workspace-scoped reads this guards.
        user_id=row.id,
        workspace_id=row.workspace_id,
        role=MCP_READONLY_ROLE,
        session_id=row.id,
        # NUM-1362: the ACL identity is the token *creator*, so a read filters
        # to that person's owner + shared + workspace view. None for a legacy
        # token with no recorded creator (or one whose creator was deleted —
        # ON DELETE SET NULL): such a token fails closed to workspace-visible
        # meetings only and can never see anyone's private recording.
        acl_user_id=row.created_by_user_id,
    )
    request.state.principal = principal
    return principal
