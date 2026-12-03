"""Chat HTTP surface (NUM-1369), mounted only when ``CHAT_ENABLED=true``.

Conversation CRUD + a Server-Sent-Events message endpoint, workspace- and
user-scoped: a conversation is private to the member who created it. This slice
is retrieval-independent — the SSE answer path streams an honest
``grounded:false`` refusal (``app.services.chat_retrieval``) until NUM-1366
wires bge-m3 retrieval + EU-box generation. Never mock data, never a US call.

SSE framing (the NUM-1366 contract):
    event: token   data: {"delta": "..."}         (0..N, the streamed answer)
    event: done    data: {"message_id", "sources", "grounded"}   (exactly one)
    event: error   data: {"code", "message"}      (on failure, terminal)

Scope: main.py includes this router only when ``settings.chat_enabled`` is
true, so with the flag off every ``/chat/*`` path 404s (the router is absent).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Iterator

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.conversation import ChatConversation, ChatMessage
from app.models.meeting import Meeting
from app.services.chat_retrieval import answer_from_meetings

router = APIRouter(prefix="/chat", tags=["chat"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class CreateConversationRequest(BaseModel):
    title: str | None = None


class ConversationSummary(BaseModel):
    conversation_id: str
    title: str | None
    created_at: str | None
    updated_at: str | None


class MessageItem(BaseModel):
    message_id: str
    role: str
    content: str
    sources: list | None
    grounded: bool
    created_at: str | None


class ConversationHistory(BaseModel):
    conversation_id: str
    title: str | None
    created_at: str | None
    updated_at: str | None
    messages: list[MessageItem]


class PostMessageRequest(BaseModel):
    content: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _own_conversation_or_404(
    db: Session, principal: Principal, conversation_id: uuid.UUID
) -> ChatConversation:
    """Fetch a conversation scoped to the caller's workspace AND user.

    404 (not 403) when it belongs to another workspace or another member, so a
    conversation id can't be probed across the tenancy boundary.
    """
    conv = (
        db.query(ChatConversation)
        .filter(
            ChatConversation.id == conversation_id,
            ChatConversation.workspace_id == principal.workspace_id,
            ChatConversation.user_id == principal.user_id,
        )
        .first()
    )
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


def _allowed_meeting_ids(db: Session, principal: Principal) -> set[uuid.UUID]:
    """The meetings this caller may ground answers on.

    NUM-1369: the caller's OWN meetings (uploaded by them) in this workspace.
    NUM-1361 group ACL will widen this computation without touching the
    retrieval signature it feeds (``answer_from_meetings``).
    """
    rows = (
        db.query(Meeting.id)
        .filter(
            Meeting.workspace_id == principal.workspace_id,
            Meeting.uploaded_by_user_id == principal.user_id,
        )
        .all()
    )
    return {r[0] for r in rows}


def _sse(event: str, data: dict) -> str:
    """Frame one SSE event per the NUM-1366 contract."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# Conversation CRUD
# ---------------------------------------------------------------------------
@router.post("/conversations", status_code=201)
def create_conversation(
    body: CreateConversationRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Create a new (empty) conversation owned by the caller."""
    conv = ChatConversation(
        workspace_id=principal.workspace_id,
        user_id=principal.user_id,
        title=(body.title or None),
    )
    db.add(conv)
    db.commit()
    return {"conversation_id": str(conv.id)}


@router.get("/conversations", response_model=list[ConversationSummary])
def list_conversations(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """List the caller's own conversations, most-recently-updated first."""
    rows = (
        db.query(ChatConversation)
        .filter(
            ChatConversation.workspace_id == principal.workspace_id,
            ChatConversation.user_id == principal.user_id,
        )
        .order_by(ChatConversation.updated_at.desc())
        .all()
    )
    return [
        ConversationSummary(
            conversation_id=str(c.id),
            title=c.title,
            created_at=c.created_at.isoformat() if c.created_at else None,
            updated_at=c.updated_at.isoformat() if c.updated_at else None,
        )
        for c in rows
    ]


@router.get("/conversations/{conversation_id}", response_model=ConversationHistory)
def get_conversation(
    conversation_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Full history (ordered turns) for one of the caller's own conversations."""
    conv = _own_conversation_or_404(db, principal, conversation_id)
    messages = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.workspace_id == principal.workspace_id,
            ChatMessage.conversation_id == conv.id,
        )
        .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        .all()
    )
    return ConversationHistory(
        conversation_id=str(conv.id),
        title=conv.title,
        created_at=conv.created_at.isoformat() if conv.created_at else None,
        updated_at=conv.updated_at.isoformat() if conv.updated_at else None,
        messages=[
            MessageItem(
                message_id=str(m.id),
                role=m.role,
                content=m.content,
                sources=m.sources,
                grounded=bool(m.grounded),
                created_at=m.created_at.isoformat() if m.created_at else None,
            )
            for m in messages
        ],
    )


