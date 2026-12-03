"""app/api/mcp_read.py — read-only meeting surface for MCP + external tools (NUM-1066).

A tightly-scoped, **read-only** REST surface exposing a workspace's sovereign
meeting transcripts and summaries, for a caller holding a ``numi_ro_`` API token
(see :mod:`app.api.mcp_deps`). This is the surface the Numi MCP server wraps so
Ruben can "analyze meetings in Claude" (NUM-1057 P1, plan §8), and the same
surface a plain curl hits for QA.

Scope discipline:
- Every route is a GET. There is no write path on this router; the guarding
  dependency mints only a ``mcp_readonly`` Principal.
- Every query is filtered by ``principal.workspace_id`` — a token can only ever
  see its own workspace's meetings.
- On top of that workspace filter, every query ANDs the per-recording ACL clause
  (:func:`app.services.meeting_acl.visible_meetings_clause`) for the token
  *creator* (``principal.acl_user_id``): owner + group-shared + workspace-visible
  (NUM-1362, NUM-1290 C4). A legacy token with no recorded creator sees only
  workspace-visible meetings — it can never read someone's private recording.
- Mounted under ``/mcp/v1`` so it is a stable, separately-versioned contract
  distinct from the JWT-authed webapp ``/meetings`` surface.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.mcp_deps import mcp_principal
from app.core.database import get_db
from app.core.principal import Principal
from app.models.meeting import Meeting
from app.services import meeting_doer
from app.services import speaker_names as speaker_names_svc
from app.services.meeting_acl import visible_meetings_clause

router = APIRouter(prefix="/mcp/v1", tags=["mcp-read"])


class MeetingListItem(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    created_at: str | None
    has_summary: bool


class TranscriptSegment(BaseModel):
    start: float | None = None
    end: float | None = None
    speaker: str | None = None
    text: str | None = None


class TranscriptResponse(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    # NUM-1193: true when speaker separation fell open and every segment was
    # labelled "Speaker 1" — an integration must not read the transcript as a
    # genuine one-speaker meeting.
    diarization_degraded: bool = False
    segments: list[dict]


class SummaryResponse(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    summary: str | None
    key_topics: list
    action_items: list
    decisions: list


class MeetingDetail(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    created_at: str | None
    # NUM-1193: see TranscriptResponse.
    diarization_degraded: bool = False
    segments: list | None
    summary: dict | None
    # NUM-1443: first-class Doer objects, so an MCP client (Claude) can query a
    # meeting's action items + decisions as structured data rather than parsing
    # them out of the summary prose. ACL-inherited from the meeting (already
    # gated by `_load_meeting`). Empty until DOER_EXTRACTION_ENABLED is on.
    action_items: list = []
    decisions: list = []


def _load_meeting(meeting_id: uuid.UUID, principal: Principal, db: Session) -> Meeting:
    meeting = (
        db.query(Meeting)
        .filter(
            Meeting.id == meeting_id,
            Meeting.workspace_id == principal.workspace_id,
            visible_meetings_clause(principal.workspace_id, principal.acl_user_id),
        )
        .first()
    )
    if meeting is None:
        # 404 (not 403) whether the meeting is in another workspace, doesn't
        # exist, or the caller simply isn't allowed to see it — a token must not
        # be able to probe the existence of a private meeting it can't read.
        raise HTTPException(status_code=404, detail="Meeting not found")
    return meeting


@router.get("/meetings", response_model=list[MeetingListItem])
def list_meetings(
    principal: Annotated[Principal, Depends(mcp_principal)],
    db: Session = Depends(get_db),
):
    """List the meetings the token creator may read, newest first (index rows only)."""
    rows = (
        db.query(Meeting)
        .filter(
            Meeting.workspace_id == principal.workspace_id,
            visible_meetings_clause(principal.workspace_id, principal.acl_user_id),
        )
        .order_by(Meeting.created_at.desc())
        .all()
    )
    return [
        MeetingListItem(
            meeting_id=str(m.id),
            title=m.title,
            status=m.status,
            language=m.language_detected,
            created_at=m.created_at.isoformat() if m.created_at else None,
            has_summary=bool(m.summary),
        )
        for m in rows
    ]


@router.get("/meetings/{meeting_id}", response_model=MeetingDetail)
def get_meeting(
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(mcp_principal)],
    db: Session = Depends(get_db),
):
    """Full meeting: diarized transcript + grounded summary in one payload."""
    m = _load_meeting(meeting_id, principal, db)
    # NUM-1443: Doer objects inherit the meeting's ACL (already gated above).
    doer = meeting_doer.list_for_meeting(
        db,
        workspace_id=m.workspace_id,
        meeting_id=m.id,
        speaker_names=m.speaker_names,
    )
    return MeetingDetail(
        meeting_id=str(m.id),
        title=m.title,
        status=m.status,
        language=m.language_detected,
        created_at=m.created_at.isoformat() if m.created_at else None,
        diarization_degraded=bool(m.diarization_degraded),
        # NUM-1275: apply the manual speaker-name overlay so read-only
        # integrations see "Ruben" where the user named "Speaker 1".
        segments=speaker_names_svc.apply_to_segments(m.segments, m.speaker_names),
        summary=speaker_names_svc.apply_to_summary(m.summary, m.speaker_names),
        action_items=doer["action_items"],
        decisions=doer["decisions"],
    )


@router.get("/meetings/{meeting_id}/transcript", response_model=TranscriptResponse)
def get_meeting_transcript(
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(mcp_principal)],
    db: Session = Depends(get_db),
):
    """Just the diarized transcript: neutral-speaker segments with timings."""
    m = _load_meeting(meeting_id, principal, db)
    return TranscriptResponse(
        meeting_id=str(m.id),
        title=m.title,
        status=m.status,
        language=m.language_detected,
        diarization_degraded=bool(m.diarization_degraded),
        # NUM-1275: overlay manual speaker names onto the neutral labels.
        segments=speaker_names_svc.apply_to_segments(m.segments or [], m.speaker_names),
    )


@router.get("/meetings/{meeting_id}/summary", response_model=SummaryResponse)
def get_meeting_summary(
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(mcp_principal)],
    db: Session = Depends(get_db),
):
    """Just the grounded summary: prose + key topics + action-items + decisions."""
    m = _load_meeting(meeting_id, principal, db)
    # NUM-1275: overlay manual speaker names (owner_speaker + prose mentions).
    summary = speaker_names_svc.apply_to_summary(m.summary or {}, m.speaker_names) or {}
    return SummaryResponse(
        meeting_id=str(m.id),
        title=m.title,
        status=m.status,
        language=m.language_detected,
        summary=summary.get("summary"),
        key_topics=summary.get("key_topics") or [],
        action_items=summary.get("action_items") or [],
        decisions=summary.get("decisions") or [],
    )
