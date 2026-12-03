import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from minio import Minio
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.scope import with_unscoped
from app.models.call import Call
from app.models.user import User
from app.models.workspace import Workspace
from app.repos import calls as calls_repo
from app.repos import coaching as coaching_repo
from app.repos import transcripts as transcripts_repo
from app.services import analytics, audit
from app.services.triage import build_score_context
from app.services.quota import (
    check_workspace_quota,
    quota_402_body,
    record_quota_state_transition,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_ALLOWED_EXTENSIONS = {"mp3", "mp4", "m4a", "wav", "webm"}
_MAX_BYTES = 500 * 1024 * 1024  # 500 MB


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


@router.get("/calls")
def list_calls(
    principal: Annotated[Principal, Depends(get_principal)],
    rep_id: uuid.UUID | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    effective_rep_id = principal.user_id if principal.role == "rep" else rep_id
    rows, total = calls_repo.list_calls(
        principal.workspace_id,
        db,
        rep_id=effective_rep_id,
        status=status,
        limit=limit,
        offset=offset,
    )

    coaching_call_ids = [call.id for call, _ in rows]
    coaching_by_call = coaching_repo.list_by_call_ids(
        principal.workspace_id, coaching_call_ids, db
    )

    calls = []
    for call, rep in rows:
        coaching = coaching_by_call.get(call.id)
        calls.append({
            "call_id": str(call.id),
            "rep_name": rep.name if rep else None,
            "call_date": call.call_date.isoformat() if call.call_date else None,
            "duration_seconds": call.duration_seconds,
            "prospect_type": call.prospect_type,
            "call_type": call.call_type,
            "status": call.status,
            "score": coaching.overall_score if coaching else None,
        })

    return {"calls": calls, "total": total}


@router.get("/calls/{call_id}")
def get_call(
    call_id: uuid.UUID,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    call = calls_repo.get_call(principal.workspace_id, call_id, db)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    if principal.role == "rep" and call.rep_id != principal.user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    # call.read: buffered async write — keeps the read hot path fast, lossy on
    # crash by design (plan §"Write path"). Logged on detail/transcript fetch.
    audit.record_async(
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.CALL_READ,
        audit.Target.CALL,
        target_id=call_id,
    )

    # User is not workspace-scoped (membership-bounded); it's loaded via the
    # Call we already authorized. Transcript IS workspace-scoped (NUM-396), so
    # it goes through the scoped repo with the caller's workspace_id.
    rep = db.query(User).filter(User.id == call.rep_id).first() if call.rep_id else None
    transcript = transcripts_repo.get_by_call_id(principal.workspace_id, call_id, db)
    coaching = coaching_repo.get_by_call_id(principal.workspace_id, call_id, db)

    # NUM-844: V3 L0 trust-gate verdict. NULL block on calls processed
    # before L0 existed. A cannot_assess verdict means the call has no
    # coaching score by design — the UI must render the refusal, not an
    # empty score state.
    trust_gates = None
    if call.scorability_verdict:
        trust_gates = {
            "classified_call_type": call.classified_call_type,
            "call_type_confidence": call.call_type_confidence,
            "scorability_verdict": call.scorability_verdict,
            "scorability_reason": call.scorability_reason,
        }
        # NUM-862 (D6): the gate-input dict persisted at analysis time.
        # Key omitted (not null-valued) on pre-migration rows.
        if call.trust_gate_metadata is not None:
            trust_gates["metadata"] = call.trust_gate_metadata

    response = {
        "call_id": str(call.id),
        "rep_id": str(call.rep_id) if call.rep_id else None,
        "rep_name": rep.name if rep else None,
        "source": call.source,
        "call_date": call.call_date.isoformat() if call.call_date else None,
        "duration_seconds": call.duration_seconds,
        "prospect_type": call.prospect_type,
        "call_type": call.call_type,
        "status": call.status,
        "trust_gates": trust_gates,
        "transcript": {
            "full_text": transcript.full_text,
            "segments": transcript.segments,
            "language": transcript.language,
            # NUM-862 (D1): ASR/language confidence for the trust strip.
            # NULL on pre-NUM-845 rows; the UI omits marks when null.
            "asr_mean_confidence": transcript.asr_mean_confidence,
            "language_confidence": transcript.language_confidence,
        } if transcript else None,
        "coaching": {
            "overall_score": coaching.overall_score,
            "summary": coaching.summary,
            "strengths": coaching.strengths,
            "improvements": coaching.improvements,
            "objection_handling_score": coaching.objection_handling_score,
            "discovery_score": coaching.discovery_score,
            "issue_tags": coaching.issue_tags,
            "follow_up_email": {
                "subject": coaching.follow_up_email_subject,
                "body": coaching.follow_up_email_body,
            } if coaching.follow_up_email_subject else None,
            # NUM-337: deterministic v2 metrics. Populated whenever v2
            # (shadow or primary) has run; surfaced as-is.
            "metrics": coaching.metrics,
            # NUM-850: per-criterion score audit ledger — feeds the UI
            # audit-trail expander (evidence, rubric line, critic verdict
            # per score). Null until the tribunal has run for this call.
            "score_audit_ledger": coaching.score_audit_ledger,
            "pipeline_version": coaching.pipeline_version,
        } if coaching else None,
    }

    # NUM-862 (D1): v3 evidence layers ride the call detail response as
    # JSONB passthrough — single fetch, no N+1. Keys are present only
    # when the columns are non-null (which implies v3 ran), so pre-v3
    # calls keep today's response shape exactly.
    #
    # NUM-864 (C9): happy_ears_delta + grounded_follow_up_email join the
    # same passthrough. crm_snapshot stays server-side on purpose — it is
    # a raw CRM dump fetched for delta computation; the delta entries
    # already carry the CRM claims the UI needs.
    if coaching is not None:
        for key in (
            "event_timeline",
            "rubrics",
            "critic_deltas",
            "synthesis",
            "happy_ears_delta",
            "grounded_follow_up_email",
        ):
            value = getattr(coaching, key)
            if value is not None:
                response[key] = value

    # NUM-693: a GET on a call that already has coaching counts as
    # `coaching_result_viewed`. Idempotent flag stamp + activation
    # re-check; analytics dispatch swallows its own errors so the
    # response path stays unaffected by PostHog hiccups.
    #
    # NUM-865: this block MUST stay after the response dict is fully
    # built. Its commits expire every ORM object in the session
    # (expire_on_commit), and a later lazy refresh on a workspace-scoped
    # row (Call/Transcript/CoachingResult) SELECTs by pk with no
    # workspace_id predicate — the scope guard turns that into a 500 on
    # the first coaching view per workspace.
    if coaching is not None:
        from app.services import activation, analytics

        ws = db.get(Workspace, principal.workspace_id)
        was_first = activation.record_coaching_viewed(db, principal.workspace_id)
        if was_first:
            db.commit()
        if ws is not None:
            try:
                analytics.capture(
                    "coaching_result_viewed",
                    workspace_id=str(principal.workspace_id),
                    rep_id=str(principal.user_id),
                    plan=ws.plan,
                    consent_attested=bool(ws.consent_attested),
                    call_id=str(call_id),
                    first_view=was_first,
                )
            except Exception:
                logger.exception(
                    "Failed to emit 'coaching_result_viewed' for call %s", call_id
                )
            if was_first:
                activation.check_and_fire_activated(
                    db, principal.workspace_id, principal.user_id
                )
                db.commit()

    return response


@router.get("/calls/{call_id}/score-context")
def get_call_score_context(
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """NUM-862 (D3): where this call sits in the team distribution, now.

    Computed fresh at read time from calibration primitives — never
    persisted, so the histogram tracks the corpus as it grows instead of
    freezing at analysis time. Scoping matches GET /calls/{id}.
    """
    call = calls_repo.get_call(principal.workspace_id, call_id, db)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    if principal.role == "rep" and call.rep_id != principal.user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    coaching = coaching_repo.get_by_call_id(principal.workspace_id, call_id, db)
    overall = None
    if coaching is not None and coaching.rubrics:
        overall = (coaching.rubrics.get("scores") or {}).get("overall")

    team_scores = coaching_repo.list_rubric_overall_scores(
        principal.workspace_id, db
    )
    return build_score_context(overall, team_scores)


@router.get("/calls/{call_id}/status")
def get_call_status(
    call_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    call = calls_repo.get_call(principal.workspace_id, call_id, db)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    if principal.role == "rep" and call.rep_id != principal.user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    return {"call_id": str(call.id), "status": call.status}


_ALLOWED_CALL_TYPES = {"cold_call", "discovery", "demo", "follow_up", "closing", "other"}


class CallUpdateBody(BaseModel):
    call_type: str | None = None


@router.patch("/calls/{call_id}")
def update_call(
    call_id: uuid.UUID,
    body: CallUpdateBody,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    call = calls_repo.get_call(principal.workspace_id, call_id, db)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    if principal.role == "rep" and call.rep_id != principal.user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    if body.call_type is not None and body.call_type not in _ALLOWED_CALL_TYPES:
        raise HTTPException(status_code=422, detail=f"Invalid call_type: {body.call_type}")

    if "call_type" in body.model_fields_set or body.call_type is not None:
        call.call_type = body.call_type

    # call.write: synchronous, same txn as the business write (atomic).
    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.CALL_WRITE,
        audit.Target.CALL,
        target_id=call.id,
        metadata={"op": "update_call", "call_type": call.call_type},
    )
    db.commit()
    return {"call_id": str(call.id), "call_type": call.call_type}


class MarkTrainingBody(BaseModel):
    training_category: str | None = None
    training_title: str | None = None


@router.patch("/calls/{call_id}/mark-training")
def mark_call_as_training(
    call_id: uuid.UUID,
    body: MarkTrainingBody,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    if principal.role != "manager":
        raise HTTPException(status_code=403, detail="Manager access required")

    call = calls_repo.get_call(principal.workspace_id, call_id, db)
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found")

    call.is_training_call = True
    call.uploaded_by_rep_id = principal.user_id
    if body.training_category is not None:
        call.training_category = body.training_category
    if body.training_title is not None:
        call.training_title = body.training_title

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.CALL_WRITE,
        audit.Target.CALL,
        target_id=call.id,
        metadata={"op": "mark_training", "training_category": call.training_category},
    )
    db.commit()
    return {
        "call_id": str(call.id),
        "is_training_call": call.is_training_call,
        "training_category": call.training_category,
        "training_title": call.training_title,
    }


@router.post("/calls/upload", status_code=202)
async def upload_call(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile,
    principal: Annotated[Principal, Depends(get_principal)],
    prospect_type: str | None = None,
    call_type: str | None = None,
    call_date: str | None = None,
    source: str = "manual_upload",
    duration_seconds: int | None = None,
    db: Session = Depends(get_db),
):
    # NUM-670: free-tier paywall. Block before reading the upload so over-cap
    # workspaces don't get a 413 on a body they're not allowed to send anyway.
    workspace = (
        db.query(Workspace).filter(Workspace.id == principal.workspace_id).first()
    )
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    quota_state = check_workspace_quota(workspace)

    # NUM-712: fire `quota_checked` only on transition (allowed↔gated).
    record_quota_state_transition(
        db, workspace, quota_state, rep_id=principal.user_id
    )

    if not quota_state.allowed:
        # NUM-712: stamp paywall_triggered_at on the FIRST 402 only, then
        # fire `paywall_triggered`. The WHERE paywall_triggered_at IS NULL
        # guard keeps retries idempotent — replays no-op silently.
        first_402 = db.execute(
            sa.text(
                """
                UPDATE workspaces
                   SET paywall_triggered_at = NOW()
                 WHERE id = :ws_id
                   AND paywall_triggered_at IS NULL
                """
            ),
            {"ws_id": workspace.id},
        )
        # Single commit persists both the quota-state transition (if any)
        # and the paywall_triggered_at stamp. The 402 path is intentionally
        # the only branch that commits before returning — the success
        # branch commits later alongside the Call insert + audit row.
        db.commit()
        if first_402.rowcount == 1:
            analytics.capture(
                "paywall_triggered",
                workspace_id=str(workspace.id),
                rep_id=str(principal.user_id),
                plan=workspace.plan,
                consent_attested=workspace.consent_attested,
                reason=quota_state.reason,
                calls_processed=quota_state.calls_processed,
            )
        return JSONResponse(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            content=quota_402_body(quota_state),
        )

    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > _MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 500 MB limit",
        )

    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported file type '.{ext}'. Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}",
        )

    audio_data = await file.read()
    if len(audio_data) > _MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 500 MB limit",
        )

    # NUM-782: never persist a NULL call_date — the frontend "This week"
    # filter drops rows with no/invalid date, so an unattributed upload
    # vanishes from the default view. Fall back to the upload timestamp.
    parsed_call_date: datetime
    if call_date:
        try:
            parsed_call_date = datetime.fromisoformat(call_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="call_date must be a valid ISO 8601 timestamp")
    else:
        parsed_call_date = datetime.now(timezone.utc)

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

    _allowed_sources = {"hubspot", "manual_upload", "numi_capture"}
    if source not in _allowed_sources:
        source = "manual_upload"

    _allowed_call_types = {"cold_call", "discovery", "demo", "follow_up", "closing", "other"}
    if call_type and call_type not in _allowed_call_types:
        call_type = None

    call = Call(
        id=call_id,
        workspace_id=principal.workspace_id,
        rep_id=principal.user_id,
        source=source,
        recording_url=object_key,
        prospect_type=prospect_type,
        call_type=call_type,
        call_date=parsed_call_date,
        duration_seconds=duration_seconds,
        status="transcribing",
    )
    db.add(call)

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.CALL_WRITE,
        audit.Target.CALL,
        target_id=call_id,
        metadata={"op": "upload", "source": source},
    )
    db.commit()

    # NUM-711: emit `call_uploaded` once the upload is durably stored and
    # the Call row is committed. Background transcription is scheduled
    # below; this event marks the explicit user-driven upload that
    # `call_ingested_auto` (HubSpot webhook) is the auto-import twin of.
    # NUM-1195: uses the module-level `analytics` import — a function-local
    # re-import here made `analytics` local to all of upload_call, so the
    # first-402 branch above hit UnboundLocalError and returned 500.

    try:
        analytics.capture(
            "call_uploaded",
            workspace_id=str(principal.workspace_id),
            rep_id=str(principal.user_id),
            plan=workspace.plan,
            consent_attested=bool(workspace.consent_attested),
            call_id=str(call_id),
            source=source,
            duration_seconds=duration_seconds,
            file_format=ext,
        )
    except Exception:
        logger.exception("Failed to emit 'call_uploaded' for call %s", call_id)

    from app.services.transcription import transcribe_call

    background_tasks.add_task(transcribe_call, call_id)

    call_url = f"{settings.frontend_url}/calls/{call_id}"
    return {"call_id": str(call_id), "status": "transcribing", "call_url": call_url}
