"""app/services/auth_session_issue.py — mint a workspace session (NUM-1466).

Extracted from the Google-OAuth web callback so the desktop exchange
(``/api/auth/desktop/exchange``) issues sessions through the *exact same* path:
create the ``auth_sessions`` row (storing only the refresh-token hash), mint the
15-min access token, and fire the once-per-rep ``app_first_opened`` activation
event. One implementation, so the two entry points can never drift.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.jwt import (
    REFRESH_TOKEN_TTL,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)
from app.models.auth_session import AuthSession
from app.models.user import User


def issue_workspace_session(
    db: Session,
    *,
    user: User,
    workspace_id: uuid.UUID,
    role: str,
    now: datetime,
    ip: str = "",
    ua: str | None = None,
) -> tuple[str, str]:
    """Create an ``AuthSession`` and return ``(access_token, raw_refresh)``.

    Does NOT commit — the caller owns the transaction boundary. Mirrors the
    session leg of ``app/api/auth_google.py::google_callback``.
    """
    session_id = uuid.uuid4()

    raw_refresh = issue_refresh_token(
        user_id=user.id,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )
    db.add(
        AuthSession(
            id=session_id,
            user_id=user.id,
            workspace_id=workspace_id,
            refresh_token_hash=hash_refresh_token(raw_refresh),
            ip=ip,
            ua=ua,
            expires_at=now + REFRESH_TOKEN_TTL,
        )
    )
    access_token = issue_access_token(
        user_id=user.id,
        workspace_id=workspace_id,
        role=role,
        session_id=session_id,
        token_version=user.token_version,
        now=now,
    )

    # NUM-711: emit `app_first_opened` once per rep via the same atomic CAS the
    # email/password and onboarding paths use, so a returning user doesn't
    # re-fire.
    from app.models.workspace import Workspace
    from app.services.activation import stamp_first_session

    ws = db.get(Workspace, workspace_id)
    if ws is not None:
        stamp_first_session(
            db,
            user_id=user.id,
            workspace_id=workspace_id,
            plan=ws.plan,
            consent_attested=bool(ws.consent_attested),
        )

    return access_token, raw_refresh
