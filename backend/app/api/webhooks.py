import hashlib
import hmac
import io
import logging
import uuid
from datetime import datetime, timezone

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from minio import Minio
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.models.call import Call
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember
from app.services import analytics
from app.services.quota import check_workspace_quota, record_quota_state_transition

logger = logging.getLogger(__name__)
router = APIRouter()
# NUM-1520: the HubSpot webhook belongs to the legacy sales surface and is
# mounted only when SALES_SURFACE_ENABLED is true. It lives on its own router
# so /webhooks/cal (calendar auto-join, live in prod) stays mounted
# unconditionally on `router` above.
hubspot_router = APIRouter()


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


def _verify_hubspot_signature(secret: str, raw_body: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _resolve_workspace_id(db: Session, user: User) -> uuid.UUID | None:
    """Resolve the workspace this rep should bill against.

    Prefers ``users.active_workspace_id`` (the rep's current scope) and
    falls back to the earliest WorkspaceMember row. Returns None if the
    user is not a member of any workspace.
    """
    if user.active_workspace_id is not None:
        return user.active_workspace_id
    member = (
        db.query(WorkspaceMember)
        .filter(WorkspaceMember.user_id == user.id)
        .order_by(WorkspaceMember.created_at.asc())
        .first()
    )
    return member.workspace_id if member is not None else None


async def _download_and_store(call_id: uuid.UUID, recording_url: str) -> None:
    """Background: download recording from HubSpot, store in MinIO, fire transcription."""
    from app.core.database import SessionLocal
    from app.models.call import Call
    from app.services.transcription import transcribe_call

    with SessionLocal() as db:
        call = db.query(Call).filter(Call.id == call_id).first()
        if call is None:
            return

        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp = await client.get(recording_url)
                resp.raise_for_status()
                audio_data = resp.content

            ext = "mp3"
            object_key = f"{call_id}.{ext}"
            minio = _get_minio()

            # Ensure bucket exists
            if not minio.bucket_exists("call-recordings"):
                minio.make_bucket("call-recordings")

            minio.put_object(
                "call-recordings",
                object_key,
                io.BytesIO(audio_data),
                length=len(audio_data),
                content_type="audio/mpeg",
            )

            call.recording_url = object_key
            call.status = "transcribing"
            db.commit()

        except Exception:
            logger.exception("Failed to download/store recording for call %s", call_id)
            call.status = "error"
            db.commit()
            return

    await transcribe_call(call_id)


@hubspot_router.post("/webhooks/hubspot", status_code=200)
async def hubspot_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    logger.info("HubSpot webhook received: %d bytes", len(raw_body))

    # Validate HMAC signature (skip if secret not configured — useful in dev)
    if settings.hubspot_webhook_secret:
        signature = request.headers.get("X-HubSpot-Signature", "")
        if not _verify_hubspot_signature(settings.hubspot_webhook_secret, raw_body, signature):
            logger.warning("HubSpot webhook: invalid signature — rejecting silently")
            # Return 200 anyway to prevent HubSpot retry storms; log the drop
            return {"received": True}

    try:
        payload = await request.json()
    except Exception:
        logger.warning("HubSpot webhook: could not parse JSON body")
        return {"received": True}

    logger.info("HubSpot payload: %s", payload)

    engagement_id = str(payload.get("engagementId", ""))
    owner_id = str(payload.get("ownerId", ""))
    duration = payload.get("duration")
    recording_url = payload.get("recordingUrl", "")
    occurred_at_raw = payload.get("occurredAt")

    call_date: datetime | None = None
    if occurred_at_raw:
        try:
            # HubSpot sends millisecond epoch timestamps
            call_date = datetime.utcfromtimestamp(int(occurred_at_raw) / 1000)
        except (ValueError, TypeError):
            pass

    # Look up rep by HubSpot owner_id
    rep: User | None = None
    if owner_id:
        rep = db.query(User).filter(User.hubspot_owner_id == owner_id).first()
        if rep is None:
            logger.warning(
                "HubSpot webhook: no rep found for ownerId=%s (engagementId=%s) — storing with rep_id=null",
                owner_id,
                engagement_id,
            )

    # NUM-670: free-tier quota gate. Skip enqueueing once a workspace is over
    # the cap and return 200 so HubSpot doesn't retry — the rep can re-import
    # after booking the pilot call.
    workspace_id = _resolve_workspace_id(db, rep) if rep else None
    workspace: Workspace | None = None
    if workspace_id is not None:
        workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()
        if workspace is not None:
            state = check_workspace_quota(workspace)
            # NUM-712: fire `quota_checked` on state transitions originating
            # from HubSpot ingestion too — the rep didn't trigger this, but
            # the gating decision is identical to the upload path.
            if rep is not None:
                record_quota_state_transition(db, workspace, state, rep_id=rep.id)
            if not state.allowed:
                logger.info(
                    "HubSpot webhook: workspace %s gated (%s) — skipping engagement %s",
                    workspace_id,
                    state.reason,
                    engagement_id,
                )
                return {"received": True, "skipped": "quota"}

    call_id = uuid.uuid4()
    call_duration_seconds = int(duration) // 1000 if duration else None
    call = Call(
        id=call_id,
        workspace_id=workspace_id,
        rep_id=rep.id if rep else None,
        source="hubspot",
        duration_seconds=call_duration_seconds,
        call_date=call_date,
        status="pending",
    )
    db.add(call)
    db.commit()

    # NUM-711: emit `call_ingested_auto` once the Call row is committed.
    # Twin of the user-driven `call_uploaded` event in /api/calls/upload —
    # together they cover every call entry-point so funnel queries can
    # compare manual vs auto-ingest cohorts. Skipped when the webhook
    # had no resolvable workspace (rep mapping missed) so unattributable
    # ingestions don't pollute the funnel.
    if workspace_id is not None and rep is not None and workspace is not None:
        try:
            analytics.capture(
                "call_ingested_auto",
                workspace_id=str(workspace_id),
                rep_id=str(rep.id),
                plan=workspace.plan,
                consent_attested=bool(workspace.consent_attested),
                call_id=str(call_id),
                source="hubspot",
                duration_seconds=call_duration_seconds,
            )
        except Exception:
            logger.exception(
                "Failed to emit 'call_ingested_auto' for call %s", call_id
            )

    if recording_url:
        background_tasks.add_task(_download_and_store, call_id, recording_url)
    else:
        logger.warning("HubSpot webhook: no recordingUrl for call %s — skipping transcription", call_id)

    return {"received": True}


# ---------------------------------------------------------------------------
# Cal.com booking webhook (NUM-671 / NUM-405 §5)
# ---------------------------------------------------------------------------


def _verify_cal_signature(secret: str, raw_body: bytes, signature: str) -> bool:
    """Constant-time HMAC-SHA256 check against ``X-Cal-Signature-256``.

    Cal.com signs the raw request body with the dashboard-configured
    secret; the header carries the hex digest. An empty header fails.
    """
    if not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _extract_attendee_emails(payload: dict) -> list[str]:
    """Pull lowercased attendee emails from a Cal BOOKING_CREATED payload.

    Cal nests booking data under ``payload``; attendees are a list with
    one or more ``{"email": "..."}`` entries. Organizer email is the rep
    (Numi side) so we do NOT match against it.
    """
    booking = payload.get("payload") or {}
    attendees = booking.get("attendees") or []
    emails: list[str] = []
    for a in attendees:
        if not isinstance(a, dict):
            continue
        email = a.get("email")
        if isinstance(email, str) and email:
            emails.append(email.strip().lower())
    return emails


def _parse_booked_at(payload: dict) -> datetime:
    """Best-effort parse of the booking time, falling back to now()."""
    booking = payload.get("payload") or {}
    raw = booking.get("startTime") or payload.get("createdAt")
    if isinstance(raw, str) and raw:
        try:
            # Cal sends ISO 8601 with trailing Z
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


@router.post("/webhooks/cal", status_code=200)
async def cal_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    logger.info("Cal webhook received: %d bytes", len(raw_body))

    # Signature gate. Empty secret = dev/test bypass; production must
    # configure CAL_WEBHOOK_SECRET so this branch never runs without
    # verification. Forged payloads get a hard 401 (Done-when §1).
    if settings.cal_webhook_secret:
        signature = request.headers.get("X-Cal-Signature-256", "")
        if not _verify_cal_signature(settings.cal_webhook_secret, raw_body, signature):
            logger.warning("Cal webhook: invalid signature — rejecting")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid_signature",
            )

    try:
        payload = await request.json()
    except Exception:
        logger.warning("Cal webhook: could not parse JSON body")
        return {"ok": True, "unlocked": False}

    trigger = payload.get("triggerEvent")
    if trigger != "BOOKING_CREATED":
        logger.info("Cal webhook: ignoring triggerEvent=%s", trigger)
        return {"ok": True, "unlocked": False}

    emails = _extract_attendee_emails(payload)
    if not emails:
        logger.warning("Cal webhook: BOOKING_CREATED with no attendee emails")
        return {"ok": True, "unlocked": False}

    rep: User | None = (
        db.query(User)
        .filter(sa.func.lower(User.email).in_(emails))
        .first()
    )
    if rep is None:
        logger.warning(
            "Cal webhook: no rep matches attendees=%s — returning 200 so Cal stops retrying",
            emails,
        )
        return {"ok": True, "unlocked": False}

    workspace_id = _resolve_workspace_id(db, rep)
    if workspace_id is None:
        logger.warning(
            "Cal webhook: rep %s has no workspace membership — cannot unlock",
            rep.id,
        )
        return {"ok": True, "unlocked": False}

    # Idempotent unlock: the WHERE paywall_unlocked_at IS NULL guard means
    # replays of the same webhook never re-fire the meeting_booked event.
    result = db.execute(
        sa.text(
            """
            UPDATE workspaces
               SET paywall_unlocked_at = NOW(),
                   plan = 'pilot'
             WHERE id = :ws_id
               AND paywall_unlocked_at IS NULL
            """
        ),
        {"ws_id": workspace_id},
    )
    db.commit()

    unlocked = result.rowcount == 1
    if not unlocked:
        logger.info(
            "Cal webhook: workspace %s already unlocked — replay no-op",
            workspace_id,
        )
        return {"ok": True, "unlocked": False}

    booking = payload.get("payload") or {}
    cal_booking_id = (
        booking.get("uid")
        or booking.get("id")
        or booking.get("bookingId")
    )
    booked_for_at = _parse_booked_at(payload)
    booked_for_at_iso = booked_for_at.isoformat().replace("+00:00", "Z")

    # NUM-712: taxonomy rename — `meeting_booked.booked_at` → `booked_for_at`
    # (the timestamp the meeting is scheduled FOR, not when it was booked).
    analytics.capture(
        "meeting_booked",
        workspace_id=str(workspace_id),
        rep_id=str(rep.id),
        plan="pilot",
        cal_booking_id=cal_booking_id,
        booked_for_at=booked_for_at_iso,
    )
    # NUM-712: paired `paywall_unlocked` event. Same idempotency guarantee
    # as `meeting_booked` (we only get here when the UPDATE rowcount was 1),
    # so this fires exactly once per workspace unlock.
    analytics.capture(
        "paywall_unlocked",
        workspace_id=str(workspace_id),
        rep_id=str(rep.id),
        plan="pilot",
        unlocked_via="cal_webhook",
    )

    logger.info(
        "Cal webhook: unlocked workspace %s (rep %s, booking %s)",
        workspace_id,
        rep.id,
        cal_booking_id,
    )
    return {"ok": True, "unlocked": True}
