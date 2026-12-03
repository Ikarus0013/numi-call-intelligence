import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.practice_session import PracticeSession
from app.services.practice import evaluate_practice_session, get_prospect_reply

router = APIRouter(prefix="/practice")


class PersonaIn(BaseModel):
    industry: str
    role: str
    company_size: str
    pain_points: str
    difficulty: str


class StartSessionIn(BaseModel):
    persona: PersonaIn


class MessageIn(BaseModel):
    content: str


def _require_rep(principal: Principal) -> None:
    if principal.role != "rep":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User access required")


def _get_owned_session(
    session_id: uuid.UUID, principal: Principal, db: Session
) -> PracticeSession:
    session = (
        db.query(PracticeSession)
        .filter(
            PracticeSession.workspace_id == principal.workspace_id,
            PracticeSession.id == session_id,
        )
        .first()
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.rep_id != principal.user_id:
        raise HTTPException(status_code=403, detail="Access denied")
    return session


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
def create_session(
    body: StartSessionIn,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_rep(principal)
    session = PracticeSession(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        rep_id=principal.user_id,
        persona=body.persona.model_dump(),
        messages=[],
        status="active",
    )
    db.add(session)
    db.commit()
    return {"session_id": str(session.id)}


@router.get("/sessions")
def list_sessions(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_rep(principal)
    rows = (
        db.query(PracticeSession)
        .filter(
            PracticeSession.workspace_id == principal.workspace_id,
            PracticeSession.rep_id == principal.user_id,
        )
        .order_by(PracticeSession.created_at.desc())
        .all()
    )
    return {
        "sessions": [
            {
                "id": str(s.id),
                "persona_role": s.persona.get("role"),
                "persona_industry": s.persona.get("industry"),
                "difficulty": s.persona.get("difficulty"),
                "status": s.status,
                "overall_score": s.coaching.get("overall_score") if s.coaching else None,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in rows
        ]
    }


@router.get("/sessions/{session_id}")
def get_session(
    session_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    session = _get_owned_session(session_id, principal, db)
    return {
        "id": str(session.id),
        "persona": session.persona,
        "messages": session.messages,
        "status": session.status,
        "coaching": session.coaching,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "completed_at": session.completed_at.isoformat() if session.completed_at else None,
    }


@router.post("/sessions/{session_id}/message")
async def send_message(
    session_id: uuid.UUID,
    body: MessageIn,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    session = _get_owned_session(session_id, principal, db)
    if session.status != "active":
        raise HTTPException(status_code=400, detail="Session is not active")

    ts = datetime.now(tz=timezone.utc).isoformat()
    messages = list(session.messages)
    messages.append({"role": "rep", "content": body.content, "ts": ts})

    prospect_reply = await get_prospect_reply(session.persona, messages)

    prospect_ts = datetime.now(tz=timezone.utc).isoformat()
    messages.append({"role": "prospect", "content": prospect_reply, "ts": prospect_ts})

    session.messages = messages
    db.commit()

    return {"prospect_reply": prospect_reply, "messages": messages}


@router.post("/sessions/{session_id}/complete")
async def complete_session(
    session_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    session = _get_owned_session(session_id, principal, db)
    if session.status != "active":
        raise HTTPException(status_code=400, detail="Session already completed")

    coaching = await evaluate_practice_session(session.persona, session.messages)

    session.coaching = coaching
    session.status = "completed"
    session.completed_at = datetime.now(tz=timezone.utc)
    db.commit()

    return {"coaching": coaching}
