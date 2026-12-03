# Numi Meetings — read-only MCP server + API (NUM-1066)

Sovereign, **read-only** access to a workspace's meeting transcripts and
summaries — over plain REST *and* as MCP tools for Claude. This is the
"analyze meetings in Claude" edge for NUM-1057 (P1, plan §8): Numi transcribes
and summarizes on the sovereign Hetzner stack, and this surface hands those
artifacts to whatever tool the customer already uses.

Two ways in, one credential:

- **REST API** — `GET /mcp/v1/...`, authenticated by a `numi_ro_` bearer token.
- **MCP server** — `numi_meetings_mcp.py`, a thin stdio bridge Claude Desktop
  spawns; it holds the same token and wraps the REST surface as tools.

Everything is read-only by construction: the token mints a `mcp_readonly`
principal, and the surface exposes GET routes only. There is no write path.

---

## Auth: read-only API tokens

A `numi_ro_` token is a long-lived, workspace-scoped, read-only bearer
credential. Only its SHA-256 hash is stored server-side — the plaintext is
shown once at mint time.

Mint one (on staging, inside the api container):

```bash
docker compose exec -T api python scripts/mint_meeting_api_token.py \
    --workspace-name "Acme Demo" --name "QA / Claude"
# -> prints:  numi_ro_xxxxxxxxxxxxxxxxxxxxxxx   (copy it now)
```

List / revoke:

```bash
python scripts/mint_meeting_api_token.py --list   --workspace-name "Acme Demo"
python scripts/mint_meeting_api_token.py --revoke <token-id>
```

Present it as `Authorization: Bearer numi_ro_...`.

---

## REST API

Base: `https://<staging-host>/mcp/v1`

| Method & path                          | Returns |
|----------------------------------------|---------|
| `GET /meetings`                        | Array of index rows: `{meeting_id, title, status, language, created_at, has_summary}`, newest first. |
| `GET /meetings/{id}`                   | Full meeting: `{meeting_id, title, status, language, created_at, segments, summary}`. |
| `GET /meetings/{id}/transcript`        | `{meeting_id, title, status, language, segments[]}` — diarized, neutral-speaker segments (`start, end, speaker, text`). |
| `GET /meetings/{id}/summary`           | `{meeting_id, title, status, language, summary, key_topics[], action_items[], decisions[]}` — grounded, injection-filtered. |

Auth failures return `401` with `WWW-Authenticate: Bearer`; a meeting outside
the token's workspace (or absent) returns `404`. A token only ever sees its own
workspace's meetings.

### curl example (the QA one-liner)

```bash
TOKEN=numi_ro_xxxxxxxxxxxxxxxxxxxxxxx
HOST=https://<staging-host>

# 1. find a meeting
curl -s -H "Authorization: Bearer $TOKEN" "$HOST/mcp/v1/meetings" | jq '.[0]'

# 2. read its grounded summary
MID=$(curl -s -H "Authorization: Bearer $TOKEN" "$HOST/mcp/v1/meetings" | jq -r '.[0].meeting_id')
curl -s -H "Authorization: Bearer $TOKEN" "$HOST/mcp/v1/meetings/$MID/summary" | jq
```

---

## MCP server

### Tool schema

| Tool | Args | Returns (JSON string) |
|------|------|------------------------|
| `list_meetings` | — | Array of meeting index rows. |
| `get_meeting` | `meeting_id: string` | Full meeting (transcript + summary). |
| `get_meeting_transcript` | `meeting_id: string` | Transcript segments only. |
| `get_meeting_summary` | `meeting_id: string` | Summary: prose, key_topics, action_items, decisions. |

### Install & configure (Claude Desktop)

```bash
pip install -r mcp_server/requirements.txt
```

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "numi-meetings": {
      "command": "python",
      "args": ["/abs/path/to/cc-intelligence/mcp_server/numi_meetings_mcp.py"],
      "env": {
        "NUMI_API_URL": "https://<staging-host>",
        "NUMI_API_TOKEN": "numi_ro_xxxxxxxxxxxxxxxxxxxxxxx"
      }
    }
  }
}
```

Restart Claude Desktop, then ask: *"List my Numi meetings and summarize the most
recent one's decisions."* Claude calls `list_meetings` then
`get_meeting_summary` and reasons over the sovereign artifacts — nothing leaves
the workspace but the caller's own transcript text.

---

## Sovereignty note

The transcript and summary are produced on the sovereign stack (Whisper +
Hetzner Gemma, NUM-1064). This surface only *reads* them. When Claude consumes
the output, the meeting content does travel to Anthropic — that is the
customer's explicit choice to "analyze in Claude", not a Numi default. The same
data is equally available over plain REST to a fully on-prem tool.
