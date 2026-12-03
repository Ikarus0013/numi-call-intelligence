"""Meeting groups + per-recording sharing + owner visibility controls (NUM-1361, NUM-1290 C3).

The mutation half of the confidentiality model whose data model is NUM-1359 (C1)
and whose read enforcement is NUM-1362/NUM-1360 (C4/C2). A meeting is
owner-only (`private`) by default; this surface is how an owner *widens* that:

  * set the meeting `workspace`-visible (everyone in the workspace), or
  * share it to a named group of users (`meeting_groups` / `meeting_group_members`).

Two guards, deliberately different, sit on this surface:

  * **Owner-only** on the access-changing meeting mutations — only
    ``Meeting.uploaded_by_user_id`` may share / unshare / set-visibility their own
    meeting. A non-owner gets 403 (the ticket's explicit contract: a member who
    is not the owner is refused by identity, not hidden behind a 404). Reads stay
    404-for-unseeable on the read surface (NUM-1360); mutation is owner-gated.

  * **Creator-or-manager** on group management (rename / delete / membership).
    This is the load-bearing guard for confidentiality: if *any* member could add
    themselves to a group, sharing a meeting to a group would be meaningless —
    an attacker would just join the group and read it. So only the group's
    creator (who owns the team definition) or a workspace manager (ops safety,
    and the fallback administrator once a creator leaves and ``created_by_user_id``
    goes NULL) may change a group's membership. Group *creation* and *listing*
    are open to any member; a group with no meeting shared to it grants nothing.

Managers get no god-view (NUM-1290 D1): a manager may administer groups and delete
meetings (ops), but joining a group only ever reveals meetings an owner
*deliberately* shared to that group — never an owner's still-private recording.

Group-management paths live under ``/meeting-groups`` (not ``/meetings/...``) so
they can never be shadowed by the ``/meetings/{meeting_id}`` UUID route, matching
the ``/meeting-api-tokens`` convention in :mod:`app.api.meetings`.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroup, MeetingGroupMember, MeetingShare
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.services import audit

logger = logging.getLogger(__name__)
router = APIRouter()

MANAGER_ROLE = "manager"
_VISIBILITIES = {"private", "workspace"}


# --- response / request shapes -------------------------------------------------


class GroupMemberInfo(BaseModel):
    user_id: str
    name: str | None = None
    email: str | None = None


class GroupInfo(BaseModel):
    id: str
    name: str
    created_by_user_id: str | None
    created_at: str | None
    members: list[GroupMemberInfo] = []


class ShareInfo(BaseModel):
    group_id: str
    group_name: str | None
    created_at: str | None


class CreateGroupRequest(BaseModel):
    name: str


class RenameGroupRequest(BaseModel):
    name: str


class AddMemberRequest(BaseModel):
    user_id: uuid.UUID


class ShareRequest(BaseModel):
    group_id: uuid.UUID


class SetVisibilityRequest(BaseModel):
    visibility: str


# --- helpers -------------------------------------------------------------------


def _clean_name(raw: str) -> str:
    name = (raw or "").strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Group name must not be empty.",
        )
    return name[:200]


def _group_or_404(db: Session, group_id: uuid.UUID, principal: Principal) -> MeetingGroup:
    """The group in the caller's workspace, or 404 (never leaks other workspaces)."""
    group = (
        db.query(MeetingGroup)
        .filter(
            MeetingGroup.id == group_id,
            MeetingGroup.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


def _manageable_group_or_error(
    db: Session, group_id: uuid.UUID, principal: Principal
) -> MeetingGroup:
    """A group the caller may rename / delete / change membership on.

    Creator or workspace manager only (see module docstring). 404 first so a
    non-existent group can't be told apart from one in another workspace.
    """
    group = _group_or_404(db, group_id, principal)
    is_creator = group.created_by_user_id == principal.user_id
    if not (is_creator or principal.role == MANAGER_ROLE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the group's creator or a workspace manager may manage this group.",
        )
    return group


def _owned_meeting_or_error(
    db: Session, meeting_id: uuid.UUID, principal: Principal
) -> Meeting:
    """The caller's OWN meeting, or an error.

    404 when the meeting is not in the caller's workspace; 403 when it is but the
    caller is not the uploader. The 403 (rather than 404) for a same-workspace
    non-owner is the ticket's explicit contract for share/unshare/set-visibility.
    """
    meeting = (
        db.query(Meeting)
        .filter(
            Meeting.id == meeting_id,
            Meeting.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    if meeting.uploaded_by_user_id != principal.user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the meeting owner may change its sharing or visibility.",
        )
    return meeting


def _members(db: Session, group: MeetingGroup) -> list[GroupMemberInfo]:
    rows = (
        db.query(MeetingGroupMember, User)
        .outerjoin(User, User.id == MeetingGroupMember.user_id)
        .filter(
            MeetingGroupMember.workspace_id == group.workspace_id,
            MeetingGroupMember.group_id == group.id,
        )
        .all()
    )
    return [
        GroupMemberInfo(
            user_id=str(m.user_id),
            name=getattr(u, "name", None) if u is not None else None,
            email=getattr(u, "email", None) if u is not None else None,
        )
        for (m, u) in rows
    ]


def _group_info(db: Session, group: MeetingGroup) -> GroupInfo:
    return GroupInfo(
        id=str(group.id),
        name=group.name,
        created_by_user_id=(
            str(group.created_by_user_id) if group.created_by_user_id else None
        ),
        created_at=group.created_at.isoformat() if group.created_at else None,
        members=_members(db, group),
    )


# --- group CRUD ----------------------------------------------------------------


@router.get("/meeting-groups", response_model=list[GroupInfo])
def list_groups(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """List the workspace's meeting groups (with members), newest first. Any
    member may list — a group grants nothing until an owner shares a meeting to it."""
    groups = (
        db.query(MeetingGroup)
        .filter(MeetingGroup.workspace_id == principal.workspace_id)
        .order_by(MeetingGroup.created_at.desc())
        .all()
    )
    return [_group_info(db, g) for g in groups]


@router.post("/meeting-groups", status_code=201, response_model=GroupInfo)
def create_group(
    body: CreateGroupRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Create a workspace-scoped meeting group. The caller becomes its creator
    (the party who — alongside workspace managers — may manage its membership)."""
    group = MeetingGroup(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        name=_clean_name(body.name),
        created_by_user_id=principal.user_id,
    )
    db.add(group)
    db.commit()
    return _group_info(db, group)


@router.patch("/meeting-groups/{group_id}", response_model=GroupInfo)
def rename_group(
    group_id: uuid.UUID,
    body: RenameGroupRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Rename a group (creator or manager only)."""
    group = _manageable_group_or_error(db, group_id, principal)
    group.name = _clean_name(body.name)
    db.commit()
    return _group_info(db, group)


@router.delete("/meeting-groups/{group_id}", status_code=204)
def delete_group(
    group_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Delete a group (creator or manager only). Its membership edges and any
    meeting shares to it cascade away (FK ``ON DELETE CASCADE``), so meetings
    shared only to this group revert to owner-only visibility."""
    group = _manageable_group_or_error(db, group_id, principal)
    db.delete(group)
    db.commit()
    return None


@router.post("/meeting-groups/{group_id}/members", status_code=201, response_model=GroupInfo)
def add_group_member(
    group_id: uuid.UUID,
    body: AddMemberRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Add a workspace member to a group (creator or manager only).

    The target must be a member of THIS workspace — a group can never reference a
    user from another workspace. Idempotent: re-adding an existing member is a
    no-op (the unique(group_id, user_id) constraint is caught and swallowed)."""
    group = _manageable_group_or_error(db, group_id, principal)

    is_member = (
        db.query(WorkspaceMember)
        .filter(
            WorkspaceMember.workspace_id == principal.workspace_id,
            WorkspaceMember.user_id == body.user_id,
        )
        .first()
    )
    if is_member is None:
        raise HTTPException(
            status_code=404,
            detail="User is not a member of this workspace.",
        )

    db.add(
        MeetingGroupMember(
            id=uuid.uuid4(),
            workspace_id=principal.workspace_id,
            group_id=group.id,
            user_id=body.user_id,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        # Already a member — the unique(group_id, user_id) fired. Idempotent.
        db.rollback()
    return _group_info(db, group)


@router.delete("/meeting-groups/{group_id}/members/{user_id}", status_code=204)
def remove_group_member(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Remove a member from a group (creator or manager only). Idempotent."""
    _manageable_group_or_error(db, group_id, principal)
    (
        db.query(MeetingGroupMember)
        .filter(
            MeetingGroupMember.workspace_id == principal.workspace_id,
            MeetingGroupMember.group_id == group_id,
            MeetingGroupMember.user_id == user_id,
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return None


# --- meeting sharing + visibility (owner-only) ---------------------------------


@router.get("/meetings/{meeting_id}/shares", response_model=list[ShareInfo])
def list_shares(
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """List the groups a meeting is shared to (owner only — it is the owner's
    control surface for who can see their recording)."""
    _owned_meeting_or_error(db, meeting_id, principal)
    shares = (
        db.query(MeetingShare)
        .filter(
            MeetingShare.workspace_id == principal.workspace_id,
            MeetingShare.meeting_id == meeting_id,
        )
        .all()
    )
    # Resolve group names in a single workspace-scoped query rather than a join —
    # the scope guard requires an explicit workspace filter on every scoped table
    # a statement touches, and a LEFT JOIN with a right-side workspace filter would
    # change its semantics.
    group_ids = [s.group_id for s in shares]
    names: dict[uuid.UUID, str] = {}
    if group_ids:
        names = {
            g.id: g.name
            for g in db.query(MeetingGroup).filter(
                MeetingGroup.workspace_id == principal.workspace_id,
                MeetingGroup.id.in_(group_ids),
            )
        }
    return [
        ShareInfo(
            group_id=str(s.group_id),
            group_name=names.get(s.group_id),
            created_at=s.created_at.isoformat() if s.created_at else None,
        )
        for s in shares
    ]


@router.post("/meetings/{meeting_id}/shares", status_code=201)
def share_meeting(
    request: Request,
    meeting_id: uuid.UUID,
    body: ShareRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Share the caller's own meeting to a group (owner only).

    The group must exist in the workspace. Idempotent: re-sharing to the same
    group is a no-op. Audited (the access-widening event)."""
    _owned_meeting_or_error(db, meeting_id, principal)
    # The group must be a real group in this workspace.
    _group_or_404(db, body.group_id, principal)

    existing = (
        db.query(MeetingShare)
        .filter(
            MeetingShare.workspace_id == principal.workspace_id,
            MeetingShare.meeting_id == meeting_id,
            MeetingShare.group_id == body.group_id,
        )
        .first()
    )
    if existing is None:
        db.add(
            MeetingShare(
                id=uuid.uuid4(),
                workspace_id=principal.workspace_id,
                meeting_id=meeting_id,
                group_id=body.group_id,
            )
        )
        audit.record(
            db,
            audit.AuditContext(
                workspace_id=principal.workspace_id,
                actor_user_id=principal.user_id,
                **audit.fields_from_request(request),
            ),
            audit.Action.MEETING_WRITE,
            audit.Target.MEETING,
            target_id=meeting_id,
            metadata={"op": "share", "group_id": str(body.group_id)},
        )
        try:
            db.commit()
        except IntegrityError:
            # Raced another share of the same (meeting, group). Already shared.
            db.rollback()
    return {"meeting_id": str(meeting_id), "group_id": str(body.group_id), "shared": True}


@router.delete("/meetings/{meeting_id}/shares/{group_id}", status_code=204)
def unshare_meeting(
    request: Request,
    meeting_id: uuid.UUID,
    group_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Revoke a group's access to the caller's own meeting (owner only).

    Idempotent — a 204 whether or not the share existed. Audited when a share was
    actually removed."""
    _owned_meeting_or_error(db, meeting_id, principal)
    removed = (
        db.query(MeetingShare)
        .filter(
            MeetingShare.workspace_id == principal.workspace_id,
            MeetingShare.meeting_id == meeting_id,
            MeetingShare.group_id == group_id,
        )
        .delete(synchronize_session=False)
    )
    if removed:
        audit.record(
            db,
            audit.AuditContext(
                workspace_id=principal.workspace_id,
                actor_user_id=principal.user_id,
                **audit.fields_from_request(request),
            ),
            audit.Action.MEETING_WRITE,
            audit.Target.MEETING,
            target_id=meeting_id,
            metadata={"op": "unshare", "group_id": str(group_id)},
        )
    db.commit()
    return None


@router.put("/meetings/{meeting_id}/visibility")
def set_visibility(
    request: Request,
    meeting_id: uuid.UUID,
    body: SetVisibilityRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Set a meeting's baseline visibility (owner only): ``private`` (owner + any
    groups it is shared to) or ``workspace`` (everyone in the workspace).

    Group shares are orthogonal — flipping back to ``private`` does not drop
    existing shares, it just removes the whole-workspace grant. Audited."""
    visibility = (body.visibility or "").strip().lower()
    if visibility not in _VISIBILITIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"visibility must be one of: {', '.join(sorted(_VISIBILITIES))}.",
        )
    meeting = _owned_meeting_or_error(db, meeting_id, principal)
    if meeting.visibility != visibility:
        meeting.visibility = visibility
        audit.record(
            db,
            audit.AuditContext(
                workspace_id=principal.workspace_id,
                actor_user_id=principal.user_id,
                **audit.fields_from_request(request),
            ),
            audit.Action.MEETING_WRITE,
            audit.Target.MEETING,
            target_id=meeting_id,
            metadata={"op": "set_visibility", "visibility": visibility},
        )
        db.commit()
    return {"meeting_id": str(meeting_id), "visibility": visibility}


# --- workspace roster (group member picker) ------------------------------------


class WorkspaceMemberInfo(BaseModel):
    user_id: str
    name: str | None = None
    email: str | None = None


@router.get("/meeting-share-candidates", response_model=list[WorkspaceMemberInfo])
def list_share_candidates(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """The workspace members a group may be built from (NUM-1363, NUM-1290 C5).

    The group member picker needs this: ``add_group_member`` takes a ``user_id``,
    so without a roster read a newly created group can never be populated and the
    whole share flow dead-ends on an empty picker.

    Open to any workspace member, like ``list_groups`` — and for the same reason:
    a roster grants no access to anything. Group *membership* stays creator-or-
    manager gated (see the module docstring), so knowing who exists never lets a
    caller add themselves to a group and reach an owner's private recording.

    Scoped to the caller's own workspace via ``WorkspaceMember``; never leaks a
    user from another workspace. Lives at ``/meeting-share-candidates`` rather
    than under ``/meeting-groups/...`` so it cannot be shadowed by the
    ``/meeting-groups/{group_id}`` UUID route.
    """
    rows = (
        db.query(User)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .filter(WorkspaceMember.workspace_id == principal.workspace_id)
        .order_by(User.created_at)
        .all()
    )
    return [
        WorkspaceMemberInfo(
            user_id=str(u.id),
            name=getattr(u, "name", None),
            email=getattr(u, "email", None),
        )
        for u in rows
    ]
