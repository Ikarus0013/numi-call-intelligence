"""Tests for the capture->inviter workspace binding (NUM-1176, rekeyed NUM-1335).

Live incident (Ron, 2026-07-22): the pull adapter uploaded every bot capture
with ONE static write token, so a meeting invited from Ron's workspace landed
in the Acme QA workspace. NUM-1176 fixed that by binding on the platform-native
meeting id — which the NUM-1328 sweep then showed is NOT a secret (a Meet code
is the room code every participant sees), so a hostile workspace could mint a
newer invite for a victim's code and steal the capture (NUM-1335). The binding
now keys on the per-invite ``capture_nonce`` secret. These tests pin the
security boundary:

- a bot-token upload resolves its workspace from the invite the NONCE names,
  never from the token, and never from the guessable native meeting id;
- two workspaces holding invites for the SAME native id: the capture lands in
  the workspace whose nonce it carries, not the newest invite (the hijack);
- a bot upload with an absent or unknown nonce is REFUSED (422) — guessing,
  defaulting, or falling back to the native-id path is exactly the bug;
- a refused capture reported via /meetings/capture-failed lands an honest
  terminal ``no_speech`` meeting row in the inviting workspace, idempotently;
- only the capture bot may report capture failures (403 for humans).
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.meetings import (
    CaptureFailureRequest,
    _resolve_capture_invite,
    report_capture_failure,
)
from app.api.upload_deps import BOT_UPLOADER_ROLE
from app.core.database import SessionLocal
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.bot_invite import BotInvite
from app.models.meeting import Meeting
from app.models.user import User
from app.models.workspace import Workspace

_NATIVE_ID = "https://teams.microsoft.com/l/meetup-join/num1176"
# The per-invite secret the seeded inviter's row carries (NUM-1335). Real nonces
# are secrets.token_urlsafe(32); any unique opaque string works for the tests.
_INVITER_NONCE = "test-nonce-inviter-num1335"


def _req() -> Request:
    return Request({"type": "http", "headers": []})


@pytest.fixture()
def seeded():
    """Ron's workspace (the inviter) + the Acme-style token workspace."""
    db = SessionLocal()
    ids = {}
    try:
        ws_inviter = Workspace(
            id=uuid.uuid4(), name="Inviter WS", slug=f"inv-{uuid.uuid4().hex[:8]}",
            consent_attested=True, consent_copy_version="2026-05-v1",
        )
        ws_token = Workspace(
            id=uuid.uuid4(), name="Token WS", slug=f"tok-{uuid.uuid4().hex[:8]}",
            consent_attested=True, consent_copy_version="2026-05-v1",
        )
        db.add_all([ws_inviter, ws_token])
        db.flush()
        inviter = User(
            id=uuid.uuid4(), email=f"inv-{uuid.uuid4().hex[:8]}@example.com",
            name="Inviter", role="rep", password_hash="x", token_version=1,
        )
        token_owner = User(
            id=uuid.uuid4(), email=f"tok-{uuid.uuid4().hex[:8]}@example.com",
            name="Token Owner", role="rep", password_hash="x", token_version=1,
        )
        db.add_all([inviter, token_owner])
        db.flush()
        invite = BotInvite(
            id=uuid.uuid4(),
            workspace_id=ws_inviter.id,
            created_by_user_id=inviter.id,
            session_id=uuid.uuid4().hex,
            meeting_url=_NATIVE_ID,
            platform="teams",
            native_meeting_id=_NATIVE_ID,
            capture_nonce=_INVITER_NONCE,
            title="Zaandata sync",
        )
        db.add(invite)
        db.flush()
        # Capture ids BEFORE commit: commit expires the instances, and a
        # post-commit attribute read re-SELECTs by primary key alone, which
        # the workspace-scope guard rejects (same gotcha as create_invite).
        ids = {
            "db": db,
            "ws_inviter": ws_inviter.id,
            "ws_token": ws_token.id,
            "inviter": inviter.id,
            "token_owner": token_owner.id,
            "invite": invite.id,
        }
        db.commit()
        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(Meeting).filter(
                    Meeting.workspace_id.in_([ids["ws_inviter"], ids["ws_token"]])
                ).delete(synchronize_session=False)
                cleanup.query(BotInvite).filter(
                    BotInvite.workspace_id.in_([ids["ws_inviter"], ids["ws_token"]])
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _bot_principal(seeded) -> Principal:
    """What get_upload_principal resolves for the static write token: the
    TOKEN's workspace — which must never decide where a capture lands."""
    return Principal(
        user_id=seeded["token_owner"],
        workspace_id=seeded["ws_token"],
        role=BOT_UPLOADER_ROLE,
        session_id=uuid.uuid4(),
    )


# --- invite resolution (the upload binding) --------------------------------


def test_resolve_binds_to_inviting_workspace(seeded):
    invite = _resolve_capture_invite(seeded["db"], _NATIVE_ID, _INVITER_NONCE)
    assert invite.workspace_id == seeded["ws_inviter"]
    assert invite.created_by_user_id == seeded["inviter"]


def test_resolve_refuses_missing_nonce(seeded):
    """AC (NUM-1335): an absent nonce is refused, not defaulted — even though a
    perfectly matching native_meeting_id invite exists. Falling back to the
    guessable native-id path IS the vulnerability."""
    for bad in (None, "", "   "):
        with pytest.raises(HTTPException) as exc:
            _resolve_capture_invite(seeded["db"], _NATIVE_ID, bad)
        assert exc.value.status_code == 422


def test_resolve_refuses_unknown_nonce(seeded):
    with pytest.raises(HTTPException) as exc:
        _resolve_capture_invite(seeded["db"], _NATIVE_ID, "never-minted-nonce")
    assert exc.value.status_code == 422


def test_resolve_refuses_nonce_native_id_mismatch(seeded):
    """A valid nonce presented against a DIFFERENT meeting than it was minted
    for is an anomaly (replay/mixup) — refused, never trusted."""
    with pytest.raises(HTTPException) as exc:
        _resolve_capture_invite(
            seeded["db"], "https://teams.microsoft.com/l/other", _INVITER_NONCE
        )
    assert exc.value.status_code == 422


def test_resolve_hijack_newer_colliding_invite_does_not_win(seeded):
    """THE NUM-1335 regression: two workspaces hold invites for the same
    native_meeting_id (an attacker minted a NEWER row with a victim's Meet
    code). The victim's capture — carrying the victim's nonce — must land in
    the INVITING (victim) workspace, not the newest invite's."""
    db = seeded["db"]
    attacker = BotInvite(
        id=uuid.uuid4(),
        workspace_id=seeded["ws_token"],
        created_by_user_id=seeded["token_owner"],
        session_id=uuid.uuid4().hex,
        meeting_url=_NATIVE_ID,
        platform="teams",
        native_meeting_id=_NATIVE_ID,
        capture_nonce="test-nonce-attacker-num1335",
    )
    db.add(attacker)
    db.commit()
    invite = _resolve_capture_invite(db, _NATIVE_ID, _INVITER_NONCE)
    assert invite.workspace_id == seeded["ws_inviter"]
    assert invite.id != attacker.id


def test_resolve_pre_nonce_invite_fails_closed(seeded):
    """An invite minted before the nonce column (capture_nonce NULL) cannot be
    bound at all: its capture is refused, never resolved via the native id
    (backfill decision, CEO call 2026-07-31)."""
    db = seeded["db"]
    legacy_nid = "https://teams.microsoft.com/l/meetup-join/pre-nonce"
    legacy = BotInvite(
        id=uuid.uuid4(),
        workspace_id=seeded["ws_inviter"],
        created_by_user_id=seeded["inviter"],
        session_id=uuid.uuid4().hex,
        meeting_url=legacy_nid,
        platform="teams",
        native_meeting_id=legacy_nid,
        capture_nonce=None,
    )
    db.add(legacy)
    db.commit()
    with pytest.raises(HTTPException) as exc:
        _resolve_capture_invite(db, legacy_nid, None)
    assert exc.value.status_code == 422


# --- /meetings/capture-failed (refusals become visible) --------------------


def test_capture_failure_lands_no_speech_row_in_inviting_workspace(seeded):
    db = seeded["db"]
    body = CaptureFailureRequest(
        native_meeting_id=_NATIVE_ID,
        capture_nonce=_INVITER_NONCE,
        recording_id="rec-77",
        reason="No audio captured (-91.0 dBFS).",
    )
    out = report_capture_failure(_req(), body, _bot_principal(seeded), db)
    assert out["created"] is True
    assert out["status"] == "no_speech"

    with with_unscoped():
        row = db.query(Meeting).filter(
            Meeting.id == uuid.UUID(out["meeting_id"])
        ).one()
    # In the INVITER's workspace, attributed to the inviter — never the token's.
    assert row.workspace_id == seeded["ws_inviter"]
    assert row.uploaded_by_user_id == seeded["inviter"]
    assert row.status == "no_speech"
    assert "No audio captured" in row.error_reason
    assert row.title == "Zaandata sync"
    assert row.recording_key is None


def test_capture_failure_is_idempotent_per_recording(seeded):
    db = seeded["db"]
    body = CaptureFailureRequest(
        native_meeting_id=_NATIVE_ID, capture_nonce=_INVITER_NONCE,
        recording_id="rec-88", reason=None,
    )
    first = report_capture_failure(_req(), body, _bot_principal(seeded), db)
    second = report_capture_failure(_req(), body, _bot_principal(seeded), db)
    assert first["created"] is True
    assert second["created"] is False
    assert first["meeting_id"] == second["meeting_id"]
    with with_unscoped():
        count = db.query(Meeting).filter(
            Meeting.id == uuid.UUID(first["meeting_id"])
        ).count()
    assert count == 1


def test_capture_failure_default_message_when_no_reason(seeded):
    db = seeded["db"]
    body = CaptureFailureRequest(
        native_meeting_id=_NATIVE_ID, capture_nonce=_INVITER_NONCE,
        recording_id="rec-99", reason="  ",
    )
    out = report_capture_failure(_req(), body, _bot_principal(seeded), db)
    with with_unscoped():
        row = db.query(Meeting).filter(
            Meeting.id == uuid.UUID(out["meeting_id"])
        ).one()
    assert "No audio captured" in row.error_reason


def test_capture_failure_rejects_non_bot_principal(seeded):
    human = Principal(
        user_id=seeded["inviter"],
        workspace_id=seeded["ws_inviter"],
        role="rep",
        session_id=uuid.uuid4(),
    )
    body = CaptureFailureRequest(
        native_meeting_id=_NATIVE_ID, capture_nonce=_INVITER_NONCE, recording_id="rec-x"
    )
    with pytest.raises(HTTPException) as exc:
        report_capture_failure(_req(), body, human, seeded["db"])
    assert exc.value.status_code == 403


def test_capture_failure_refuses_unbindable(seeded):
    """A failure report with no nonce (or an unknown one) is refused like an
    upload would be — a known native id alone must NOT bind it (NUM-1335)."""
    body = CaptureFailureRequest(
        native_meeting_id=_NATIVE_ID,
        capture_nonce=None,
        recording_id="rec-y",
    )
    with pytest.raises(HTTPException) as exc:
        report_capture_failure(_req(), body, _bot_principal(seeded), seeded["db"])
    assert exc.value.status_code == 422
