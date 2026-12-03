"""app/api/quota.py — free-tier quota status route (NUM-670).

``GET /quota`` returns the current quota block so the dashboard
gauge can render before any 402 is hit. Read-only and never 402s;
enforcement lives on the write paths (POST /calls/upload, the
HubSpot webhook). See :mod:`app.services.quota` for the gating rule.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import current_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.workspace import Workspace
from app.services.quota import check_workspace_quota, quota_block

router = APIRouter()


@router.get("/quota")
def get_quota(
    principal: Annotated[Principal, Depends(current_principal)],
    db: Session = Depends(get_db),
) -> dict:
    workspace = db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace not found",
        )
    state = check_workspace_quota(workspace)
    return quota_block(state)
