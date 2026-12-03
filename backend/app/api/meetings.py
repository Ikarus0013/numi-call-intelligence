"""Sovereign meeting-assistant API (NUM-1064).

Upload a meeting recording -> transcript -> neutral speakers -> summary, on
the sovereign Hetzner stack. Deliberately a separate surface from `calls`: a
meeting has no rep/prospect roster, deal, coaching score or free-tier paywall.
The heavy lifting (transcription, diarization, summarize_meeting) runs in the
`process_meeting` background task; these routes just accept the upload and read
back the row.
"""

import asyncio
import io
import logging
import uuid
from datetime import datetime, timezone

from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from minio import Minio
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.api_token import display_prefix, generate_token, hash_token
from app.core.auth import Principal, get_principal
from app.api.upload_deps import BOT_UPLOADER_ROLE, get_upload_principal
from app.core.config import settings
from app.core.database import get_db
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting
from app.models.meeting_acl import MeetingShare
from app.models.meeting_api_token import MeetingApiToken
from app.models.user import User
from app.services import (
    audit,
    meeting_doer,
    meeting_quota,
    speaker_names as speaker_names_svc,
)
from app.services import transcription_queue
from app.services.meeting_acl import visible_meetings_clause
from app.services.meeting_pipeline import (
    TIMEOUT_CAPACITY_MESSAGE,
    process_meeting,
)
from app.services.meeting_sample import ensure_sample_meeting

logger = logging.getLogger(__name__)
router = APIRouter()

# Same audio formats and ceiling as the call-upload path (calls.py) — reuse the
# `call-recordings` MinIO bucket, namespaced under `meetings/` so a meeting key
# can never collide with a call key.
_ALLOWED_EXTENSIONS = {"mp3", "mp4", "m4a", "wav", "webm"}
_MAX_BYTES = 500 * 1024 * 1024  # 500 MB
_BUCKET = "call-recordings"


def _is_owner(meeting: Meeting, principal: Principal) -> bool:
    """Would this caller pass the owner-only sharing guard on this meeting?

    NUM-1363. Deliberately mirrors ``meeting_sharing._owned_meeting_or_error``,
    which compares against ``principal.user_id`` — so the flag *predicts* whether
    the share/unshare/set-visibility routes would accept the caller, rather than
    describing the ACL read identity. The two differ only for a read-only API-token
    principal, whose ``user_id`` is a synthetic token slot: such a caller gets
    ``False`` here and a 403 there, which is the honest answer (tokens are a read
    surface and must not be offered a share control). A NULL-owner meeting — a
    legacy row or one whose uploader left — is owned by nobody and fails closed.
    """
    if meeting.uploaded_by_user_id is None:
        return False
    return meeting.uploaded_by_user_id == principal.user_id


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


class MeetingSummary(BaseModel):
    meeting_id: str
    status: str
    meeting_url: str


