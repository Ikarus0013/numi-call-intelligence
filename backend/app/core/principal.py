"""app/core/principal.py — the authenticated caller object (NUM-456).

`Principal` is the *only* auth object the rest of the app sees. Routes that
touch workspace-owned data depend on
:func:`app.api.deps.current_principal`, which builds a Principal from the
verified JWT + database state and reads ``principal.workspace_id`` for repo
calls. No route reads the raw JWT or trusts a workspace id from the URL/body.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    """Authenticated caller bound to a single active workspace.

    Attributes
    ----------
    user_id
        The authenticated user.
    workspace_id
        The active workspace. Every workspace-scoped query is filtered by
        this value.
    role
        The caller's role *in the active workspace* (from the membership
        row, not a global role).
    session_id
        The ``auth_sessions`` row backing this token, used for revocation.
    acl_user_id
        The user whose meeting-ACL view this principal reads (NUM-1362).
        For a JWT principal this is the same as ``user_id``. For a read-only
        API-token principal it is the token *creator*
        (``MeetingApiToken.created_by_user_id``) — or ``None`` for a legacy
        token with no recorded creator, which fails closed to
        workspace-visible meetings only. ``user_id`` on a token principal is a
        synthetic slot (the token id), so ACL enforcement must read this field,
        never ``user_id``.
    """

    user_id: uuid.UUID
    workspace_id: uuid.UUID
    role: str
    session_id: uuid.UUID
    acl_user_id: uuid.UUID | None = None
