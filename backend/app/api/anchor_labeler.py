"""Internal anchor-labeler API (NUM-341, Phase 4a).

Backs the `/internal/anchor-labeler` UI: list candidate calls, pull the
transcript + event timeline + rubric for one call, save a label.

Manager-only. Labels write to `app/services/coaching_v2/anchors/_data/` —
those files are the rater's source of in-context calibration examples and
are committed to the repo.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.user import User
from app.models.transcript import Transcript
from app.services.coaching_v2.anchors import (
    LABEL_TIERS,
    Anchor,
    load_anchors,
    save_anchor,
)
from app.services.coaching_v2.rubrics import select_rubric

router = APIRouter(prefix="/anchor-labeler", tags=["anchor-labeler"])


class AnchorAssessmentIn(BaseModel):
    item_id: str
    assessment: str = Field(pattern="^(yes|no|partial|n/a)$")
    cited_event_ids: list[str] = Field(default_factory=list)
    rationale: str = ""


class AnchorSaveRequest(BaseModel):
    call_type: str
    label_tier: str
    expected_score: int = Field(ge=0, le=100)
    expected_assessments: list[AnchorAssessmentIn]
    notes: str = ""


def _existing_anchor_ids() -> set[str]:
    return {a.call_id for a in load_anchors()}


def _manager_principal(
    principal: Annotated[Principal, Depends(get_principal)],
) -> Principal:
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Manager access required"
        )
    return principal


@router.get("/candidates")
def list_candidates(
    principal: Annotated[Principal, Depends(_manager_principal)],
    db: Session = Depends(get_db),
):
    """Calls that can be labeled as anchors.

    A candidate is any call that has both a transcript and (preferably) a
    coaching_results row with an event_timeline — the rater needs the
    timeline to verify cited_event_ids. We list every call with a
    transcript and flag whether each has a timeline + whether it already
    has an anchor on disk, so the UI can prioritise.
    """
    ws = principal.workspace_id
    rows = (
        db.query(Call, Transcript, CoachingResult)
        .join(Transcript, Transcript.call_id == Call.id)
        .outerjoin(CoachingResult, CoachingResult.call_id == Call.id)
        .filter(
            Call.workspace_id == ws,
            Transcript.workspace_id == ws,
            # Coaching is outer-joined; the IS NULL arm keeps calls without
            # a coaching row while still satisfying the scope guard.
            or_(CoachingResult.workspace_id == ws, CoachingResult.id.is_(None)),
        )
        .order_by(Call.created_at.desc())
        .all()
    )
    labeled = _existing_anchor_ids()
    candidates: list[dict[str, Any]] = []
    for call, transcript, coaching in rows:
        has_timeline = bool(coaching and coaching.event_timeline)
        candidates.append(
            {
                "call_id": str(call.id),
                "call_type": call.call_type,
                "duration_seconds": call.duration_seconds,
                "call_date": call.call_date.isoformat() if call.call_date else None,
                "transcript_chars": len(transcript.full_text or ""),
                "has_event_timeline": has_timeline,
                "labeled": str(call.id) in labeled,
            }
        )
    return candidates


@router.get("/calls/{call_id}")
def get_call_for_labeling(
    call_id: str,
    principal: Annotated[Principal, Depends(_manager_principal)],
    db: Session = Depends(get_db),
):
    """Everything the UI needs to label one call.

    Bundles transcript, event timeline, the resolved rubric for the call's
    type, and the existing anchor (if any) so the UI can pre-fill the
    checklist. Returning the rubric server-side keeps the UI from having
    to mirror the Python rubric definitions in TypeScript.
    """
    try:
        call_uuid = uuid.UUID(call_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid call_id") from exc

    ws = principal.workspace_id
    call = (
        db.query(Call)
        .filter(Call.workspace_id == ws, Call.id == call_uuid)
        .first()
    )
    if call is None:
        raise HTTPException(status_code=404, detail="call not found")

    transcript = (
        db.query(Transcript)
        .filter(Transcript.workspace_id == ws, Transcript.call_id == call_uuid)
        .first()
    )
    if transcript is None:
        raise HTTPException(
            status_code=404, detail="call has no transcript yet; cannot label"
        )

    coaching = (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == ws,
            CoachingResult.call_id == call_uuid,
        )
        .first()
    )

    items = select_rubric(None, call.call_type)
    rubric_items = [
        {
            "id": it.id,
            "description": it.description,
            "dimension": it.dimension,
            "weight": it.weight,
        }
        for it in items
    ]

    existing = next(
        (a for a in load_anchors() if a.call_id == str(call_uuid)),
        None,
    )

    return {
        "call_id": str(call_uuid),
        "call_type": call.call_type,
        "duration_seconds": call.duration_seconds,
        "transcript": {
            "language": transcript.language,
            "full_text": transcript.full_text,
            "segments": transcript.segments,
        },
        "event_timeline": coaching.event_timeline if coaching else None,
        "rubric_items": rubric_items,
        "existing_anchor": existing.to_dict() if existing else None,
        "label_tiers": list(LABEL_TIERS),
    }


@router.put("/calls/{call_id}")
def save_label(
    call_id: str,
    body: AnchorSaveRequest,
    principal: Annotated[Principal, Depends(_manager_principal)],
    db: Session = Depends(get_db),
):
    """Persist a label as a JSON file on disk and return the saved anchor.

    We snapshot the event timeline at save time so the cited_event_ids
    stay valid even if the extractor is re-run on this call later and the
    timeline changes.
    """
    if body.label_tier not in LABEL_TIERS:
        raise HTTPException(
            status_code=400,
            detail=f"label_tier must be one of {list(LABEL_TIERS)}",
        )

    try:
        call_uuid = uuid.UUID(call_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid call_id") from exc

    ws = principal.workspace_id
    call = (
        db.query(Call)
        .filter(Call.workspace_id == ws, Call.id == call_uuid)
        .first()
    )
    if call is None:
        raise HTTPException(status_code=404, detail="call not found")

    coaching = (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == ws,
            CoachingResult.call_id == call_uuid,
        )
        .first()
    )
    timeline: dict[str, Any] = (coaching.event_timeline if coaching else None) or {}
    if not timeline:
        raise HTTPException(
            status_code=409,
            detail=(
                "Call has no event_timeline yet — run the coaching pipeline "
                "first so cited_event_ids resolve."
            ),
        )

    # Validate each cited_event_id exists in the timeline. Anchors with
    # dangling citations are worse than no anchors at all: they teach the
    # rater that invented citations are acceptable.
    valid_ids = {
        str(ev.get("event_id"))
        for ev in (timeline.get("flat") or [])
        if ev.get("event_id")
    }
    valid_items = {it.id for it in select_rubric(None, call.call_type)}
    for entry in body.expected_assessments:
        if entry.item_id not in valid_items:
            raise HTTPException(
                status_code=400,
                detail=f"unknown rubric item_id {entry.item_id!r} for call_type {call.call_type}",
            )
        for ev_id in entry.cited_event_ids:
            if ev_id not in valid_ids:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"cited_event_id {ev_id!r} on item {entry.item_id!r} "
                        "is not in the call's event timeline"
                    ),
                )
        if entry.assessment in ("yes", "partial") and not entry.cited_event_ids:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"item {entry.item_id!r} marked {entry.assessment!r} but has "
                    "no cited_event_ids — yes/partial require at least one citation"
                ),
            )

    labeler_user = db.query(User).filter(User.id == principal.user_id).first()
    anchor = Anchor(
        call_id=str(call_uuid),
        call_type=body.call_type,
        label_tier=body.label_tier,
        expected_score=body.expected_score,
        expected_assessments=tuple(a.model_dump() for a in body.expected_assessments),
        event_timeline_snapshot=timeline,
        labeler=(labeler_user.email if labeler_user and labeler_user.email else str(principal.user_id)),
        labeled_at=dt.date.today().isoformat(),
        notes=body.notes,
    )
    path = save_anchor(anchor)
    return {
        "ok": True,
        "anchor_path": str(path),
        "anchor": anchor.to_dict(),
    }


@router.get("/anchors")
def list_anchors(_: Annotated[Principal, Depends(_manager_principal)]):
    """Surface the committed anchor library to the labeler UI."""
    return [a.to_dict() for a in load_anchors(force_reload=True)]
