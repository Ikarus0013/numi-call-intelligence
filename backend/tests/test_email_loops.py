"""Unit tests for NUM-572 email_loops helpers (export_ready, deletion_scheduled, deletion_executed).

All tests run without network calls: LOOPS_API_KEY is empty so send_transactional
falls into no-op mode and returns False, or we mock httpx.post for the 2xx path.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services import email_loops
from app.core.config import settings


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_200(*args, **kwargs):
    resp = MagicMock()
    resp.status_code = 200
    return resp


def _fake_500(*args, **kwargs):
    resp = MagicMock()
    resp.status_code = 500
    resp.text = "server error"
    return resp


# ---------------------------------------------------------------------------
# No-op mode (empty LOOPS_API_KEY)
# ---------------------------------------------------------------------------


def test_export_ready_noop_when_no_key(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "")
    monkeypatch.setattr(settings, "loops_tx_export_ready_id", "exp_id")
    result = email_loops.send_export_ready_email("a@b.com", "https://example.com/export.zip")
    assert result is False


def test_deletion_scheduled_noop_when_no_key(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "")
    monkeypatch.setattr(settings, "loops_tx_deletion_scheduled_id", "del_sched_id")
    result = email_loops.send_deletion_scheduled_email("a@b.com", "2026-06-28", "tok123")
    assert result is False


def test_deletion_executed_noop_when_no_key(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "")
    monkeypatch.setattr(settings, "loops_tx_deletion_executed_id", "del_exec_id")
    result = email_loops.send_deletion_executed_email("a@b.com")
    assert result is False


# ---------------------------------------------------------------------------
# No-op mode (empty template ID)
# ---------------------------------------------------------------------------


def test_export_ready_noop_when_no_template_id(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_export_ready_id", "")
    result = email_loops.send_export_ready_email("a@b.com", "https://example.com/export.zip")
    assert result is False


def test_deletion_scheduled_noop_when_no_template_id(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_deletion_scheduled_id", "")
    result = email_loops.send_deletion_scheduled_email("a@b.com", "2026-06-28", "tok123")
    assert result is False


def test_deletion_executed_noop_when_no_template_id(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_deletion_executed_id", "")
    result = email_loops.send_deletion_executed_email("a@b.com")
    assert result is False


# ---------------------------------------------------------------------------
# Payload shape (mock httpx.post)
# ---------------------------------------------------------------------------


def test_export_ready_payload(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_export_ready_id", "exp_id")
    with patch("app.services.email_loops.httpx.post", side_effect=_fake_200) as mock_post:
        result = email_loops.send_export_ready_email("u@example.com", "https://dl.example.com/x.zip")
    assert result is True
    payload = mock_post.call_args.kwargs["json"]
    assert payload["transactionalId"] == "exp_id"
    assert payload["email"] == "u@example.com"
    assert payload["dataVariables"]["download_url"] == "https://dl.example.com/x.zip"


def test_deletion_scheduled_payload_and_cancel_url(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_deletion_scheduled_id", "del_sched_id")
    monkeypatch.setattr(settings, "frontend_url", "https://app.numigtm.com")
    with patch("app.services.email_loops.httpx.post", side_effect=_fake_200) as mock_post:
        result = email_loops.send_deletion_scheduled_email("u@example.com", "2026-06-28", "abc")
    assert result is True
    payload = mock_post.call_args.kwargs["json"]
    assert payload["transactionalId"] == "del_sched_id"
    assert payload["dataVariables"]["deletion_date"] == "2026-06-28"
    assert payload["dataVariables"]["cancel_url"] == (
        "https://app.numigtm.com/account/cancel-deletion?token=abc"
    )


def test_deletion_executed_payload(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_deletion_executed_id", "del_exec_id")
    with patch("app.services.email_loops.httpx.post", side_effect=_fake_200) as mock_post:
        result = email_loops.send_deletion_executed_email("u@example.com")
    assert result is True
    payload = mock_post.call_args.kwargs["json"]
    assert payload["transactionalId"] == "del_exec_id"
    assert payload["email"] == "u@example.com"
    assert "dataVariables" not in payload


# ---------------------------------------------------------------------------
# HTTP error path
# ---------------------------------------------------------------------------


def test_export_ready_returns_false_on_500(monkeypatch):
    monkeypatch.setattr(settings, "loops_api_key", "key123")
    monkeypatch.setattr(settings, "loops_tx_export_ready_id", "exp_id")
    with patch("app.services.email_loops.httpx.post", side_effect=_fake_500):
        result = email_loops.send_export_ready_email("u@example.com", "https://dl.example.com/x.zip")
    assert result is False
