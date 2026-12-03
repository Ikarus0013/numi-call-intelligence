"""app/services/meeting_acl.py — per-recording visibility predicate (NUM-1290 C2/C4).

The single source of truth for "which meetings may this caller read". It returns a
SQLAlchemy boolean expression you AND onto a query that is *already* filtered by
``Meeting.workspace_id == workspace_id`` — it layers the access-control clause on
top of the mandatory workspace scope, it never replaces it (see the enforcement
sketch in :mod:`app.models.meeting_acl`).

    visible = (Meeting.workspace_id == workspace_id)        # scope guard — caller's job
              AND visible_meetings_clause(workspace_id, uid)  # this module

``acting_user_id``
------------------
The user whose ACL view we compute. For the webapp this is the JWT user; for the
read-only MCP/API surface (:mod:`app.api.mcp_read`) it is the token *creator*
(``MeetingApiToken.created_by_user_id``, carried on ``Principal.acl_user_id``).

``None`` means we cannot attribute the read to a real user — a legacy ``numi_ro_``
token minted before creator-tracking, or one whose creator was later deleted
(``ON DELETE SET NULL``). That caller is **fail-closed** to workspace-visible
meetings only: it can never see anyone's private or group-shared recording.
"""

from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingGroupMember, MeetingShare


def visible_meetings_clause(
    workspace_id: uuid.UUID, acting_user_id: uuid.UUID | None
) -> ColumnElement[bool]:
    """Boolean predicate over ``Meeting`` for the meetings ``acting_user_id`` may read.

    AND this onto a query already scoped by ``Meeting.workspace_id``. The two
    membership/share subqueries carry their own ``workspace_id`` filter so they
    stay inside the workspace boundary even though they are correlated inner
    selects the scope guard does not inspect.
    """
    if acting_user_id is None:
        # Fail-closed: a caller we cannot attribute to a user sees only the
        # meetings the whole workspace can already see.
        return Meeting.visibility == "workspace"

    my_group_ids = select(MeetingGroupMember.group_id).where(
        MeetingGroupMember.workspace_id == workspace_id,
        MeetingGroupMember.user_id == acting_user_id,
    )
    shared_meeting_ids = select(MeetingShare.meeting_id).where(
        MeetingShare.workspace_id == workspace_id,
        MeetingShare.group_id.in_(my_group_ids),
    )
    return or_(
        Meeting.visibility == "workspace",  # whole-workspace
        Meeting.uploaded_by_user_id == acting_user_id,  # owner
        Meeting.id.in_(shared_meeting_ids),  # shared to a group I'm in
    )
