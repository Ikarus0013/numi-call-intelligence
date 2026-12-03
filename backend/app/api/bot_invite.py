"""Invite-Numi control/status proxy (NUM-1121, Phase C of NUM-1117).

The browser must never talk to the bot orchestrator directly: it lives next to
Vexa on the egress-locked compute box, reachable only over the private network.
So this JWT-authed, workspace-scoped surface sits in front of the NUM-1119
orchestrator (``deploy/vexa-bot/orchestrator``) and proxies exactly three things:

  POST   /meetings/invite            paste a Teams link -> spawn ONE bot
  GET    /meetings/invite            the workspace's recent invites + live status
  GET    /meetings/invite/{id}       one invite, refreshed from the orchestrator
  DELETE /meetings/invite/{id}       stop the bot (meeting -> processing)

Honesty rules (NUM-1117 §3, never a silent drop):
  * The orchestrator owns the honest state (joining / in_lobby / admitted /
    capturing / processing / done / failed / unknown). We cache and surface it
    verbatim; we never invent a "failed" the orchestrator did not report.
  * If the orchestrator is unreachable on a refresh, we return the last cached
    state with ``status_stale=true`` — we do NOT flip a live join to failed.
  * If the orchestrator is not configured for this environment, the whole
    surface answers 503 ("invite isn't available here") instead of faking a join.
"""

import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.config import settings
from app.core.database import get_db
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting
from app.services import meeting_quota
from app.services.calendar.meeting_link import known_host

logger = logging.getLogger(__name__)
router = APIRouter()

# The orchestrator's terminal honest states — these never poll again.
_TERMINAL = {"done", "failed"}
# Max invites returned by the list view (newest first). The (meet) shell only
# needs the handful of in-flight/recent ones; history lives in /meetings.
_LIST_LIMIT = 20
_HTTP_TIMEOUT = 8.0

# NUM-1601: how long an invite may sit in `processing` with no capture bound to
# it before we call it honestly failed. `processing` means "the meeting ended,
# the pull adapter is landing the row"; the adapter polls on a short cycle, so a
# capture that has not arrived in 30 minutes is not coming. Generous on purpose —
# the failure mode we are ending is a card that spins FOREVER, not one that takes
# a few minutes.
_CAPTURE_LANDING_TIMEOUT_S = 30 * 60

# Meeting pipeline statuses that mean "this capture reached an outcome the user
# can open". `no_speech` is a real, honest outcome (the row explains that nothing
# was audible), so the invite resolves rather than spinning.
_MEETING_SETTLED = {"done", "no_speech"}
_MEETING_FAILED = {"error"}

# What the user sees when a meeting ended and no recording ever arrived. Honest:
# it names what happened and does not claim a capture we do not have.
_NO_CAPTURE_REASON = (
    "The meeting ended, but no recording ever reached Numi, so there is nothing "
    "to transcribe. Nothing was captured."
)

# For invites that were ALREADY stuck in `processing` when 0068 shipped: we never
# recorded when their handoff started and never linked their capture, so we
# genuinely do not know which way they went. Say that, rather than asserting a
# failure that may be false — one of these rows (554362ce) belongs to a meeting
# whose transcript does exist.
_LOST_TRACK_REASON = (
    "Numi lost track of this meeting while it was processing. If a recording "
    "arrived, it is in your Meetings list; otherwise nothing was captured."
)


# --- schemas -----------------------------------------------------------------

class InviteRequest(BaseModel):
    meeting_url: str
    platform: str = "teams"
    passcode: str = ""
    title: str | None = None


class InviteView(BaseModel):
    invite_id: str
    # NULL only for an auto-dispatch reservation (NUM-1255) whose post-spawn
    # write did not land — the dedup row exists but no session id was recorded.
    session_id: str | None
    meeting_url: str
    platform: str
    title: str | None
    # Honest join-status the UI renders. `state` is the mapped honest state;
    # `raw_status` is exactly what Vexa said (so an `unknown` is inspectable).
    state: str
    raw_status: str | None
    error_reason: str | None
    announce_posted: bool
    announce_method: str | None
    # True when the last refresh could not reach the orchestrator, so `state` is
    # the last-known cache rather than fresh. The UI shows a "reconnecting" hint
    # instead of pretending the state is current.
    status_stale: bool
    # NUM-1601: the meeting row this invite's capture landed in, once it has.
    # The card links to it, so "processing" is no longer a dead end the user can
    # only stare at — and a `done` card points at the actual transcript.
    meeting_id: str | None
    created_at: str | None
    updated_at: str | None


