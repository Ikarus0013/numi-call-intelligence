"""Admin-facing audit log API (NUM-404).

Manager-only, always scoped to the caller's active workspace. A manager can
read their own workspace's audit trail and run an on-demand chain integrity
check (the same logic the daily verifier cron will call).
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.repos import audit as audit_repo
from app.services import audit as audit_service

router = APIRouter(prefix="/audit", tags=["audit"])


def _require_manager(principal: Principal) -> None:
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Manager access required"
        )


def _parse_dt(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field} must be a valid ISO 8601 timestamp",
        )


@router.get("/events")
def list_audit_events(
    principal: Annotated[Principal, Depends(get_principal)],
    action_type: str | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    start: str | None = None,
    end: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    _require_manager(principal)
    limit = max(1, min(limit, 200))
    offset = max(0, offset)

    rows, total = audit_repo.query_events(
        principal.workspace_id,
        db,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        actor_user_id=actor_user_id,
        start=_parse_dt(start, "start"),
        end=_parse_dt(end, "end"),
        limit=limit,
        offset=offset,
    )

    return {
        "events": [
            {
                "id": str(r.id),
                "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None,
                "actor_type": r.actor_type,
                "action_type": r.action_type,
                "target_type": r.target_type,
                "target_id": str(r.target_id) if r.target_id else None,
                "ip": str(r.ip) if r.ip else None,
                "user_agent": r.user_agent,
                "request_id": str(r.request_id) if r.request_id else None,
                "metadata": r.audit_metadata,
                "redacted_at": r.redacted_at.isoformat() if r.redacted_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/verify")
def verify_audit_chain(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)
    result = audit_service.verify_chain(db, principal.workspace_id)
    return {
        "workspace_id": str(result.workspace_id),
        "ok": result.ok,
        "checked": result.checked,
        "first_broken_id": str(result.first_broken_id) if result.first_broken_id else None,
        "broken_reason": result.broken_reason,
    }
