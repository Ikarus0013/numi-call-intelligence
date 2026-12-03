"""app/api/workspace_invites.py — copy-link workspace teammate invites (NUM-1365).

The "Invite Teammates" flow behind the manager-only sidebar button. It is a thin,
copy-link-first surface layered on the existing rep-invite machinery:

* Storage reuses ``rep_invites`` (:class:`app.models.rep_invite.RepInvite`) with
  ``role="rep"`` — the accept flow already turns ``role="rep"`` into a
  ``WorkspaceMember(role="member")``. No new table, no migration.
* The accept path is the *existing* public flow: ``GET/POST /api/invites/{token}``
  and the ``/(public)/invite/[token]`` page. This module only mints the token and
  hands back a copy-link; it never re-implements activation.

Differences from :mod:`app.api.invites` (the sales rep-invite surface):

* **Copy-link, no SMTP.** ``POST`` returns the raw token + invite path so the
  manager can copy a link. There is no email dependency (v1). The raw token is
  shown exactly once, on create — it is never stored in the clear and never
  returned by the list endpoint.
* **7-day expiry** (rep invites are 14).
* **Member only.** Every invite joins as a workspace *member*; there is no role
  selector. Managers/owners are provisioned some other way.
* **Manager-gated on ``("manager", "owner")``** — meeting-assistant workspaces run
  "owner" as the top role, so an owner must pass the gate too (mirrors
  ``/meetings-metrics`` and the FE ``isManager``).
* **Workspace-scoped list/revoke** — any manager sees every pending invite in the
  workspace, not just the ones they personally issued (it is a team roster, not a
  per-manager outbox).

The confidentiality guarantee Ruben flagged (an invitee must not see the whole
workspace's meetings) is upheld by the meeting ACL (NUM-1359/1360), not here: a
freshly-joined member sees only ``visibility="workspace"`` meetings plus anything
explicitly shared with them. This module opens no meeting-read surface.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.rep_invite import RepInvite
from app.models.user import User
from app.services.invite import generate_invite_token, hash_invite_token

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workspace/invites", tags=["workspace-invites"])

_INVITE_TTL = timedelta(days=7)
# Every teammate invite joins as a member; the RepInvite.role="rep" value maps to
# a WorkspaceMember(role="member") in the shared accept flow.
_MEMBER_INVITE_ROLE = "rep"


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class CreateWorkspaceInviteRequest(BaseModel):
    email: EmailStr


class WorkspaceInviteOut(BaseModel):
    """Metadata for a pending invite. Never carries the raw token."""

    id: uuid.UUID
    email: str
    status: Literal["active", "revoked", "accepted", "expired"]
    expires_at: datetime
    created_at: datetime


class CreateWorkspaceInviteResponse(WorkspaceInviteOut):
    """Create response — additionally carries the one-time copy-link.

    ``token`` and ``invite_path`` appear only here, only once. The frontend
    composes the full URL as ``window.location.origin + invite_path``.
    """

    token: str
    invite_path: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _require_manager(principal: Principal) -> None:
    """403 unless the caller manages their active workspace.

    Accepts "owner" as well as "manager": meeting-assistant workspaces run
    "owner" as the top role, and the FE gates the sidebar button on the same
    (manager | owner) predicate, so the endpoint must agree or the button and
    the API disagree.
    """
    if principal.role not in ("manager", "owner"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager access required.",
        )


def _derive_status(
    invite: RepInvite, *, now: datetime
) -> Literal["active", "revoked", "accepted", "expired"]:
    if invite.revoked_at is not None:
        return "revoked"
    if invite.accepted_at is not None:
        return "accepted"
    if invite.expires_at <= now:
        return "expired"
    return "active"


def _to_out(invite: RepInvite, *, now: datetime) -> WorkspaceInviteOut:
    return WorkspaceInviteOut(
        id=invite.id,
        email=invite.email,
        status=_derive_status(invite, now=now),
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )


# ---------------------------------------------------------------------------
# POST /api/workspace/invites
# ---------------------------------------------------------------------------


@router.post("", response_model=CreateWorkspaceInviteResponse)
def create_workspace_invite(
    body: CreateWorkspaceInviteRequest,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> CreateWorkspaceInviteResponse:
    """Mint a single-use, 7-day, workspace-bound invite and return a copy-link.

    Manager/owner only. Idempotent per email: any prior live invite for the same
    email in this workspace is revoked first, so there is at most one live invite
    per address. Returns 409 if the email already belongs to a Numi account —
    the manager needs to know the link would not work rather than copying a dud.
    """
    _require_manager(principal)

    email_lower = body.email.lower()
    now = _now()

    # A link cannot onboard an address that already has an account: the accept
    # flow 409s on activation. Surface it now with a clear message (this is an
    # authenticated manager inviting into their own workspace, so there is no
    # enumeration surface to protect the way public signup has).
    existing_user = db.query(User).filter(User.email == email_lower).first()
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email already belongs to a Numi account.",
        )

    # Revoke any prior live invite for this email in this workspace (idempotent
    # re-invite → exactly one live invite per address).
    prior = (
        db.query(RepInvite)
        .filter(
            RepInvite.workspace_id == principal.workspace_id,
            RepInvite.email == email_lower,
            RepInvite.accepted_at.is_(None),
            RepInvite.revoked_at.is_(None),
        )
        .first()
    )
    if prior is not None:
        prior.revoked_at = now
        db.flush()

    raw_token = generate_invite_token()
    invite = RepInvite(
        id=uuid.uuid4(),
        email=email_lower,
        role=_MEMBER_INVITE_ROLE,
        invited_by_rep_id=principal.user_id,
        workspace_id=principal.workspace_id,
        token_hash=hash_invite_token(raw_token),
        expires_at=now + _INVITE_TTL,
        created_at=now,
    )
    db.add(invite)
    db.commit()

    base = _to_out(invite, now=now)
    return CreateWorkspaceInviteResponse(
        **base.model_dump(),
        token=raw_token,
        invite_path=f"/invite/{raw_token}",
    )


# ---------------------------------------------------------------------------
# GET /api/workspace/invites
# ---------------------------------------------------------------------------


@router.get("", response_model=list[WorkspaceInviteOut])
def list_workspace_invites(
    principal: Annotated[Principal, Depends(current_principal)],
    invite_status: Annotated[
        Literal["active", "all"], Query(alias="status")
    ] = "active",
    db: Session = Depends(get_db),
) -> list[WorkspaceInviteOut]:
    """List invites for the whole workspace (manager/owner only).

    ``status=active`` (default) → not revoked, not accepted, not expired.
    ``status=all`` → full history. Never returns raw tokens.
    """
    _require_manager(principal)
    now = _now()

    q = db.query(RepInvite).filter(
        RepInvite.workspace_id == principal.workspace_id,
        RepInvite.role == _MEMBER_INVITE_ROLE,
    )
    if invite_status == "active":
        q = q.filter(
            RepInvite.accepted_at.is_(None),
            RepInvite.revoked_at.is_(None),
            RepInvite.expires_at > now,
        )

    rows = q.order_by(RepInvite.created_at.desc()).all()
    return [_to_out(r, now=now) for r in rows]


# ---------------------------------------------------------------------------
# DELETE /api/workspace/invites/{invite_id}
# ---------------------------------------------------------------------------


@router.delete("/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_workspace_invite(
    invite_id: uuid.UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> Response:
    """Revoke a pending invite. Manager/owner only, scoped to the workspace."""
    _require_manager(principal)

    invite = (
        db.query(RepInvite)
        .filter(
            RepInvite.id == invite_id,
            RepInvite.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if invite is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invite not found.",
        )

    if invite.revoked_at is None and invite.accepted_at is None:
        invite.revoked_at = _now()
        db.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