# --- orchestrator client -----------------------------------------------------

def _require_orchestrator() -> str:
    base = settings.vexa_orchestrator_base_url.rstrip("/")
    if not base:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Inviting Numi to a live meeting isn't available in this "
                "environment yet. Upload or record the meeting instead."
            ),
        )
    return base


def _headers() -> dict:
    if settings.vexa_orchestrator_key:
        return {"X-Numi-Orchestrator-Key": settings.vexa_orchestrator_key}
    return {}


def _apply_session(invite: BotInvite, sess: dict) -> None:
    """Copy the orchestrator's honest session fields onto the cached row."""
    invite.last_state = str(sess.get("state") or invite.last_state)
    invite.last_raw_status = sess.get("raw_status")
    invite.error_reason = sess.get("error")
    invite.announce_posted = bool(sess.get("announce_posted", invite.announce_posted))
    invite.announce_method = sess.get("announce_method") or invite.announce_method
    # NUM-1601: stamp the moment the meeting ended, so the handoff window is
    # bounded. `updated_at` below is rewritten on every 4s poll and can never
    # measure how long we have been waiting.
    if invite.last_state == "processing" and invite.processing_at is None:
        invite.processing_at = datetime.now(timezone.utc)
    invite.updated_at = datetime.now(timezone.utc)


def _reconcile_outcome(db: Session, invite: BotInvite) -> None:
    """NUM-1601: resolve an invite stuck in `processing` against what actually
    happened to its capture.

    `processing` is a HANDOFF state — "the meeting ended, the pull adapter is
    landing the /meetings row" — but nothing ever ended it. The orchestrator had
    no path out of it (probe: live session 785822bf sat there while its
    updated_at kept ticking, 26 min after the meeting ended), and we mirrored
    that faithfully, so the card spun forever next to a transcript that existed.

    The invite's own outcome is knowable, exactly: ``meeting_id`` is stamped at
    upload time from the per-invite ``capture_nonce`` (NUM-1335), so we are
    reading THIS invite's row, never guessing by workspace + timestamp.

      * capture landed, pipeline settled  -> done (the card links to the meeting)
      * capture landed, pipeline errored  -> failed, carrying the row's reason
      * capture landed, still transcribing -> stay processing; the card now says
        so honestly and links to the meeting, so the user is not blocked
      * no capture after the timeout      -> failed, saying nothing was captured
        (hedged for pre-0068 rows we never tracked, which we cannot speak for)

    Deliberately NOT a fake success: an invite whose capture never arrives ends
    in a stated failure, never in a green "Captured" card.
    """
    if invite.last_state != "processing":
        return

    if invite.meeting_id is not None:
        # Scoped by the invite's own workspace: the meeting a capture landed in
        # is always the inviting workspace's (that is what the nonce binding
        # guarantees), so this stays inside the scope guard.
        meeting = (
            db.query(Meeting)
            .filter(
                Meeting.id == invite.meeting_id,
                Meeting.workspace_id == invite.workspace_id,
            )
            .first()
        )
        if meeting is None:
            # The row was deleted (NUM-1160) after the capture landed. The
            # capture is gone, so there is nothing left to wait for.
            invite.last_state = "failed"
            invite.error_reason = "The recording for this meeting was deleted."
        elif meeting.status in _MEETING_SETTLED:
            invite.last_state = "done"
        elif meeting.status in _MEETING_FAILED:
            invite.last_state = "failed"
            invite.error_reason = (
                meeting.error_reason
                or "The recording was captured but could not be transcribed."
            )
        else:
            # Still transcribing/summarizing. Honest to keep waiting — and the
            # card links to the meeting, so the user can watch it there.
            return
        invite.updated_at = datetime.now(timezone.utc)
        return

    # No capture bound to this invite. Bound the wait so the card cannot spin
    # forever. Fall back to updated_at for invites that entered `processing`
    # before processing_at existed (0068) — they resolve on the next poll
    # instead of needing a backfill.
    tracked = invite.processing_at is not None
    since = invite.processing_at or invite.updated_at
    if since is None:
        return
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - since).total_seconds() >= _CAPTURE_LANDING_TIMEOUT_S:
        invite.last_state = "failed"
        # Only claim "nothing was captured" when we actually watched the whole
        # handoff window. A pre-0068 row was never tracked and never linked, so
        # asserting a failure could be a lie.
        invite.error_reason = invite.error_reason or (
            _NO_CAPTURE_REASON if tracked else _LOST_TRACK_REASON
        )
        invite.updated_at = datetime.now(timezone.utc)


