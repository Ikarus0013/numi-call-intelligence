"""mcp_server/client.py — thin read client for the Numi meeting API (NUM-1066).

Wraps the read-only ``/mcp/v1`` REST surface with a ``numi_ro_`` bearer token.
Kept separate from the MCP wiring (``numi_meetings_mcp.py``) so this can be
unit-tested without the MCP runtime installed — the tool functions are trivial
pass-throughs over these methods.

Read-only by construction: every method issues a GET. There is no write helper.
"""

from __future__ import annotations

import httpx


class NumiMeetingsClient:
    """Read-only client for the sovereign meeting API."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0):
        if not base_url:
            raise ValueError("NUMI_API_URL is required")
        if not token:
            raise ValueError("NUMI_API_TOKEN is required")
        # Trailing slash normalised so f"{base}/mcp/v1/..." is well-formed.
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout = timeout

    def _get(self, path: str) -> object:
        url = f"{self._base}/mcp/v1{path}"
        resp = httpx.get(url, headers=self._headers, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()

    def list_meetings(self) -> object:
        """All meetings in the token's workspace (index rows, newest first)."""
        return self._get("/meetings")

    def get_meeting(self, meeting_id: str) -> object:
        """Full meeting: transcript + summary in one payload."""
        return self._get(f"/meetings/{meeting_id}")

    def get_transcript(self, meeting_id: str) -> object:
        """Diarized transcript (neutral-speaker segments with timings)."""
        return self._get(f"/meetings/{meeting_id}/transcript")

    def get_summary(self, meeting_id: str) -> object:
        """Grounded summary: prose + key topics + action-items + decisions."""
        return self._get(f"/meetings/{meeting_id}/summary")
