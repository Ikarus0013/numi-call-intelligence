"""NUM-711 call-event emit helpers.

Focused tests on the two helpers in :mod:`app.services.transcription`
that send `call_transcribed` and `call_processing_failed`. The actual
Whisper / Claude pipelines are out of scope here — the helpers are
designed to be safe to invoke directly with a Session + IDs.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

from sqlalchemy.orm import Session

from app.services import transcription


def test_emit_call_transcribed_sends_expected_props(auth_seed, db_session: Session):
    workspace, user, _ = auth_seed
    call_id = uuid.uuid4()

    with patch.object(transcription, "_emit_call_processing_failed"):
        with patch("app.services.analytics.capture") as mock_capture:
            transcription._emit_call_transcribed(
                db_session,
                workspace_id=workspace.id,
                rep_id=user.id,
                call_id=call_id,
                transcription_ms=2345,
            )

    mock_capture.assert_called_once()
    args, kwargs = mock_capture.call_args
    assert args[0] == "call_transcribed"
    assert kwargs["workspace_id"] == str(workspace.id)
    assert kwargs["rep_id"] == str(user.id)
    assert kwargs["call_id"] == str(call_id)
    assert kwargs["transcription_ms"] == 2345
    assert kwargs["provider"] == transcription._TRANSCRIPTION_PROVIDER


def test_emit_call_transcribed_skips_when_workspace_missing(db_session: Session):
    with patch("app.services.analytics.capture") as mock_capture:
        transcription._emit_call_transcribed(
            db_session,
            workspace_id=None,
            rep_id=uuid.uuid4(),
            call_id=uuid.uuid4(),
            transcription_ms=10,
        )
    mock_capture.assert_not_called()


def test_emit_call_processing_failed_includes_stage_and_reason(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed
    call_id = uuid.uuid4()

    with patch("app.services.analytics.capture") as mock_capture:
        transcription._emit_call_processing_failed(
            db_session,
            workspace_id=workspace.id,
            rep_id=user.id,
            call_id=call_id,
            stage="transcription",
            reason="RuntimeError",
        )

    mock_capture.assert_called_once()
    args, kwargs = mock_capture.call_args
    assert args[0] == "call_processing_failed"
    assert kwargs["stage"] == "transcription"
    assert kwargs["reason"] == "RuntimeError"
    assert kwargs["workspace_id"] == str(workspace.id)
    assert kwargs["call_id"] == str(call_id)


def test_emit_call_processing_failed_falls_back_to_workspace_id_when_no_rep(
    auth_seed, db_session: Session
):
    """HubSpot webhook calls can land without an attributable rep — the
    distinct_id must still carry SOMETHING for PostHog so the event lands
    on the workspace group rather than getting dropped on the floor."""
    workspace, _, _ = auth_seed
    call_id = uuid.uuid4()

    with patch("app.services.analytics.capture") as mock_capture:
        transcription._emit_call_processing_failed(
            db_session,
            workspace_id=workspace.id,
            rep_id=None,
            call_id=call_id,
            stage="coaching",
            reason="ValueError",
        )

    mock_capture.assert_called_once()
    _, kwargs = mock_capture.call_args
    assert kwargs["rep_id"] == str(workspace.id)