def _refresh(db: Session, invite: BotInvite) -> bool:
    """Poll the orchestrator for this invite's session. Returns False when the
    orchestrator was unreachable (state is then stale, NOT failed). Terminal
    invites are never re-polled."""
    if invite.last_state in _TERMINAL:
        return True

    # NUM-1601: reconcile BEFORE polling. Once the meeting ended, our own row is
    # better evidence than the orchestrator's session — it is the thing the user
    # is actually waiting for. Doing it first also means a landed transcript wins
    # over the 404 branch below, which would otherwise report "lost contact" for
    # a capture that is sitting in the Meetings list.
    _reconcile_outcome(db, invite)
    if invite.last_state in _TERMINAL:
        db.flush()
        return True

    # A NUM-1255 reservation whose spawn write never landed has no session to
    # poll — leave its cached state as-is rather than hitting /sessions/None.
    if not invite.session_id:
        return True
    base = settings.vexa_orchestrator_base_url.rstrip("/")
    if not base:
        return False
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
            resp = client.get(
                f"{base}/sessions/{invite.session_id}", headers=_headers()
            )
        if resp.status_code == 404:
            # The orchestrator forgot the session (restart) before it reached a
            # terminal state. Honest: we can't claim success, so surface failed
            # with a clear reason rather than spinning forever.
            invite.last_state = "failed"
            invite.error_reason = (
                invite.error_reason or "Lost contact with the meeting bot before it finished."
            )
            invite.updated_at = datetime.now(timezone.utc)
            db.flush()
            return True
        resp.raise_for_status()
        sess = resp.json().get("session") or {}
        _apply_session(invite, sess)
        # The poll may have just moved us into `processing` while the capture had
        # already landed — resolve it in the same tick rather than after another
        # 4s round trip.
        _reconcile_outcome(db, invite)
        db.flush()
        return True
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("bot_invite refresh failed for %s: %s", invite.session_id, exc)
        return False


def _view(invite: BotInvite, *, stale: bool = False) -> InviteView:
    return InviteView(
        invite_id=str(invite.id),
        session_id=invite.session_id,
        meeting_url=invite.meeting_url,
        platform=invite.platform,
        title=invite.title,
        state=invite.last_state,
        raw_status=invite.last_raw_status,
        error_reason=invite.error_reason,
        announce_posted=bool(invite.announce_posted),
        announce_method=invite.announce_method,
        status_stale=stale,
        meeting_id=str(invite.meeting_id) if invite.meeting_id else None,
        created_at=invite.created_at.isoformat() if invite.created_at else None,
        updated_at=invite.updated_at.isoformat() if invite.updated_at else None,
    )


# --- routes ------------------------------------------------------------------

