"""app/models/meeting_acl.py — per-recording access control (NUM-1359, NUM-1290 C1).

Foundation for the "owner-only by default, share to a team/group" confidentiality
model Ruben asked for. Three additive, workspace-scoped tables sit *alongside*
``meetings`` and layer an access-control predicate on top of the mandatory
workspace filter — they never replace it:

  * ``meeting_groups``        — a named set of users inside one workspace.
  * ``meeting_group_members`` — membership edges (unique per group+user).
  * ``meeting_shares``        — a meeting granted to a group (unique per meeting+group).

Enforcement (C2, separate ticket) reads as:

    visible = (row.workspace_id == principal.workspace_id)          # scope guard, unchanged
              AND (
                  row.visibility == 'workspace'                     # whole-workspace
                  OR row.uploaded_by_user_id == principal.user_id   # owner
                  OR EXISTS share -> group -> membership(principal)  # shared to a group I'm in
              )

The workspace_id filter stays the mandatory outer AND-predicate; the ACL is the
*additional* inner clause. Every table carries its own ``workspace_id`` and opts
into the scope guard (``__workspace_scoped__``) so no ACL read can ever escape the
workspace boundary, even though group_id/meeting_id already imply a workspace.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class MeetingGroup(Base):
    """A named set of users, scoped to one workspace, that meetings can be shared with."""

    __tablename__ = "meeting_groups"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # Who created the group. SET NULL on user deletion — the group and its shares
    # survive the creator leaving the workspace.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )


class MeetingGroupMember(Base):
    """A membership edge: one user belongs to one group. Unique per (group, user)."""

    __tablename__ = "meeting_group_members"
    __workspace_scoped__ = True
    __table_args__ = (
        sa.UniqueConstraint(
            "group_id", "user_id", name="uq_meeting_group_members_group_user"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Denormalised from the parent group so the scope guard can filter membership
    # reads by workspace directly (the ACL is an AND-predicate on top of scope).
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meeting_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Hard delete the edge when the user is deleted — a membership to a ghost user
    # is meaningless, and the unique(group_id, user_id) needs a non-null user_id.
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )


class MeetingShare(Base):
    """A grant: one meeting is shared with one group. Unique per (meeting, group)."""

    __tablename__ = "meeting_shares"
    __workspace_scoped__ = True
    __table_args__ = (
        sa.UniqueConstraint(
            "meeting_id", "group_id", name="uq_meeting_shares_meeting_group"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Denormalised from the meeting/group (both live in the same workspace) so the
    # scope guard can filter share reads by workspace directly.
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meeting_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