class MeetingListItem(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    created_at: str | None
    has_summary: bool
    is_sample: bool = False
    # NUM-1193: speaker separation fell open on this meeting's last pipeline
    # pass — every segment is "Speaker 1" regardless of how many people spoke.
    diarization_degraded: bool = False
    # NUM-1363 (NUM-1290 C5): the access state the index renders as a badge.
    # C2 decides *whether* a row is listed; these say *why* it is visible.
    #   visibility          — "private" (owner + shared groups) | "workspace".
    #   is_owner            — may this caller change the sharing (drives the
    #                         owner-only control on the detail view).
    #   shared_group_count  — how many groups the meeting is shared to.
    #                         Owner-only: 0 for a non-owner, who must not learn
    #                         the size of someone else's share list. A non-owner
    #                         needs no count — a listed, non-`workspace` meeting
    #                         they do not own is by construction one shared to a
    #                         group they are in, so the view reads "shared".
    visibility: str = "private"
    is_owner: bool = False
    shared_group_count: int = 0


class MeetingDetail(BaseModel):
    meeting_id: str
    title: str | None
    status: str
    language: str | None
    # NUM-1159: constrained-detector confidence [0, 1]. Low values (true
    # language likely outside en/de/nl, or a genuine coin-flip between two of
    # them) drive the "detected X — not sure, change?" prompt in the UI.
    language_confidence: float | None
    uploaded_by: str | None
    created_at: str | None
    error_reason: str | None
    # NUM-1551: machine-readable error class, derived from `error_reason`.
    # "transcription_capacity" means the recording exceeds the processing-time
    # ceiling on current hardware, so the view must NOT offer re-run as if it
    # might work (a re-run deterministically hits the same wall). None for
    # every other error.
    error_kind: str | None = None
    segments: list | None
    summary: dict | None
    is_sample: bool = False
    # NUM-1193: see MeetingListItem — the view must not present the fallback
    # "Speaker 1" labels as a real one-speaker meeting.
    diarization_degraded: bool = False
    # NUM-1275: manual speaker naming. `speaker_names` is the raw overlay
    # ({"Speaker 1": "Ruben"}); `speakers` is the derived roster the rename UI
    # renders (one row per acoustic label, in transcript order, with its current
    # name + turn count). `segments`/`summary` are returned RAW (canonical
    # "Speaker N" labels) — the frontend applies the overlay for display so it
    # can keep colouring/renaming keyed on the stable label. Read-only consumers
    # (MCP transcript/summary) get the overlay applied server-side instead.
    speaker_names: dict | None = None
    speakers: list = []
    # NUM-1443: first-class Doer objects for this meeting (ACL-inherited from the
    # meeting, so present only when the caller may read the meeting at all). Empty
    # until DOER_EXTRACTION_ENABLED is on and the meeting has been (re-)processed.
    action_items: list = []
    decisions: list = []
    # NUM-1535: honest queued signal while the meeting waits on the shared
    # single-worker Whisper pool. `queued` drives the FE "in line" banner;
    # `queue_position`/`estimated_wait_s` let it render "3rd in line, ~N min"
    # instead of an indefinite spinner. All null/false once the meeting has left
    # the Whisper stage (summarizing/done/error/no_speech).
    queued: bool = False
    queue_position: int | None = None
    estimated_wait_s: int | None = None
    # NUM-1363 (NUM-1290 C5): see MeetingListItem. `is_owner` gates the share
    # control; the owner's actual share list comes from the owner-only
    # GET /meetings/{id}/shares (NUM-1361), not from here.
    visibility: str = "private"
    is_owner: bool = False


def _resolve_capture_invite(
    db: Session,
    native_meeting_id: str | None,
    capture_nonce: str | None = None,
) -> BotInvite:
    """NUM-1335: map a bot capture back to the INVITING workspace by a SECRET, or refuse.

    The pull adapter authenticates with ONE static write token, so the token's
    own workspace says nothing about where a capture belongs (that is exactly
    how Ron's meeting landed in the Acme QA workspace, NUM-1176). The workspace
    is therefore the OUTPUT of this lookup, not an input — a scoped query cannot
    work, and refusing on no-match is correct.

    NUM-1176 bound on ``native_meeting_id``. That was the bug: the native id is
    NOT a secret. A Google Meet ``native_meeting_id`` is just the ``xxx-yyyy-zzz``
    room code every participant sees, so any workspace that learned a victim's
    code could mint a newer BotInvite for it and — because resolution was
    newest-invite-wins — steal the victim's capture into its own workspace.

    The trustworthy binding is a per-invite SECRET: ``capture_nonce``, minted at
    invite time (``bot_invite.create_invite`` / calendar auto-dispatch), carried
    through the orchestrator + bot to the pull adapter, and echoed back here. It
    is unique, so it resolves to exactly one invite and cannot be guessed.

    Fail-closed rules (CEO call 2026-07-31):
      * No nonce, or a nonce that matches no invite -> REFUSE (422). Guessing a
        workspace, or falling back to the guessable native-id path, is the bug.
      * When the recording also carries a ``native_meeting_id``, it must match
        the resolved invite's — a valid nonce presented against a different
        meeting is an anomaly (replay/mixup) and is refused rather than trusted.

    The lookup is unscoped by necessity (the workspace is the query's output).
    """
    nonce = (capture_nonce or "").strip()
    if not nonce:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Bot capture uploads must carry the capture_nonce minted for the "
                "invite that spawned the bot; refusing to guess a workspace."
            ),
        )
    with with_unscoped():
        invite = (
            db.query(BotInvite)
            .filter(BotInvite.capture_nonce == nonce)
            .one_or_none()
        )
    if invite is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "No workspace invite matches this capture's nonce; refusing to "
                "land it in an unrelated workspace."
            ),
        )
    # Belt-and-braces: if the capture names a meeting, it must be THIS invite's.
    # The nonce is authoritative, but a nonce presented against a different
    # native_meeting_id than it was minted for is an anomaly we refuse, not bind.
    nid = (native_meeting_id or "").strip()
    if nid and invite.native_meeting_id and nid != invite.native_meeting_id:
        logger.warning(
            "capture nonce/native_meeting_id mismatch: invite %s bound to %r, "
            "capture claimed %r — refusing",
            invite.id, invite.native_meeting_id, nid,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Capture nonce does not match the meeting it was minted for; "
                "refusing to land it."
            ),
        )
    return invite


def _capture_row_id(recording_id: str) -> uuid.UUID:
    """The ONE meeting row a given Vexa recording may ever occupy (NUM-1191).

    A capture reaches us over an at-least-once path: the adapter's dedup state
    is a JSON file on a box that gets redeployed, and it regressed live on
    2026-07-23 (14 -> 13 forwarded ids across three restarts in four minutes),
    so recording 315436298988 was forwarded twice and minted two uuid4 rows.
    Deriving the row id from the recording id makes a re-forward land on the
    SAME row instead of a second one — idempotency where it belongs, on the
    server, not in a file on the capture box.
    """
    return uuid.uuid5(uuid.NAMESPACE_URL, f"numi:capture:{recording_id.strip()}")


def _legacy_capture_failed_row_id(recording_id: str) -> uuid.UUID:
    """Row id minted by /meetings/capture-failed before NUM-1191 unified the
    key. Kept only so pre-existing failure rows are still recognised as "this
    recording already has a row" — no new rows are ever created under it."""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"numi:capture-failed:{recording_id.strip()}")


def _find_capture_row(db: Session, recording_id: str) -> Meeting | None:
    """The existing row for this recording, under either the current or the
    legacy key. Unscoped: the row's workspace is the invite's, not the token's."""
    ids = [_capture_row_id(recording_id), _legacy_capture_failed_row_id(recording_id)]
    with with_unscoped():
        return db.query(Meeting).filter(Meeting.id.in_(ids)).first()


