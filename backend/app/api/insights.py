import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/insights", tags=["insights"])


class InsightsQueryRequest(BaseModel):
    question: str
    top_k: int = 10


class SourceCall(BaseModel):
    call_id: str
    rep_name: str
    date: str
    excerpt: str


class InsightsQueryResponse(BaseModel):
    answer: str
    source_calls: list[SourceCall]


@router.post("/query", response_model=InsightsQueryResponse)
def query_insights(
    body: InsightsQueryRequest,
    current_user: Annotated[User, Depends(get_current_user)] = None,
):
    from app.services.insights import query_insights as _query

    if not body.question.strip():
        raise HTTPException(status_code=422, detail="question must not be empty")

    rep_id: uuid.UUID | None = current_user.id if current_user.role == "rep" else None

    result = _query(
        question=body.question,
        top_k=max(1, min(body.top_k, 50)),
        rep_id=rep_id,
    )
    return result
