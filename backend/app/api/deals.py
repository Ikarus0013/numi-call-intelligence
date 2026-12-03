"""NUM-857: deals + deal memory (L6 cross-call layer).

Deals group calls into one opportunity. The memory artifacts
(claim ledger, contradictions, what-changed, promise ledger) are rebuilt
automatically when a member call finishes analysis; attaching or
detaching a call rebuilds immediately. The prep brief is rendered from
the persisted ledger at read time — no LLM, no ungrounded generation.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.call import Call
from app.models.deal import Deal
from app.repos import deals as deals_repo
from app.services.coaching_v2.deal_memory import (
    build_prep_brief,
    render_prep_brief_markdown,
)

router = APIRouter()


class DealCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    crm_deal_id: str | None = None


def _deal_payload(deal: Deal, call_count: int) -> dict:
    return {
        "id": str(deal.id),
        "name": deal.name,
        "crm_deal_id": deal.crm_deal_id,
        "call_count": call_count,
        "created_at": deal.created_at.isoformat() if deal.created_at else None,
    }


def _get_deal_or_404(principal: Principal, deal_id: uuid.UUID, db: Session) -> Deal:
    deal = deals_repo.get_deal(principal.workspace_id, deal_id, db)
    if deal is None:
        raise HTTPException(status_code=404, detail="Deal not found")
    return deal


@router.post("/deals", status_code=201)
def create_deal(
    body: DealCreate,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    deal = Deal(
        workspace_id=principal.workspace_id,
        name=body.name,
        crm_deal_id=body.crm_deal_id,
    )
    db.add(deal)
    db.commit()
    db.refresh(deal)
    return _deal_payload(deal, call_count=0)


@router.get("/deals")
def list_deals(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    deals = (
        db.query(Deal)
        .filter(Deal.workspace_id == principal.workspace_id)
        .order_by(Deal.created_at.desc())
        .all()
    )
    counts = dict(
        db.query(Call.deal_id, func.count(Call.id))
        .filter(
            Call.workspace_id == principal.workspace_id,
            Call.deal_id.isnot(None),
        )
        .group_by(Call.deal_id)
        .all()
    )
    return {"deals": [_deal_payload(d, counts.get(d.id, 0)) for d in deals]}


@router.post("/deals/{deal_id}/calls/{call_id}", status_code=204)
def attach_call(
    deal_id: uuid.UUID,
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _get_deal_or_404(principal, deal_id, db)
    call = (
        db.query(Call)
        .filter(Call.workspace_id == principal.workspace_id, Call.id == call_id)
        .first()
    )
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")
    call.deal_id = deal_id
    deals_repo.rebuild_deal_memory(principal.workspace_id, deal_id, db)
    db.commit()


@router.delete("/deals/{deal_id}/calls/{call_id}", status_code=204)
def detach_call(
    deal_id: uuid.UUID,
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _get_deal_or_404(principal, deal_id, db)
    call = (
        db.query(Call)
        .filter(
            Call.workspace_id == principal.workspace_id,
            Call.id == call_id,
            Call.deal_id == deal_id,
        )
        .first()
    )
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found on this deal")
    call.deal_id = None
    deals_repo.rebuild_deal_memory(principal.workspace_id, deal_id, db)
    db.commit()


@router.get("/deals/{deal_id}/memory")
def get_deal_memory(
    deal_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _get_deal_or_404(principal, deal_id, db)
    row = deals_repo.get_memory(principal.workspace_id, deal_id, db)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="No deal memory yet — the deal has no analyzed calls",
        )
    payload = deals_repo.memory_to_dict(row)
    payload["updated_at"] = row.updated_at.isoformat() if row.updated_at else None
    return payload


@router.get("/deals/{deal_id}/prep-brief")
def get_prep_brief(
    deal_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _get_deal_or_404(principal, deal_id, db)
    row = deals_repo.get_memory(principal.workspace_id, deal_id, db)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="No deal memory yet — the deal has no analyzed calls",
        )
    brief = build_prep_brief(deals_repo.memory_to_dict(row))
    return {"brief": brief, "markdown": render_prep_brief_markdown(brief)}