def _stored_object_size(minio: Minio, key: str | None) -> int:
    """Byte size of a row's stored recording (0 when there is none)."""
    if not key:
        return 0
    try:
        return int(minio.stat_object(_BUCKET, key).size or 0)
    except Exception:  # noqa: BLE001 — a missing/unreadable object means "no capture yet"
        return 0


@router.post("/meetings/upload", status_code=202)
async def upload_meeting(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile,
    principal: Annotated[Principal, Depends(get_upload_principal)],
    title: str | None = None,
    native_meeting_id: str | None = None,
    capture_nonce: str | None = None,
    recording_id: str | None = None,
    db: Session = Depends(get_db),
):
    """Accept a meeting recording, persist it, and kick off async processing.

    No paywall: the meeting assistant is the free sovereignty wedge (NUM-1057),
    not the metered call-coaching product.

    A bot capture that carries its Vexa ``recording_id`` is idempotent
    (NUM-1191): the row id is derived from the recording, so a re-forward
    updates that one row instead of creating a twin. A re-forward only does
    work when it brings MORE audio than we already stored — which is exactly
    how the live incident should have healed: a 241 KB partial master arrived
    first (the NUM-1158 finalize race) and the 2.4 MB finalized master arrived
    15 minutes later. Same or fewer bytes is a pure duplicate and a no-op.
    """
    # NUM-1400: per-workspace monthly cap on human uploads, checked before the
    # body is read so an over-quota workspace is refused for free. Bot-capture
    # forwards are exempt: their dispatch was already quota-gated, and
    # refusing here would drop audio that was already recorded.
    if principal.role != BOT_UPLOADER_ROLE:
        meeting_quota.check_upload_quota(db, principal.workspace_id)

        # NUM-1535: admission cap on the shared single-worker Whisper pool.
        # Checked before the body is read so an over-capacity workspace is
        # refused for free (no 500 MB read, no MinIO write). Bot-capture
        # forwards are exempt (same as the quota check above): their audio was
        # already recorded and dispatch was already gated, so refusing here
        # would drop a real meeting. A pathological human burst instead gets an
        # honest 429 + Retry-After rather than an unbounded 202 + dead spinner.
        backlog = transcription_queue.whisper_backlog(db)
        if backlog >= settings.meeting_whisper_backlog_hard_cap:
            retry_after = transcription_queue.retry_after_seconds(backlog)
            logger.warning(
                "meeting upload admission-capped: whisper_backlog=%d cap=%d "
                "retry_after=%ds workspace=%s",
                backlog, settings.meeting_whisper_backlog_hard_cap,
                retry_after, principal.workspace_id,
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    "The transcription queue is at capacity right now. Your "
                    "recording was not lost — retry in a moment."
                ),
                headers={"Retry-After": str(retry_after)},
            )

    content_length = request.headers.get("content-length")
    if content_length and int(content_length) > _MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 500 MB limit",
        )

    # NUM-1176/NUM-1335: a bot-token upload NEVER lands in the token's own
    # workspace — it lands in the workspace that invited the bot, resolved via
    # the per-invite capture_nonce the adapter echoes from the capture. A human
    # session upload keeps its own workspace as before. Checked before the body
    # is read so an unbindable capture is refused for free.
    #
    # NUM-1617: the desktop app also presents a numi_rw_ token, but a
    # per-install one its owner minted for their own workspace. It resolves to
    # DESKTOP_UPLOADER_ROLE (upload_deps, keyed off the token row's
    # upload_binding — not off anything in this request), has no invite and no
    # nonce, and so takes the human branch below. Conflating it with the bot
    # role is what 422'd every desktop capture.
    workspace_id = principal.workspace_id
    uploaded_by_user_id = principal.user_id
    invite = None
    if principal.role == BOT_UPLOADER_ROLE:
        invite = _resolve_capture_invite(db, native_meeting_id, capture_nonce)
        workspace_id = invite.workspace_id
        uploaded_by_user_id = invite.created_by_user_id or principal.user_id
        if title is None:
            title = invite.title

    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Unsupported file type '.{ext}'. "
                f"Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}"
            ),
        )

    audio_data = await file.read()
    if len(audio_data) > _MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File exceeds 500 MB limit",
        )

    minio = _get_minio()

    # NUM-1191: a capture identified by its Vexa recording id owns exactly one
    # row. Look it up before writing anything — a duplicate forward must cost a
    # stat, not a MinIO write and a second transcription run.
    #
    # BOT UPLOADS ONLY. The lookup is unscoped (a capture row lives in the
    # INVITING workspace, not the caller's), so honouring `recording_id` from a
    # human session would let any member overwrite another workspace's meeting
    # by guessing a recording id. A human upload always gets a fresh row.
    rid = (recording_id or "").strip() if principal.role == BOT_UPLOADER_ROLE else ""
    existing = _find_capture_row(db, rid) if rid else None
    if existing is not None and len(audio_data) <= _stored_object_size(minio, existing.recording_key):
        # Same capture again (or a shorter partial of it): nothing to add.
        logger.info(
            "duplicate capture upload for recording %s ignored; row %s already holds it",
            rid, existing.id,
        )
        # Read the row's fields BEFORE any commit: committing expires the
        # instance, and re-reading an attribute would re-SELECT it by primary key
        # alone, which the workspace-scope guard rejects.
        body = {
            "meeting_id": str(existing.id),
            "status": existing.status,
            "meeting_url": f"{settings.frontend_url}/meetings/{existing.id}",
            "created": False,
        }
        # NUM-1601: still bind the invite. If the forward that created this row
        # raced or predates the link, the invite would otherwise never learn its
        # own outcome and would sit in `processing` until it timed out.
        if invite is not None and invite.meeting_id is None:
            invite.meeting_id = existing.id
            db.commit()
        return body

    meeting_id = existing.id if existing is not None else (_capture_row_id(rid) if rid else uuid.uuid4())
    object_key = f"meetings/{meeting_id}.{ext}"

    # NUM-1535: MinIO calls are synchronous/blocking and the API runs a single
    # uvicorn worker; streaming a recording to MinIO on the event loop stalls
    # every concurrent request (GET /meetings/{id}, /health) for the upload's
    # duration — a direct contributor to the burst's poll 5xx. Offload to a
    # worker thread so the loop stays free to serve the poll path.
    if not await asyncio.to_thread(minio.bucket_exists, _BUCKET):
        await asyncio.to_thread(minio.make_bucket, _BUCKET)
    await asyncio.to_thread(
        minio.put_object,
        _BUCKET,
        object_key,
        io.BytesIO(audio_data),
        len(audio_data),
        content_type=file.content_type or "application/octet-stream",
    )

    if existing is not None:
        # A better capture for a row we already have: the finalized master
        # replacing a truncated one, or real audio healing a `no_speech` row
        # reported by the adapter's guards. Same row, re-processed — the
        # invariant is one capture, one row.
        meeting = existing
        superseded_key = meeting.recording_key
        meeting.recording_key = object_key
        meeting.status = "transcribing"
        meeting.error_reason = None
        if title:
            meeting.title = title
        if superseded_key and superseded_key != object_key:
            # A different container extension means a different object key, so
            # the old capture would linger unreferenced — and a later delete
            # (NUM-1160) only purges the key on the row, which would leave raw
            # audio behind. Drop it now; the row already points at the new one.
            try:
                minio.remove_object(_BUCKET, superseded_key)
            except Exception as e:  # noqa: BLE001 — never fail an upload on cleanup
                logger.warning("could not remove superseded capture %s: %s", superseded_key, e)
        logger.info(
            "capture %s superseded row %s with a larger master (%d bytes)",
            rid, meeting.id, len(audio_data),
        )
    else:
        meeting = Meeting(
            id=meeting_id,
            workspace_id=workspace_id,
            uploaded_by_user_id=uploaded_by_user_id,
            title=(title or filename or None),
            recording_key=object_key,
            status="transcribing",
        )
        db.add(meeting)

    # NUM-1601: bind the invite to the row its capture landed in. The nonce
    # already resolved the exact invite above, so this is an exact link — it is
    # what lets the invite card reach a terminal state and link to the meeting
    # instead of spinning on `processing` forever. Flush the meeting FIRST:
    # nothing declares a relationship between the two mappers, so the unit of
    # work is free to emit the bot_invites UPDATE before the meetings INSERT and
    # trip the foreign key.
    if invite is not None and invite.meeting_id is None:
        db.flush()
        invite.meeting_id = meeting_id

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=meeting.workspace_id,
            actor_user_id=uploaded_by_user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=meeting_id,
        metadata={"op": "upload", **({"recording_id": rid} if rid else {})},
    )
    try:
        db.commit()
    except IntegrityError:
        # Two forwarders raced the same recording (precisely the failure mode
        # this row id defends against). The other one won; report its row.
        db.rollback()
        winner = _find_capture_row(db, rid) if rid else None
        if winner is None:
            raise
        return {
            "meeting_id": str(winner.id),
            "status": winner.status,
            "meeting_url": f"{settings.frontend_url}/meetings/{winner.id}",
            "created": False,
        }

    background_tasks.add_task(process_meeting, meeting_id)

    # NUM-1535: return the same honest queue framing the FE will see on its
    # first poll, so a burst upload lands as "3rd in line, ~N min" instead of a
    # bare "transcribing" that spins with no context.
    qs = transcription_queue.projected_state_for_new_upload(db, meeting_id)

    meeting_url = f"{settings.frontend_url}/meetings/{meeting_id}"
    return {
        "meeting_id": str(meeting_id),
        "status": "transcribing",
        "meeting_url": meeting_url,
        "created": True,
        "queued": qs.queued,
        "queue_position": qs.queue_position,
        "estimated_wait_s": qs.estimated_wait_s,
    }


