"""app/api/upload_deps.py — auth dependency for the meeting upload path (NUM-1123).

`/meetings/upload` must accept two kinds of caller:

1. A logged-in human (v2 session JWT) — the existing `get_principal` path.
2. The headless capture bot (NUM-1118), which has no interactive session and
   holds a long-lived **write-capable** API token (`numi_rw_...`).
3. The desktop app (NUM-1500), which also holds a `numi_rw_` token but a
   *per-install* one, minted by the signed-in member for their own workspace.
   `meeting_api_tokens.upload_binding` tells the two write callers apart — see
   DESKTOP_UPLOADER_ROLE below and NUM-1617 for why conflating them broke every
   desktop capture upload with a 422.

A read-only `numi_ro_` token (NUM-1066) must be REJECTED here — it is scoped to
the MCP read surface only. Keeping the two prefixes distinct means a read token
can never be silently accepted on a write path.

The write token carries no workspace claim; the workspace is discovered from the
`meeting_api_tokens` row the hash resolves to (that table is the auth boundary,
intentionally not workspace-scoped). The resulting Principal's `user_id` is the
token's `created_by_user_id` (a real user), so the `meetings.uploaded_by_user_id`
FK and the audit `actor_user_id` stay valid.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core.api_token import (
    BINDING_TOKEN_WORKSPACE,
    SCOPE_WRITE,
    hash_token,
    looks_like_api_token,
    looks_like_write_token,
)
from app.core.auth import get_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.meeting_api_token import MeetingApiToken

# Synthetic role for a write-token caller. Distinct from any human seat role so
# nothing downstream mistakes the bot for a manager/rep membership.
BOT_UPLOADER_ROLE = "bot_uploader"

# NUM-1617: a write token whose row says ``upload_binding='token_workspace'`` —
# i.e. a per-install desktop capture credential, minted by a signed-in member
# for their own workspace. It is NOT the shared capture-bot token, so it must
# not be pushed through the invite/nonce binding (which it can never satisfy,
# having no invite: that is the 422 every desktop capture hit). It carries the
# same authority a session JWT does, so the upload path treats it as a human
# upload: own workspace, quota-checked, fresh row, no recording_id honouring.
DESKTOP_UPLOADER_ROLE = "desktop_uploader"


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


def _write_principal(token: str, db: Session) -> Principal:
    row = (
        db.query(MeetingApiToken)
        .filter(MeetingApiToken.token_hash == hash_token(token))
        .first()
    )
    if row is None or row.revoked_at is not None:
        raise _unauthorized()
    # Defense in depth: the prefix says write, the DB scope must agree.
    if row.scope != SCOPE_WRITE:
        raise _unauthorized("Token is not write-capable")
    if row.created_by_user_id is None:
        # The FK owner was deleted (SET NULL); we cannot attribute an upload.
        raise _unauthorized("Write token has no owning user; re-mint it")

    # Best-effort last-used stamp; never block the upload on the write.
    try:
        row.last_used_at = datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()

    # NUM-1617: the binding rule is a property of the TOKEN ROW, never of the
    # request — a caller cannot elect to skip the nonce by asking nicely.
    role = (
        DESKTOP_UPLOADER_ROLE
        if row.upload_binding == BINDING_TOKEN_WORKSPACE
        else BOT_UPLOADER_ROLE
    )

    return Principal(
        user_id=row.created_by_user_id,
        workspace_id=row.workspace_id,
        role=role,
        session_id=row.id,
    )


def get_upload_principal(
    request: Request,
    db: Session = Depends(get_db),
) -> Principal:
    """Resolve the upload caller: a write API token OR a session JWT.

    Read-only `numi_ro_` tokens are explicitly rejected.
    """
    token = _bearer_token(request)

    if looks_like_write_token(token):
        return _write_principal(token, db)

    if looks_like_api_token(token):
        # A read-only numi_ro_ token reaching a write path — refuse clearly.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Read-only token cannot upload; a write-capable (numi_rw_) token is required",
        )

    # Not an API token → treat as a v2 session JWT via the existing verifier.
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return get_principal(credentials, db)
