"""Unit tests for the Numi meetings MCP client (NUM-1066).

Runs without the `mcp` runtime — the client is deliberately separable so the
tool wiring stays a trivial pass-through. Run: `pytest mcp_server/test_client.py`.
"""

import httpx
import pytest

from client import NumiMeetingsClient


def test_requires_url_and_token():
    with pytest.raises(ValueError):
        NumiMeetingsClient("", "numi_ro_x")
    with pytest.raises(ValueError):
        NumiMeetingsClient("https://h", "")


def test_builds_authorized_get(monkeypatch):
    seen = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"meeting_id": "m1"}]

    def _fake_get(url, headers=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers
        return _Resp()

    monkeypatch.setattr(httpx, "get", _fake_get)

    c = NumiMeetingsClient("https://staging.example/", "numi_ro_secret")
    out = c.get_summary("abc-123")

    assert seen["url"] == "https://staging.example/mcp/v1/meetings/abc-123/summary"
    assert seen["headers"]["Authorization"] == "Bearer numi_ro_secret"
    assert out == [{"meeting_id": "m1"}]
