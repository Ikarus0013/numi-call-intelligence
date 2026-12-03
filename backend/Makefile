.PHONY: dev migrate seed test lint

dev:
	docker compose up --build

dev-detach:
	docker compose up --build -d

down:
	docker compose down

migrate:
	docker compose exec api alembic upgrade head

migrate-create:
	docker compose exec api alembic revision --autogenerate -m "$(name)"

seed:
	docker compose exec api python scripts/seed.py

test:
	docker compose exec api pytest tests/ -v

lint:
	ruff check app/ && ruff format --check app/

shell:
	docker compose exec api bash

logs:
	docker compose logs -f api
