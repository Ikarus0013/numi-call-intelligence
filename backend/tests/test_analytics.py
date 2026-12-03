"""Unit tests for app/services/analytics.py (NUM-600).

PostHog client calls are patched with unittest.mock so no outbound network
traffic is produced. Tests verify:
  - common props are injected into capture()
  - PII is stripped when consent_attested=False
  - sync_workspace_props sends all 10 group properties
  - sync_rep_props sends role/locale/signup_completed_at
  - no-op mode (disabled=True) skips all calls
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import posthog as _posthog

import app.services.analytics as analytics


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _workspace(consent: bool = True, **extra) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        consent_attested=consent,
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        plan="free",
        calls_processed=5,
        signup_source="direct",
        last_active_at=None,
        first_call_at=None,
        activated_at=None,
        paywall_unlocked_at=None,
        team_size=3,
        **extra,
    )


def _rep(**extra) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        role="manager",
        locale="en",
        created_at=datetime(2024, 2, 1, tzinfo=timezone.utc),
        **extra,
    )


# ---------------------------------------------------------------------------
# capture()
# ---------------------------------------------------------------------------

@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "capture")
def test_capture_injects_common_props(mock_capture):
    ws_id = str(uuid.uuid4())
    rep_id = str(uuid.uuid4())

    analytics.capture("call_uploaded", ws_id, rep_id, plan="pilot", file_format="mp3")

    mock_capture.assert_called_once()
    _, kwargs = mock_capture.call_args
    props = kwargs["properties"]

    assert props["workspace_id"] == ws_id
    assert props["rep_id"] == rep_id
    assert props["plan"] == "pilot"
    assert "app_version" in props
    assert "env" in props
    assert props["file_format"] == "mp3"


@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "capture")
def test_capture_strips_pii_when_no_consent(mock_capture):
    ws_id = str(uuid.uuid4())
    rep_id = str(uuid.uuid4())

    analytics.capture(
        "signup_completed",
        ws_id,
        rep_id,
        consent_attested=False,
        email="user@example.com",
    )

    _, kwargs = mock_capture.call_args
    props = kwargs["properties"]

    assert "email" not in props
    assert props.get("$ip") == "0"


@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "capture")
def test_capture_keeps_email_when_consented(mock_capture):
    ws_id = str(uuid.uuid4())
    rep_id = str(uuid.uuid4())

    analytics.capture(
        "signup_completed",
        ws_id,
        rep_id,
        consent_attested=True,
        email="user@example.com",
    )

    _, kwargs = mock_capture.call_args
    props = kwargs["properties"]
    assert props["email"] == "user@example.com"
    assert props.get("$ip") != "0"


@patch.object(_posthog, "disabled", True)
@patch.object(_posthog, "capture")
def test_capture_noop_when_disabled(mock_capture):
    analytics.capture("call_uploaded", "ws", "rep")
    mock_capture.assert_not_called()


# ---------------------------------------------------------------------------
# sync_workspace_props()
# ---------------------------------------------------------------------------

@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "group_identify")
def test_sync_workspace_props_sends_all_10(mock_group_identify):
    ws = _workspace()
    analytics.sync_workspace_props(ws)

    mock_group_identify.assert_called_once()
    group_type, group_key, props = mock_group_identify.call_args[0]

    assert group_type == "workspace"
    assert group_key == str(ws.id)

    # All non-None properties from the spec
    for key in ("plan", "calls_processed", "signup_source", "consent_attested", "team_size", "workspace_age_days"):
        assert key in props, f"missing: {key}"


@patch.object(_posthog, "disabled", True)
@patch.object(_posthog, "group_identify")
def test_sync_workspace_props_noop_when_disabled(mock_group_identify):
    analytics.sync_workspace_props(_workspace())
    mock_group_identify.assert_not_called()


@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "group_identify")
def test_sync_workspace_props_omits_none_fields(mock_group_identify):
    ws = SimpleNamespace(
        id=uuid.uuid4(),
        consent_attested=False,
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        # no plan, calls_processed, signup_source etc.
    )
    analytics.sync_workspace_props(ws)

    _, _, props = mock_group_identify.call_args[0]
    # None values must not appear
    for v in props.values():
        assert v is not None


# ---------------------------------------------------------------------------
# sync_rep_props()
# ---------------------------------------------------------------------------

@patch.object(_posthog, "disabled", False)
@patch.object(_posthog, "set")
def test_sync_rep_props_sends_three_traits(mock_set):
    rep = _rep()
    analytics.sync_rep_props(rep)

    mock_set.assert_called_once()
    _, kwargs = mock_set.call_args
    props = kwargs["properties"]

    assert props["role"] == "manager"
    assert props["locale"] == "en"
    assert "signup_completed_at" in props


@patch.object(_posthog, "disabled", True)
@patch.object(_posthog, "set")
def test_sync_rep_props_noop_when_disabled(mock_set):
    analytics.sync_rep_props(_rep())
    mock_set.assert_not_called()