class CaptureFailureRequest(BaseModel):
    # The Vexa-native meeting id. NUM-1335: no longer the workspace binding key
    # (it is not secret); kept as a belt-and-braces cross-check against the
    # invite the nonce resolves to.
    native_meeting_id: str
    # NUM-1335: the per-invite secret that binds this refusal to the inviting
    # workspace (same key as the upload path). Optional at the schema level so a
    # pre-nonce adapter still parses, but the resolver refuses without it.
    capture_nonce: str | None = None
    # The Vexa recording id — idempotency key, so an adapter retry after a
    # network blip never creates a second failed row for the same capture.
    recording_id: str
    # The adapter's honest reason (e.g. the measured dBFS). Optional; a default
    # user-facing message is used when absent.
    reason: str | None = None


# Shown on the meeting row when a capture was refused. Framed as "check your
# setup", not "processing failed" — the pipeline never even ran.
_CAPTURE_FAILED_MESSAGE = (
    "No audio captured. The notetaker joined but no meeting audio reached the "
    "recorder, so there is nothing to transcribe. Check the notetaker and try "
    "inviting it again."
)


@router.post("/meetings/capture-failed", status_code=200)
def report_capture_failure(
    request: Request,
    body: CaptureFailureRequest,
    principal: Annotated[Principal, Depends(get_upload_principal)],
    db: Session = Depends(get_db),
):
    """NUM-1176 acceptance 2: a refused capture must be VISIBLE to the inviter.

    When the pull adapter's silence gate (NUM-1157) refuses a dead capture, the
    protection used to be log-only on the compute box — to the person who
    invited the bot, a protected failure looked identical to a broken product.
    The adapter now reports the refusal here and we land an honest terminal
    ``no_speech`` meeting row in the INVITING workspace (same binding as the
    upload path), so the failure shows up exactly where the meeting would have.

    Idempotent: the row id is derived from the Vexa recording id, so retries
    return the existing row instead of stacking duplicates.
    """
    if principal.role != BOT_UPLOADER_ROLE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the capture bot may report capture failures.",
        )
    invite = _resolve_capture_invite(db, body.native_meeting_id, body.capture_nonce)

    # NUM-1191: the failure row and a later successful upload of the same
    # recording share one id, so a capture can never occupy two rows whichever
    # way it ends.
    meeting_id = _capture_row_id(body.recording_id)
    existing = _find_capture_row(db, body.recording_id)
    if existing is not None:
        result = {"meeting_id": str(existing.id), "status": existing.status, "created": False}
        if invite.meeting_id is None:
            invite.meeting_id = existing.id
            db.commit()
        return result

    meeting = Meeting(
        id=meeting_id,
        workspace_id=invite.workspace_id,
        uploaded_by_user_id=invite.created_by_user_id,
        title=invite.title or "Numi Notetaker capture",
        recording_key=None,
        status="no_speech",
        error_reason=(body.reason or "").strip() or _CAPTURE_FAILED_MESSAGE,
    )
    db.add(meeting)
    # NUM-1601: a refused capture is still an outcome. Bind it so the invite card
    # resolves to that honest row rather than spinning on `processing`. Flush the
    # meeting FIRST: nothing declares a relationship between the two mappers, so
    # the unit of work is free to emit the bot_invites UPDATE before the meetings
    # INSERT and trip the foreign key.
    db.flush()
    if invite.meeting_id is None:
        invite.meeting_id = meeting_id

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=invite.workspace_id,
            actor_user_id=invite.created_by_user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=meeting_id,
        metadata={"op": "capture_failed", "recording_id": body.recording_id},
    )
    db.commit()
    return {"meeting_id": str(meeting_id), "status": "no_speech", "created": True}


