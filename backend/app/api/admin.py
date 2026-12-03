import uuid
from typing import Annotated

import bcrypt as _bcrypt
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.call import Call
from app.models.user import User
from app.models.workspace import WorkspaceMember

router = APIRouter(prefix="/users", tags=["admin"])


class CreateRepRequest(BaseModel):
    name: str
    email: str
    password: str


class UpdateRepRequest(BaseModel):
    is_active: bool | None = None
    name: str | None = None


def _require_manager(principal: Principal) -> None:
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager access required",
        )


@router.get("")
def list_users(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)

    reps = (
        db.query(User)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .filter(
            WorkspaceMember.workspace_id == principal.workspace_id,
            User.role == "rep",
        )
        .order_by(User.created_at)
        .all()
    )
    rep_ids = [r.id for r in reps]

    call_counts: dict[uuid.UUID, int] = {}
    last_active: dict[uuid.UUID, object] = {}
    if rep_ids:
        for rep_id, count, last_call in (
            db.query(Call.rep_id, func.count(Call.id), func.max(Call.call_date))
            .filter(
                Call.workspace_id == principal.workspace_id,
                Call.rep_id.in_(rep_ids),
            )
            .group_by(Call.rep_id)
            .all()
        ):
            call_counts[rep_id] = count
            last_active[rep_id] = last_call

    return [
        {
            "id": str(r.id),
            "name": r.name,
            "email": r.email,
            "is_active": r.is_active,
            "call_count": call_counts.get(r.id, 0),
            "last_active": last_active[r.id].isoformat() if last_active.get(r.id) else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in reps
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
def create_user(
    body: CreateRepRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)

    if db.query(User).filter(User.email == body.email).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with this email already exists",
        )

    hashed = _bcrypt.hashpw(body.password.encode(), _bcrypt.gensalt()).decode()
    rep = User(
        id=uuid.uuid4(),
        name=body.name,
        email=body.email,
        role="rep",
        password_hash=hashed,
    )
    db.add(rep)
    db.flush()
    db.add(
        WorkspaceMember(
            workspace_id=principal.workspace_id,
            user_id=rep.id,
            role="member",
        )
    )
    db.commit()
    db.refresh(rep)
    return {
        "id": str(rep.id),
        "name": rep.name,
        "email": rep.email,
        "is_active": rep.is_active,
        "call_count": 0,
        "last_active": None,
        "created_at": rep.created_at.isoformat() if rep.created_at else None,
    }


@router.patch("/{rep_id}")
def update_user(
    rep_id: str,
    body: UpdateRepRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)

    try:
        rid = uuid.UUID(rep_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    rep = (
        db.query(User)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .filter(
            WorkspaceMember.workspace_id == principal.workspace_id,
            User.id == rid,
            User.role == "rep",
        )
        .first()
    )
    if not rep:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if body.is_active is not None:
        rep.is_active = body.is_active
    if body.name is not None:
        rep.name = body.name

    db.commit()
    db.refresh(rep)
    return {
        "id": str(rep.id),
        "name": rep.name,
        "email": rep.email,
        "is_active": rep.is_active,
    }
