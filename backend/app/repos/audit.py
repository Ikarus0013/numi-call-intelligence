"""Workspace-scoped read helpers for the audit log (NUM-404)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.audit_event import AuditEvent


def query_events(
    workspace_id: uuid.UUID,
    db: Session,
    *,
    action_type: str | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[AuditEvent], int]:
    """Return (rows, total) of audit events for this workspace, newest first."""
    query = db.query(AuditEvent).filter(AuditEvent.workspace_id == workspace_id)
    if action_type is not None:
        query = query.filter(AuditEvent.action_type == action_type)
    if target_type is not None:
        query = query.filter(AuditEvent.target_type == target_type)
    if target_id is not None:
        query = query.filter(AuditEvent.target_id == target_id)
    if actor_user_id is not None:
        query = query.filter(AuditEvent.actor_user_id == actor_user_id)
    if start is not None:
        query = query.filter(AuditEvent.created_at >= start)
    if end is not None:
        query = query.filter(AuditEvent.created_at <= end)

    total = query.count()
    rows = (
        query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return list(rows), total