@router.post("/meetings/sample", status_code=200)
def provision_sample_meeting(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Ensure the workspace has its one pre-seeded "Sample meeting" (NUM-1101).

    The onboarding hero calls this on first load so a first-timer sees a real
    transcript + grounded summary before uploading anything. Idempotent: the
    sample row is keyed by a deterministic id, so repeat calls just read it back
    (never a second sample). Returns a lightweight pointer to the sample.
    """
    meeting = ensure_sample_meeting(
        db,
        workspace_id=principal.workspace_id,
        uploaded_by_user_id=principal.user_id,
    )
    return {
        "meeting_id": str(meeting.id),
        "status": meeting.status,
        "is_sample": True,
    }


@router.get("/meetings")
def list_meetings(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """List the meetings the caller may read, newest first (lightweight rows for
    the index — no transcript/summary payload).

    NUM-1360 (NUM-1290 C2): on top of the mandatory workspace scope, the list is
    filtered by the per-recording ACL (owner + group-shared + workspace-visible)
    for the JWT user (`principal.acl_user_id`) via the shared
    `visible_meetings_clause`. Someone else's private meeting in the same
    workspace is simply omitted."""
    rows = (
        db.query(Meeting)
        .filter(
            Meeting.workspace_id == principal.workspace_id,
            visible_meetings_clause(principal.workspace_id, principal.acl_user_id),
        )
        .order_by(Meeting.created_at.desc())
        .all()
    )

    # NUM-1363: share counts for the caller's OWN rows only, in one grouped
    # query (never N+1, and never a count for someone else's meeting — see
    # MeetingListItem.shared_group_count).
    owned_ids = [m.id for m in rows if _is_owner(m, principal)]
    share_counts: dict[uuid.UUID, int] = {}
    if owned_ids:
        share_counts = {
            meeting_id: count
            for meeting_id, count in (
                db.query(MeetingShare.meeting_id, func.count(MeetingShare.id))
                .filter(
                    MeetingShare.workspace_id == principal.workspace_id,
                    MeetingShare.meeting_id.in_(owned_ids),
                )
                .group_by(MeetingShare.meeting_id)
                .all()
            )
        }

    return [
        MeetingListItem(
            meeting_id=str(m.id),
            title=m.title,
            status=m.status,
            language=m.language_detected,
            created_at=m.created_at.isoformat() if m.created_at else None,
            has_summary=bool(m.summary),
            is_sample=bool(m.is_sample),
            diarization_degraded=bool(m.diarization_degraded),
            visibility=m.visibility,
            is_owner=_is_owner(m, principal),
            shared_group_count=share_counts.get(m.id, 0),
        )
        for m in rows
    ]


@router.get("/meetings/{meeting_id}")
def get_meeting(
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Full meeting detail: diarized transcript + grounded summary.

    NUM-1360 (NUM-1290 C2): the read is gated by the per-recording ACL
    (`visible_meetings_clause`) on top of the workspace scope. A meeting the
    caller may not see returns **404, not 403** — identical to a non-existent or
    other-workspace id — so a meeting id cannot be probed across users."""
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
        raise HTTPException(status_code=404, detail="Meeting not found")

    uploaded_by = None
    if meeting.uploaded_by_user_id:
        user = db.query(User).filter(User.id == meeting.uploaded_by_user_id).first()
        if user is not None:
            uploaded_by = getattr(user, "name", None) or getattr(user, "email", None)

    # NUM-1443: the meeting has already passed the ACL gate above, so its Doer
    # objects inherit that visibility — load them by meeting_id within scope.
    doer = meeting_doer.list_for_meeting(
        db,
        workspace_id=principal.workspace_id,
        meeting_id=meeting.id,
        speaker_names=meeting.speaker_names,
    )

    # NUM-1535: honest queued state — computed live from the shared Whisper
    # backlog so the position drains as jobs ahead finish. No-op (queued=False)
    # once the meeting has left the Whisper stage.
    qs = transcription_queue.queue_state_for(db, meeting)

    return MeetingDetail(
        meeting_id=str(meeting.id),
        title=meeting.title,
        status=meeting.status,
        language=meeting.language_detected,
        language_confidence=meeting.language_confidence,
        uploaded_by=uploaded_by,
        created_at=meeting.created_at.isoformat() if meeting.created_at else None,
        error_reason=meeting.error_reason,
        error_kind=(
            "transcription_capacity"
            if meeting.status == "error"
            and meeting.error_reason == TIMEOUT_CAPACITY_MESSAGE
            else None
        ),
        segments=meeting.segments,
        summary=meeting.summary,
        is_sample=bool(meeting.is_sample),
        diarization_degraded=bool(meeting.diarization_degraded),
        speaker_names=meeting.speaker_names or None,
        speakers=speaker_names_svc.roster(meeting.segments, meeting.speaker_names),
        action_items=doer["action_items"],
        decisions=doer["decisions"],
        queued=qs.queued,
        queue_position=qs.queue_position,
        estimated_wait_s=qs.estimated_wait_s,
        visibility=meeting.visibility,
        is_owner=_is_owner(meeting, principal),
    )


class SpeakerNamesRequest(BaseModel):
    # Full desired overlay: {"Speaker 1": "Ruben", "Speaker 2": "Maria"}. This
    # REPLACES the stored overlay (not a partial merge) — omit a label or send
    # it empty to clear that speaker's name. Names are sanitised server-side and
    # labels not present in the transcript are ignored.
    speaker_names: dict[str, str]


@router.patch("/meetings/{meeting_id}/speakers")
def rename_speakers(
    meeting_id: uuid.UUID,
    body: SpeakerNamesRequest,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Assign real names to the neutral "Speaker N" acoustic labels (NUM-1275).

    The upload / tab-recorder capture path has no roster signal (NUM-1272), so
    this manual overlay is the only way a "Speaker 1" becomes "Ruben". Stored
    non-destructively on `Meeting.speaker_names` and applied at read time to the
    transcript, summary and exports; a re-run regenerates segments/summary from
    audio and leaves the overlay untouched.
    """
    meeting = (
        db.query(Meeting)
        .filter(
            Meeting.id == meeting_id,
            Meeting.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")

    allowed = set(speaker_names_svc.labels_in_segments(meeting.segments))
    overlay = speaker_names_svc.normalize_map(
        body.speaker_names, allowed_labels=allowed
    )
    # Store None (not {}) for an empty overlay so a cleared meeting reads back
    # identically to one that was never named.
    meeting.speaker_names = overlay or None

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=meeting.id,
        metadata={"op": "rename_speakers", "named_count": len(overlay)},
    )
    db.commit()

    return {
        "speaker_names": meeting.speaker_names or None,
        "speakers": speaker_names_svc.roster(meeting.segments, meeting.speaker_names),
    }


class ActionItemStatusRequest(BaseModel):
    # v1 lifecycle is deliberately binary (see app/models/meeting_doer.py).
    status: str


@router.patch("/meetings/{meeting_id}/action-items/{action_item_id}")
def set_action_item_status(
    meeting_id: uuid.UUID,
    action_item_id: uuid.UUID,
    body: ActionItemStatusRequest,
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Mark a Doer action item open/done (NUM-1443).

    The write inherits the meeting's ACL the same way the reads do: the parent
    meeting is resolved through `visible_meetings_clause` first, and a meeting
    the caller may not see returns 404 — identical to a non-existent id — so
    neither meetings nor their action items can be probed."""
    if body.status not in ("open", "done"):
        raise HTTPException(status_code=422, detail="status must be open|done")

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
        raise HTTPException(status_code=404, detail="Meeting not found")

    from app.models.meeting_doer import MeetingActionItem

    item = (
        db.query(MeetingActionItem)
        .filter(
            MeetingActionItem.id == action_item_id,
            MeetingActionItem.meeting_id == meeting.id,
            MeetingActionItem.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Action item not found")

    item.status = body.status
    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=meeting.id,
        metadata={"op": "action_item_status", "status": body.status},
    )
    db.commit()

    return {"id": str(item.id), "status": item.status}


# ---------------------------------------------------------------------------
# NUM-1160: re-run analysis + hard delete. The raw recording is persisted in
# EU MinIO (`call-recordings`/`meetings/`) and never deleted post-processing,
# so a mis-detection (wrong language) or a bad summary is a one-click re-run of
# the SAME stored object — no re-record, no re-upload. Because we retain raw
# audio, the sovereignty story requires the matching governance control: a
# user-facing hard delete that provably removes the recording AND the derived
# transcript/summary. Retention policy is stated via GET /meetings-config.
# ---------------------------------------------------------------------------

# Languages a user may force a re-run into. Ties to NUM-1159's constrained
# detection (EN/DE/NL is the meeting-assistant's supported set); `None`/absent
# means "auto-detect again". Kept deliberately small so a typo can't pin Whisper
# to a language the summary LLM can't handle.
_RERUN_LANGUAGES = {"en", "de", "nl"}

# Statuses a re-run is allowed to preempt. While a meeting is mid-flight we
# refuse rather than launch a second overlapping pipeline on the same row.
_RERUN_BUSY_STATUSES = {"pending", "transcribing", "summarizing"}


class RerunRequest(BaseModel):
    # Optional forced language (en/de/nl). Absent / null = auto-detect again.
    language: str | None = None


@router.post("/meetings/{meeting_id}/rerun", status_code=202)
def rerun_meeting(
    request: Request,
    meeting_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    principal: Annotated[Principal, Depends(get_principal)],
    body: RerunRequest | None = None,
    db: Session = Depends(get_db),
):
    """Re-run the pipeline on a meeting's stored recording (NUM-1160).

    Optionally forces a language (the "re-run as Dutch" escape hatch for a
    mis-detection, NUM-1159's manual counterpart). Idempotent: it re-reads the
    retained ``recording_key`` and replaces the outputs in place; the prior
    transcript/summary stay visible until the new run overwrites them. Refuses
    (409) if the meeting is already mid-flight so two pipelines can't race the
    same row.
    """
    meeting = (
        db.query(Meeting)
        .filter(
            Meeting.id == meeting_id,
            Meeting.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")
    if not meeting.recording_key:
        # A sample fixture (NUM-1101) or a legacy row has no stored object to
        # re-process — there is nothing to re-run.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This meeting has no stored recording to re-run.",
        )
    if meeting.status in _RERUN_BUSY_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This meeting is already being processed.",
        )

    language = (body.language if body else None) or None
    if language is not None:
        language = language.lower()
        if language not in _RERUN_LANGUAGES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Unsupported language '{language}'. "
                    f"Allowed: {', '.join(sorted(_RERUN_LANGUAGES))}."
                ),
            )

    # Flip to a processing state now so a concurrent re-run is rejected by the
    # busy-status guard above and the UI shows a spinner immediately. The prior
    # `segments`/`summary` are intentionally left on the row.
    meeting.status = "transcribing"

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=meeting_id,
        metadata={"op": "rerun", "language": language or "auto"},
    )
    db.commit()

    background_tasks.add_task(process_meeting, meeting_id, language)

    return {"meeting_id": str(meeting_id), "status": "transcribing"}