@router.post("/meetings/invite", status_code=201, response_model=InviteView)
def create_invite(
    body: InviteRequest,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Spawn one Numi bot for a meeting link and record the workspace-scoped invite."""
    base = _require_orchestrator()
    meeting_url = (body.meeting_url or "").strip()
    if not meeting_url:
        raise HTTPException(status_code=400, detail="A meeting link is required.")
    # NUM-1337: the orchestrator refuses unvetted hosts too, but rejecting here
    # gives the user a real error instead of an invite row for a bot that never
    # spawned. Same allowlist both sides.
    if known_host(meeting_url) is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "That doesn't look like a Google Meet or Microsoft Teams link. "
                "Numi can only join those, and the link must start with https://."
            ),
        )

    # NUM-1400: refuse an over-quota workspace BEFORE the orchestrator call —
    # a blocked dispatch must not cost a bot container or a Whisper slot.
    meeting_quota.check_dispatch_quota(db, principal.workspace_id)

    # NUM-1335: mint the per-invite capture secret BEFORE the spawn and hand it
    # to the orchestrator, so the bot/adapter can echo it back at capture time
    # and the upload binds to THIS workspace by the nonce — not by the guessable
    # native meeting id. token_urlsafe(32) = 256 bits, unguessable.
    capture_nonce = secrets.token_urlsafe(32)
    payload = {
        "meeting_url": meeting_url,
        "platform": (body.platform or "teams").strip() or "teams",
        "passcode": (body.passcode or "").strip(),
        "capture_nonce": capture_nonce,
    }
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
            resp = client.post(f"{base}/sessions", json=payload, headers=_headers())
        resp.raise_for_status()
        sess = resp.json().get("session") or {}
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("bot_invite spawn failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Couldn't reach the meeting bot service. Please try again.",
        )

    session_id = sess.get("id")
    if not session_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The meeting bot service returned an unexpected response.",
        )

    now = datetime.now(timezone.utc)
    # NUM-1176: persist the ORCHESTRATOR-resolved identity, not what we asked
    # for. The orchestrator may re-route (a pasted Meet link becomes platform
    # google_meet with the extracted code), and the Vexa capture stack keys the
    # meeting by exactly that (platform, native_meeting_id). The pull adapter
    # echoes native_meeting_id back at upload time; this row is what maps it to
    # the inviting workspace so the capture can never land somewhere else.
    native_meeting_id = sess.get("native_meeting_id")
    invite = BotInvite(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        created_by_user_id=principal.user_id,
        session_id=str(session_id),
        meeting_url=meeting_url,
        platform=str(sess.get("platform") or payload["platform"]),
        native_meeting_id=str(native_meeting_id) if native_meeting_id else None,
        capture_nonce=capture_nonce,
        title=(body.title or None),
        created_at=now,
        updated_at=now,
    )
    _apply_session(invite, sess)
    db.add(invite)
    db.flush()
    # Build the view while the row is live in the identity map; committing
    # expires the instance and any later attribute read would re-SELECT it by
    # primary key alone, which the workspace-scope guard rejects.
    view = _view(invite)
    db.commit()
    return view


@router.get("/meetings/invite", response_model=list[InviteView])
def list_invites(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """The workspace's recent invites, newest first, each refreshed live."""
    rows = (
        db.query(BotInvite)
        .filter(BotInvite.workspace_id == principal.workspace_id)
        .order_by(BotInvite.created_at.desc())
        .limit(_LIST_LIMIT)
        .all()
    )
    views: list[InviteView] = []
    dirty = False
    for invite in rows:
        before = (invite.last_state, invite.last_raw_status, invite.error_reason)
        ok = _refresh(db, invite)
        after = (invite.last_state, invite.last_raw_status, invite.error_reason)
        dirty = dirty or (before != after)
        views.append(_view(invite, stale=not ok))
    if dirty:
        db.commit()
    return views


@router.get("/meetings/invite/{invite_id}", response_model=InviteView)
def get_invite(
    invite_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    invite = _lookup(db, invite_id, principal.workspace_id)
    before = (invite.last_state, invite.last_raw_status, invite.error_reason)
    ok = _refresh(db, invite)
    changed = (invite.last_state, invite.last_raw_status, invite.error_reason) != before
    view = _view(invite, stale=not ok)  # before commit expires the instance
    if changed:
        db.commit()
    return view


@router.delete("/meetings/invite/{invite_id}", response_model=InviteView)
def stop_invite(
    invite_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    """Tell the bot to leave (meeting ends -> processing)."""
    base = _require_orchestrator()
    invite = _lookup(db, invite_id, principal.workspace_id)
    # A NUM-1255 reservation with no session id has no bot to stop — return its
    # current view rather than calling /sessions/None on the orchestrator.
    if not invite.session_id:
        return _view(invite)
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT) as client:
            resp = client.delete(
                f"{base}/sessions/{invite.session_id}", headers=_headers()
            )
        if resp.status_code != 404:
            resp.raise_for_status()
            sess = resp.json().get("session") or {}
            _apply_session(invite, sess)
            view = _view(invite)  # before commit expires the instance
            db.commit()
            return view
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("bot_invite teardown failed for %s: %s", invite.session_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Couldn't reach the meeting bot service to stop the bot.",
        )
    return _view(invite)


def _lookup(db: Session, invite_id: uuid.UUID, workspace_id: uuid.UUID) -> BotInvite:
    invite = (
        db.query(BotInvite)
        .filter(
            BotInvite.id == invite_id,
            BotInvite.workspace_id == workspace_id,
        )
        .first()
    )
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite not found")
    return invite