# ---------------------------------------------------------------------------
# Message endpoint (SSE)
# ---------------------------------------------------------------------------
@router.post("/conversations/{conversation_id}/messages")
def post_message(
    conversation_id: uuid.UUID,
    body: PostMessageRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Append a user turn and stream the assistant answer over SSE.

    All persistence happens up front (both turns committed before a byte is
    streamed) so the conversation history is consistent even if the client
    disconnects mid-stream, and so the SSE generator never touches the DB
    session after the request scope. Until NUM-1366 retrieval lands, the
    assistant turn is an honest ``grounded:false`` refusal.
    """
    conv = _own_conversation_or_404(db, principal, conversation_id)

    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="content must not be empty")

    # Explicit created_at timestamps: the DB server_default is func.now(), which
    # in Postgres is the TRANSACTION start time — identical for every row in one
    # commit — so it can't order the user turn before the assistant turn it
    # triggers. Stamp them in Python instead, assistant strictly after user, so
    # history always reads back user -> assistant.
    now = datetime.now(timezone.utc)

    # Persist the user turn.
    user_msg = ChatMessage(
        workspace_id=principal.workspace_id,
        conversation_id=conv.id,
        role="user",
        content=content,
        sources=None,
        grounded=False,
        created_at=now,
    )
    db.add(user_msg)

    # Answer path — stub until NUM-1366. The allowed-meeting-id ACL set is
    # plumbed through so the group-ACL work (NUM-1361) is a call-site change.
    result = answer_from_meetings(
        db=db,
        workspace_id=principal.workspace_id,
        user_query=content,
        allowed_meeting_ids=_allowed_meeting_ids(db, principal),
    )
    sources = result.sources_as_dicts()

    assistant_msg = ChatMessage(
        workspace_id=principal.workspace_id,
        conversation_id=conv.id,
        role="assistant",
        content=result.answer,
        sources=sources,
        grounded=result.grounded,
        created_at=now + timedelta(microseconds=1),
    )
    db.add(assistant_msg)
    # Bump recency so the conversation sorts to the top of the index (appending
    # a message doesn't otherwise dirty the conversation row).
    conv.updated_at = now + timedelta(microseconds=1)
    db.commit()

    assistant_message_id = str(assistant_msg.id)
    answer_text = result.answer

    def _stream() -> Iterator[str]:
        try:
            # Stream the answer as whitespace-delimited token deltas so the FE
            # exercises real incremental rendering. Spaces are re-attached to
            # the following token so the reassembled text is exact.
            parts = answer_text.split(" ")
            for i, part in enumerate(parts):
                delta = part if i == len(parts) - 1 else part + " "
                if delta:
                    yield _sse("token", {"delta": delta})
            yield _sse(
                "done",
                {
                    "message_id": assistant_message_id,
                    "sources": sources,
                    "grounded": result.grounded,
                },
            )
        except Exception as exc:  # pragma: no cover - defensive terminal frame
            yield _sse(
                "error",
                {"code": "internal_error", "message": str(exc)},
            )

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable proxy buffering for SSE
        },
    )