@router.delete("/meetings/{meeting_id}", status_code=204)
def delete_meeting(
    request: Request,
    meeting_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Hard-delete a meeting: its recording in MinIO AND the derived transcript/
    summary row (NUM-1160 governance guardrail).

    This is the control that makes "we retain raw audio so you can re-run"
    defensible: the user can provably purge it. The MinIO object is removed
    first so a mid-delete crash can never leave an orphaned recording with no
    row pointing at it (the reverse — row gone, object lingering — is the
    dangerous one for a sovereignty buyer). ``remove_object`` is idempotent, so
    a retry after a partial failure still converges to "gone".
    """
    meeting = (
        db.query(Meeting)
        .filter(
            Meeting.id == meeting_id,
            Meeting.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if meeting is None:
        raise HTTPException(status_code=404, detail="Meeting not found")

    recording_key = meeting.recording_key
    if recording_key:
        minio = _get_minio()
        try:
            minio.remove_object(_BUCKET, recording_key)
        except Exception:
            # Do not leave the row (and its transcript/summary) behind on a MinIO
            # hiccup — that would strand derived data the user asked to purge. Log
            # and proceed to delete the row; the object key is recorded in the
            # audit trail for a follow-up sweep if it truly failed to remove.
            logger.exception(
                "delete_meeting: failed to remove recording %s for meeting %s",
                recording_key, meeting_id,
            )

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_DELETE,
        audit.Target.MEETING,
        target_id=meeting_id,
        metadata={"op": "delete", "recording_key": recording_key or ""},
    )
    db.delete(meeting)
    db.commit()
    return None


# ---------------------------------------------------------------------------
# NUM-1102: workspace-facing management of the read-only MCP/API tokens whose
# auth surface is NUM-1066 (`app.core.api_token` + `/mcp/v1/...`). Until now a
# token could only be minted by an operator running scripts/mint_meeting_api_
# token.py; the Integrations panel needs a one-click, JWT-authed mint so a user
# (Ruben) can generate a token and paste the runnable example. These routes
# only ever touch the caller's own workspace and never widen the caller's
# access: a "read" token resolves to the read-only MCP principal
# (app.api.mcp_deps); a "write" token (NUM-1500, minted by the desktop app for
# capture uploads) is accepted ONLY by the upload path (app.api.upload_deps) —
# a capability every authenticated member already has via their session JWT.
# Paths are deliberately NOT under /meetings/... so they cannot be shadowed by
# the /meetings/{meeting_id} UUID route.
# ---------------------------------------------------------------------------


class MintTokenRequest(BaseModel):
    name: str | None = None
    # "read" -> numi_ro_ (MCP read surface), "write" -> numi_rw_ (upload only).
    scope: Literal["read", "write"] = "read"
    # NUM-1617: for write tokens, how an upload made with this token resolves
    # its workspace. "invite_nonce" (default) is the shared capture-bot rule —
    # workspace comes from the per-invite secret, refuse without it (NUM-1335).
    # "token_workspace" is the desktop app's per-install credential: the
    # workspace is this token's own, the same one the minting member's session
    # already writes to. Ignored for read tokens.
    upload_binding: Literal["invite_nonce", "token_workspace"] = "invite_nonce"


class ApiTokenInfo(BaseModel):
    id: str
    name: str | None
    token_prefix: str
    scope: str
    created_at: str | None
    last_used_at: str | None


class MintTokenResponse(BaseModel):
    # The plaintext token is returned exactly once, at mint time, and never
    # persisted (only its SHA-256 hash is). If it is lost, mint a new one.
    token: str
    # Public origin the token authenticates against, e.g. https://api.numigtm.com,
    # so the frontend can render a copy-paste example that actually resolves.
    mcp_base_url: str
    info: ApiTokenInfo


def _token_info(row: MeetingApiToken) -> ApiTokenInfo:
    return ApiTokenInfo(
        id=str(row.id),
        name=row.name,
        token_prefix=row.token_prefix,
        scope=row.scope,
        created_at=row.created_at.isoformat() if row.created_at else None,
        last_used_at=row.last_used_at.isoformat() if row.last_used_at else None,
    )


@router.get("/meetings-config")
def get_meetings_config():
    """Public (JWT-authed) config the meeting UI needs: the MCP/API base origin
    (Integrations panel) and the retention policy (NUM-1160) so the surface can
    state honestly how long we keep the raw recording."""
    days = settings.meeting_retention_days
    if days and days > 0:
        retention_policy = (
            f"Recordings are retained for up to {days} days, or until you "
            f"delete the meeting."
        )
    else:
        # No auto-purge job yet: the honest, enforceable policy is "kept until
        # you delete it" — never claim a day count we don't actually enforce.
        retention_policy = "Recordings are retained until you delete the meeting."
    return {
        "mcp_base_url": settings.mcp_public_base_url.rstrip("/"),
        "retention_days": days,
        "retention_policy": retention_policy,
    }


@router.get("/meeting-api-tokens", response_model=list[ApiTokenInfo])
def list_api_tokens(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """List the workspace's active (non-revoked) read-only tokens, newest first.

    Only the non-secret prefix is ever returned — the plaintext exists solely in
    the mint response, so this can safely populate the panel on every load."""
    rows = (
        db.query(MeetingApiToken)
        .filter(
            MeetingApiToken.workspace_id == principal.workspace_id,
            MeetingApiToken.revoked_at.is_(None),
        )
        .order_by(MeetingApiToken.created_at.desc())
        .all()
    )
    return [_token_info(r) for r in rows]


@router.post("/meeting-api-tokens", status_code=201, response_model=MintTokenResponse)
def mint_api_token(
    request: Request,
    body: MintTokenRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Mint an API token for the caller's workspace.

    Any authenticated member may mint either scope because neither widens
    their own access: "read" only ever resolves to the read-only MCP
    principal, and "write" is only accepted by /meetings/upload — an action
    the member's own session already authorizes (upload_deps attributes the
    upload to ``created_by_user_id``, i.e. the minter).

    NUM-1617: the same reasoning is why ``upload_binding='token_workspace'`` is
    mintable here. It only ever lands an upload in the minter's OWN workspace —
    no wider than their session — and it is recorded on the row, so the auth
    layer decides the binding, not the uploading request."""
    token = generate_token(body.scope)
    row = MeetingApiToken(
        workspace_id=principal.workspace_id,
        name=(body.name or None),
        token_prefix=display_prefix(token),
        token_hash=hash_token(token),
        scope=body.scope,
        upload_binding=body.upload_binding,
        created_by_user_id=principal.user_id,
    )
    db.add(row)

    audit.record(
        db,
        audit.AuditContext(
            workspace_id=principal.workspace_id,
            actor_user_id=principal.user_id,
            **audit.fields_from_request(request),
        ),
        audit.Action.MEETING_WRITE,
        audit.Target.MEETING,
        target_id=row.id,
        metadata={"op": "mint_api_token", "scope": body.scope},
    )
    db.commit()

    return MintTokenResponse(
        token=token,
        mcp_base_url=settings.mcp_public_base_url.rstrip("/"),
        info=_token_info(row),
    )


@router.post("/meeting-api-tokens/{token_id}/revoke", status_code=204)
def revoke_api_token(
    request: Request,
    token_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Revoke one of the workspace's tokens (idempotent). 404 if it is not this
    workspace's token, so a token id can't be probed across workspaces."""
    row = (
        db.query(MeetingApiToken)
        .filter(
            MeetingApiToken.id == token_id,
            MeetingApiToken.workspace_id == principal.workspace_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Token not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        audit.record(
            db,
            audit.AuditContext(
                workspace_id=principal.workspace_id,
                actor_user_id=principal.user_id,
                **audit.fields_from_request(request),
            ),
            audit.Action.MEETING_WRITE,
            audit.Target.MEETING,
            target_id=row.id,
            metadata={"op": "revoke_api_token"},
        )
        db.commit()
    return None
