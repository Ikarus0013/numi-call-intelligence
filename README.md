# Numi Call Intelligence

The sales call intelligence platform behind [Numi](https://numigtm.com): call scoring, coaching, QM scorecards, and meeting summaries for B2B sales teams, with an EU-sovereign deployment posture (self-hosted transcription and embeddings, EU-hosted LLMs).

Numi the company has shut down. This repo is a snapshot of the platform, published as open source under the MIT license. The full story is at [numigtm.com](https://numigtm.com).

## Layout

| Directory | What it is |
|---|---|
| `backend/` | FastAPI backend: auth, call/meeting pipeline, scoring, coaching, QM scorecards, evals |
| `frontend/` | Next.js app: rep and manager views, meeting workmat, settings |
| `mcp_server/` | Read-only MCP server exposing meeting data to AI assistants |
| `vexa-adapter/` | Ingestion glue that pulls meeting-bot transcripts from a [Vexa](https://github.com/Vexa-ai/vexa) deployment into the backend |

## Stack

- Backend: Python, FastAPI, SQLAlchemy, Postgres; faster-whisper transcription; Claude / EU-hosted OSS models for coaching and summaries; bge-m3 embeddings via TEI
- Frontend: Next.js (App Router), TypeScript, Tailwind; Playwright e2e; Vitest
- Both ship Dockerfiles; `backend/docker-compose.yml` runs a local dev stack

## Run it locally

```bash
# backend
cd backend && docker compose up -d db && pip install -r requirements.txt
uvicorn app.main:app --reload

# frontend
cd frontend && npm install && npm run dev
```

See `backend/README.md` and `frontend/` configs for environment variables. All model endpoints are configured via env vars; nothing phones home.

## Notes on this snapshot

Published with fresh history. The private eval corpora (fixtures derived from real anonymized calls and podcast excerpts) were removed for privacy, along with the tests pinned to them; the eval runners and scoring code remain as reference. Demo names, seed credentials, and infrastructure references were replaced with placeholders.

## License

MIT, see [LICENSE](LICENSE).
