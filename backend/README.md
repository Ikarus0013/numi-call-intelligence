# CC Intelligence — Backend

Cold calling AI coaching engine. Transcription via faster-whisper (self-hosted), AI coaching via Claude API, HubSpot Dials integration, manager and rep views.

## Stack

- **FastAPI** — REST API
- **PostgreSQL 16** — Primary database
- **MinIO** — Audio file object storage
- **Alembic** — Database migrations
- **faster-whisper** — Self-hosted transcription
- **Anthropic Claude** — AI coaching feedback

## Setup

```bash
# 1. Clone and enter the backend directory
cd cc-intelligence/backend

# 2. Copy environment file
cp .env.example .env

# 3. Fill in your secrets in .env (Claude API key, HubSpot secret, JWT secret)

# 4. Start all services
make dev
```

## Makefile Commands

| Command              | Description                              |
| -------------------- | ---------------------------------------- |
| `make dev`           | Build and start all Docker services      |
| `make dev-detach`    | Start in background                      |
| `make down`          | Stop all services                        |
| `make migrate`       | Run pending Alembic migrations           |
| `make migrate-create name=my_migration` | Create a new migration |
| `make test`          | Run pytest inside the API container      |
| `make logs`          | Tail API logs                            |
| `make shell`         | Open bash inside the API container       |

## Health Check

```
GET /health → {"status": "ok"}
```

## Project Structure

```
backend/
├── app/
│   ├── api/          # Route handlers
│   ├── core/         # Config, DB session, security
│   ├── models/       # SQLAlchemy ORM models
│   ├── schemas/      # Pydantic request/response schemas
│   └── services/     # Business logic
├── alembic/          # Database migrations
├── tests/            # Pytest tests
├── docker-compose.yml
├── Dockerfile
├── Makefile
└── pyproject.toml
```

## Services

| Service | Local Port | Description          |
| ------- | ---------- | -------------------- |
| API     | 8000       | FastAPI application  |
| DB      | 5432       | PostgreSQL 16        |
| Storage | 9000       | MinIO (S3-compatible)|
| MinIO UI| 9001       | MinIO console        |
