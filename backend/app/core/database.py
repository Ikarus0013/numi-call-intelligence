from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


# Async engine + session (used by FastAPI request handlers)
async_engine = create_async_engine(
    settings.database_url.replace("postgresql://", "postgresql+asyncpg://"),
    echo=False,
    pool_pre_ping=True,
)
AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_async_db():
    async with AsyncSessionLocal() as session:
        yield session


# Sync engine + session (used by Alembic migrations, the seed script, and the
# sync FastAPI request handlers that depend on get_db).
#
# NUM-1338: an explicit pool sized against the request concurrency. The API is a
# single uvicorn process (Dockerfile has no --workers) and every route is a sync
# `def`, so each in-flight request occupies one anyio threadpool slot — Starlette
# defaults that pool to 40. We size the DB pool to match that ceiling so a burst
# of concurrent sync handlers can each check out a connection instead of blocking
# on pool checkout (the DoS amplifier in the sweep: the old implicit default was
# 5 + 10 overflow = 15, well below 40, so 15 slow handlers starved every other
# route). 20 base + 20 overflow = 40 max, one per threadpool slot. Postgres
# default max_connections is 100, so a single API process stays well within it.
sync_engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=20,
)
# NUM-1196: expire_on_commit=False, matching AsyncSessionLocal above. Without
# it, db.commit() expires every attribute on loaded ORM objects, so the next
# attribute read (e.g. `return meeting.id` after commit) fires a lazy
# PK-identity reload — a SELECT with no workspace_id filter that the NUM-396
# scope guard would reject with a misleading WorkspaceScopeMissing. No sync
# call site relies on post-commit auto-refresh (server-side defaults are
# populated on INSERT via RETURNING), so this only removes a footgun.
SessionLocal = sessionmaker(
    autocommit=False, autoflush=False, bind=sync_engine, expire_on_commit=False
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
