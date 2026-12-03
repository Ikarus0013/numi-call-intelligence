"""Numi Meetings MCP server (NUM-1066) — read-only, sovereign.

Exposes a workspace's sovereign meeting transcripts and summaries to Claude
(Desktop / claude.ai) as MCP tools, so Ruben can "analyze meetings in Claude"
(NUM-1057 P1, plan §8). Every tool is read-only; the server holds a
``numi_ro_`` API token and calls the ``/mcp/v1`` REST surface — it never writes.

Run (stdio; this is what Claude Desktop spawns):

    NUMI_API_URL=https://<staging-host> \
    NUMI_API_TOKEN=numi_ro_xxx \
    python numi_meetings_mcp.py

Claude Desktop config (claude_desktop_config.json):

    {
      "mcpServers": {
        "numi-meetings": {
          "command": "python",
          "args": ["/abs/path/to/mcp_server/numi_meetings_mcp.py"],
          "env": {
            "NUMI_API_URL": "https://<staging-host>",
            "NUMI_API_TOKEN": "numi_ro_xxx"
          }
        }
      }
    }

Requires the `mcp` SDK (`pip install -r requirements.txt`). The API client
lives in ``client.py`` and is unit-tested without this runtime.
"""

from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP

from client import NumiMeetingsClient

mcp = FastMCP("numi-meetings")


def _client() -> NumiMeetingsClient:
    return NumiMeetingsClient(
        base_url=os.environ.get("NUMI_API_URL", ""),
        token=os.environ.get("NUMI_API_TOKEN", ""),
    )


def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


@mcp.tool()
def list_meetings() -> str:
    """List all meetings the token's workspace can see (newest first).

    Returns a JSON array of {meeting_id, title, status, language, created_at,
    has_summary}. Use a meeting_id from here with the other tools.
    """
    return _dump(_client().list_meetings())


@mcp.tool()
def get_meeting(meeting_id: str) -> str:
    """Get one meeting in full: diarized transcript AND grounded summary.

    Args:
        meeting_id: UUID of the meeting (from list_meetings).
    """
    return _dump(_client().get_meeting(meeting_id))


@mcp.tool()
def get_meeting_transcript(meeting_id: str) -> str:
    """Get only the diarized transcript (neutral-speaker segments + timings).

    Args:
        meeting_id: UUID of the meeting (from list_meetings).
    """
    return _dump(_client().get_transcript(meeting_id))


@mcp.tool()
def get_meeting_summary(meeting_id: str) -> str:
    """Get only the grounded summary: prose, key topics, action-items, decisions.

    Args:
        meeting_id: UUID of the meeting (from list_meetings).
    """
    return _dump(_client().get_summary(meeting_id))


if __name__ == "__main__":
    mcp.run()
