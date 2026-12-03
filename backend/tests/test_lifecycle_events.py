"""Lifecycle activation events (NUM-1740).

Unit tests for ``app.services.lifecycle_events``. The two ``first_*``
transitions are CAS-gated on new workspace timestamps and must stamp +
emit exactly once; ``calendar_connected`` fires on every connect with a
``reconnect`` marker.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

from sqlalchemy.orm import Session

from app.models.workspace import Workspace
from app.services import lifecycle_events


def _load(db: Session, ws_id: uuid.UUID) -> Workspace:
    db.expire_all()
    obj = db.get(Workspace, ws_id)
    assert obj is not None
    return obj


def test_first_meeting_recorded_stamps_and_fires_once(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed

    with patch.object(lifecycle_events.analytics, "capture") as mock_capture:
        first = lifecycle_events.record_first_meeting_recorded(
            db_session, workspace.id, user.id
        )
        second = lifecycle_events.record_first_meeting_recorded(
            db_session, workspace.id, user.id
        )

    assert first is True
    assert second is False
    assert mock_capture.call_count == 1
    event = mock_capture.call_args.args[0]
    assert event == "first_meeting_recorded"
    assert mock_capture.call_args.kwargs["rep_id"] == str(user.id)

    refreshed = _load(db_session, workspace.id)
    assert refreshed.first_meeting_recorded_at is not None
    assert refreshed.first_meeting_summarized_at is None


def test_first_meeting_summarized_stamps_and_fires_once(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed

    with patch.object(lifecycle_events.analytics, "capture") as mock_capture:
        first = lifecycle_events.record_first_meeting_summarized(
            db_session, workspace.id, user.id
        )
        second = lifecycle_events.record_first_meeting_summarized(
            db_session, workspace.id, user.id
        )

    assert first is True
    assert second is False
    assert mock_capture.call_count == 1
    assert mock_capture.call_args.args[0] == "first_meeting_summarized"

    refreshed = _load(db_session, workspace.id)
    assert refreshed.first_meeting_summarized_at is not None


def test_first_meeting_recorded_falls_back_to_workspace_rep(
    auth_seed, db_session: Session
):
    # Bot/service-captured meetings can carry no uploader; the event must
    # still land, attributed to the workspace group.
    workspace, _, _ = auth_seed

    with patch.object(lifecycle_events.analytics, "capture") as mock_capture:
        fired = lifecycle_events.record_first_meeting_recorded(
            db_session, workspace.id, None
        )

    assert fired is True
    assert mock_capture.call_args.kwargs["rep_id"] == str(workspace.id)


def test_analytics_failure_does_not_unstamp_or_raise(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed

    with patch.object(
        lifecycle_events.analytics, "capture", side_effect=RuntimeError("boom")
    ):
        fired = lifecycle_events.record_first_meeting_summarized(
            db_session, workspace.id, user.id
        )

    # The stamp sticks even when the capture blows up; the transition is
    # still reported so the pipeline continues unaffected.
    assert fired is True
    refreshed = _load(db_session, workspace.id)
    assert refreshed.first_meeting_summarized_at is not None


def test_missing_workspace_is_a_noop(db_session: Session):
    with patch.object(lifecycle_events.analytics, "capture") as mock_capture:
        fired = lifecycle_events.record_first_meeting_recorded(
            db_session, uuid.uuid4(), None
        )

    assert fired is False
    mock_capture.assert_not_called()


def test_calendar_connected_fires_every_time_with_reconnect_flag(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed

    with patch.object(lifecycle_events.analytics, "capture") as mock_capture:
        lifecycle_events.record_calendar_connected(
            db_session, workspace.id, user.id, reconnect=False
        )
        lifecycle_events.record_calendar_connected(
            db_session, workspace.id, user.id, reconnect=True
        )

    assert mock_capture.call_count == 2
    first_kwargs = mock_capture.call_args_list[0].kwargs
    second_kwargs = mock_capture.call_args_list[1].kwargs
    assert mock_capture.call_args_list[0].args[0] == "calendar_connected"
    assert first_kwargs["reconnect"] is False
    assert second_kwargs["reconnect"] is True
    assert first_kwargs["rep_id"] == str(user.id)


def test_calendar_connected_swallows_capture_errors(
    auth_seed, db_session: Session
):
    workspace, user, _ = auth_seed

    with patch.object(
        lifecycle_events.analytics, "capture", side_effect=RuntimeError("boom")
    ):
        # Must not raise into the OAuth callback.
        lifecycle_events.record_calendar_connected(
            db_session, workspace.id, user.id, reconnect=False
        )
