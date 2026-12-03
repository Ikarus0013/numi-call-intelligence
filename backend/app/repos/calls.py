"""Workspace-scoped Call repo helpers."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.models.call import Call
from app.models.user import User


def list_calls(
    workspace_id: uuid.UUID,
    db: Session,
    *,
    rep_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[tuple[Call, User | None]], int]:
    """Return (rows, total) for this workspace, optionally filtered by rep/status."""
    query = (
        db.query(Call, User)
        .join(User, Call.rep_id == User.id, isouter=True)
        .filter(Call.workspace_id == workspace_id)
    )
    if rep_id is not None:
        query = query.filter(Call.rep_id == rep_id)
    if status is not None:
        query = query.filter(Call.status == status)

    total = query.count()
    rows = query.order_by(Call.created_at.desc()).offset(offset).limit(limit).all()
    return list(rows), total


def get_call(
    workspace_id: uuid.UUID, call_id: uuid.UUID, db: Session
) -> Call | None:
    return (
        db.query(Call)
        .filter(Call.workspace_id == workspace_id, Call.id == call_id)
        .first()
    )


def calls_in_window(
    workspace_id: uuid.UUID,
    db: Session,
    *,
    since,
    status: str | None = None,
) -> list[Call]:
    """Return calls in this workspace with ``call_date >= since``."""
    query = db.query(Call).filter(
        Call.workspace_id == workspace_id,
        Call.call_date >= since,
    )
    if status is not None:
        query = query.filter(Call.status == status)
    return list(query.all())
