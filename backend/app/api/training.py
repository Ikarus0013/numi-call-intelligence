import io
import logging
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, status
from minio import Minio
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.config import settings
from app.core.database import get_db
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.user import User
from app.models.transcript import Transcript

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/training")

_ALLOWED_EXTENSIONS = {"mp3", "mp4", "m4a", "wav", "webm"}
_MAX_BYTES = 500 * 1024 * 1024


def _require_manager(principal: Principal) -> None:
    if principal.role != "manager":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Manager access required")


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


@router.get("")
def list_training_calls(
    principal: Annotated[Principal, Depends(get_principal)],
    category: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    # Reps can read the training library to study and start practice sessions;
    # only uploading remains manager-gated (see upload_training_call).
    query = db.query(Call).filter(
        Call.workspace_id == principal.workspace_id,
        Call.is_training_call == True,  # noqa: E712
    )

    if category:
        query = query.filter(Call.training_category == category)

    total = query.count()
    rows = query.order_by(Call.created_at.desc()).offset(offset).limit(limit).all()

    coaching_call_ids = [c.id for c in rows]
    coaching_by_call: dict[uuid.UUID, CoachingResult] = {}
    if coaching_call_ids:
        coaching_rows = (
            db.query(CoachingResult)
            .filter(
                CoachingResult.workspace_id == principal.workspace_id,
                CoachingResult.call_id.in_(coaching_call_ids),
            )
            .all()
        )
        for row in coaching_rows:
            coaching_by_call[row.call_id] = row

    uploader_ids = {c.uploaded_by_rep_id for c in rows if c.uploaded_by_rep_id}
    uploaders: dict[uuid.UUID, User] = {}
    if uploader_ids:
        for rep in db.query(User).filter(User.id.in_(uploader_ids)).all():
            uploaders[rep.id] = rep

    calls = []
    for call in rows:
        coaching = coaching_by_call.get(call.id)
        uploader = uploaders.get(call.uploaded_by_rep_id) if call.uploaded_by_rep_id else None
        calls.append({
            "call_id": str(call.id),
            "training_title": call.training_title,
            "training_category": call.training_category,
            "uploaded_by": uploader.name if uploader else None,
            "call_date": call.call_date.isoformat() if call.call_date else None,
            "duration_seconds": call.duration_seconds,
            "prospect_type": call.prospect_type,
            "call_type": call.call_type,
            "status": call.status,
            "score": coaching.overall_score if coaching else None,
        })

    return {"calls": calls, "total": total}


@router.get("/{call_id}")
def get_training_call(
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    call = (
        db.query(Call)
        .filter(
            Call.workspace_id == principal.workspace_id,
            Call.id == call_id,
            Call.is_training_call == True,  # noqa: E712
        )
        .first()
    )
    if call is None:
        raise HTTPException(status_code=404, detail="Training call not found")

    transcript = (
        db.query(Transcript)
        .filter(
            Transcript.workspace_id == principal.workspace_id,
            Transcript.call_id == call_id,
        )
        .first()
    )
    coaching = (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == principal.workspace_id,
            CoachingResult.call_id == call_id,
        )
        .first()
    )

    return {
        "call_id": str(call.id),
        "training_title": call.training_title,
        "training_category": call.training_category,
        "call_date": call.call_date.isoformat() if call.call_date else None,
        "duration_seconds": call.duration_seconds,
        "prospect_type": call.prospect_type,
        "call_type": call.call_type,
        "status": call.status,
        "transcript": {
            "full_text": transcript.full_text,
            "segments": transcript.segments,
            "language": transcript.language,
        } if transcript else None,
        "coaching": {
            "overall_score": coaching.overall_score,
            "summary": coaching.summary,
            "strengths": coaching.strengths,
            "improvements": coaching.improvements,
            "objection_handling_score": coaching.objection_handling_score,
            "discovery_score": coaching.discovery_score,
            "issue_tags": coaching.issue_tags,
        } if coaching else None,
    }


@router.post("/{call_id}/practice-session", status_code=201)
def create_practice_from_training(
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    from app.services.practice import create_session_from_training_call

    try:
        session_id = create_session_from_training_call(
            principal.workspace_id, call_id, principal.user_id, db
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    return {"session_id": str(session_id)}


@router.post("/upload", status_code=202)
async def upload_training_call(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile,
    principal: Annotated[Principal, Depends(get_principal)],
    training_title: str | None = None,
    training_category: str | None = None,
    prospect_type: str | None = None,
    call_type: str | None = None,
    call_date: str | None = None,
    duration_seconds: int | None = None,
    db: Session = Depends(get_db),
):
    _require_manager(principal)

    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > _MAX_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File exceeds 500 MB limit")

    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported file type '.{ext}'. Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}",
        )

    audio_data = await file.read()
    if len(audio_data) > _MAX_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File exceeds 500 MB limit")

    parsed_call_date: datetime | None = None
    if call_date:
        try:
            parsed_call_date = datetime.fromisoformat(call_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="call_date must be a valid ISO 8601 timestamp")

    _allowed_call_types = {"cold_call", "discovery", "demo", "follow_up", "closing", "other"}
    if call_type and call_type not in _allowed_call_types:
        call_type = None

    call_id = uuid.uuid4()
    object_key = f"{call_id}.{ext}"

    minio = _get_minio()
    if not minio.bucket_exists("call-recordings"):
        minio.make_bucket("call-recordings")
    minio.put_object(
        "call-recordings",
        object_key,
        io.BytesIO(audio_data),
        length=len(audio_data),
        content_type=file.content_type or "application/octet-stream",
    )

    call = Call(
        id=call_id,
        workspace_id=principal.workspace_id,
        rep_id=None,
        uploaded_by_rep_id=principal.user_id,
        source="manual_upload",
        recording_url=object_key,
        prospect_type=prospect_type,
        call_type=call_type,
        call_date=parsed_call_date,
        duration_seconds=duration_seconds,
        status="transcribing",
        is_training_call=True,
        training_title=training_title,
        training_category=training_category,
    )
    db.add(call)
    db.commit()

    from app.services.transcription import transcribe_call

    background_tasks.add_task(transcribe_call, call_id)

    return {"call_id": str(call_id), "status": "transcribing"}
