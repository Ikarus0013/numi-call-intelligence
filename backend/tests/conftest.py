"""pytest fixtures for cc-intelligence backend tests.

Provides database session management and workspace/user seeding so
integration tests can run against a real Postgres instance.

Usage
-----
Tests that need a seeded workspace + user can depend on ``auth_seed``:

    def test_something(auth_seed):
        workspace, user, member = auth_seed
        assert workspace.slug.startswith("test-")
"""

import os

# NUM-872: tests must never talk to external services, even when run against
# a real .env (docker exec into the api container, worktree with .env copied
# in). conftest is imported before any app module, and load_dotenv() never
# overrides pre-set env vars, so blanking these here wins over .env. The
# autouse fixtures below are the per-test backstop in case an app module was
# already imported by an earlier plugin.
os.environ["LOOPS_API_KEY"] = ""
os.environ["SENTRY_DSN_BACKEND"] = ""
# NUM-1520: the legacy sales routers are unmounted by default
# (SALES_SURFACE_ENABLED=false), which would 404 every sales-surface suite
# (test_calls, test_dashboard, …). Those suites exercise the flag-ON product —
# that IS the reversibility contract — so tests run with the flag on.
# setdefault so an explicit env override still wins;
# test_sales_surface_flag.py builds a flag-off app in a subprocess.
os.environ.setdefault("SALES_SURFACE_ENABLED", "true")

import uuid
import pytest
import bcrypt as _bcrypt

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember


# ---------------------------------------------------------------------------
# Analytics mock (NUM-603 Done-when: "no events fire in test suite")
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _mock_analytics(monkeypatch):
    """Force the posthog SDK into disabled mode for every test.

    Empty POSTHOG_API_KEY already puts the SDK in disabled mode at import
    time, but this fixture is the belt-and-braces guarantee that a leaked
    key in CI can never produce real PostHog traffic. test_analytics.py
    patches ``posthog.disabled`` per-test when it needs to exercise the
    capture path, which overrides this for the duration of those tests.
    """
    import posthog as _posthog

    monkeypatch.setattr(_posthog, "disabled", True, raising=False)
    yield


# ---------------------------------------------------------------------------
# Loops mock (NUM-872: test runs must never send real transactional email)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _mock_email_loops(monkeypatch):
    """Blank the Loops API key for every test so the sender stays in no-op mode.

    The suite was written assuming LOOPS_API_KEY is empty, but the local
    test recipes run against a real .env (docker exec into the api
    container, or a worktree with .env copied in), which fired hundreds of
    real verify/reset emails at example.com addresses. test_email_loops.py
    sets ``settings.loops_api_key`` per-test (with httpx.post mocked) when
    it exercises the send path, which overrides this for those tests.
    """
    monkeypatch.setattr(settings, "loops_api_key", "")
    yield


# ---------------------------------------------------------------------------
# Session fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def db_engine():
    """Synchronous engine pointed at the test / local Postgres."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(db_engine):
    """Transactional test session — rolls back after each test."""
    connection = db_engine.connect()
    transaction = connection.begin()
    TestSession = sessionmaker(bind=connection, autocommit=False, autoflush=False)
    session = TestSession()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


# ---------------------------------------------------------------------------
# Auth seed fixture: workspace + user + membership
# ---------------------------------------------------------------------------

@pytest.fixture()
def auth_seed(db_session: Session):
    """Create a workspace, a rep user, and a workspace_member row.

    Yields
    ------
    tuple[Workspace, User, WorkspaceMember]
        The created objects, all flushed but not committed (rolled back
        automatically when the test finishes).
    """
    uid = uuid.uuid4()
    slug = f"test-{uid.hex[:8]}"

    workspace = Workspace(
        id=uuid.uuid4(),
        name="Test Workspace",
        slug=slug,
        consent_attested=True,
        consent_copy_version="2026-05-v1",
    )
    db_session.add(workspace)

    user = User(
        id=uuid.uuid4(),
        email=f"testuser-{uid.hex[:8]}@example.com",
        name="Test User",
        role="rep",
        password_hash=_bcrypt.hashpw(b"testpass123", _bcrypt.gensalt()).decode(),
        token_version=1,
    )
    db_session.add(user)

    db_session.flush()  # populate IDs before creating membership

    member = WorkspaceMember(
        workspace_id=workspace.id,
        user_id=user.id,
        role="member",
    )
    db_session.add(member)
    db_session.flush()

    yield workspace, user, member
    # rollback happens automatically via db_session fixture
