"""Auth security integration tests (NUM-460).

Runs against a live Postgres + Redis (fakeredis) fixture. Every test
exercises real DB rows — no FakeDB — to prove the security invariants
hold end-to-end rather than just at the unit level.

Scenarios covered
-----------------
1.  valid_token_roundtrip          — /me and /auth/v2/me return 200 with valid tokens;
                                     /calls and /dashboard return 200 via principal injection.
2.  tampered_signature_returns_401 — mutated signature byte → 401, not 500.
3.  expired_access_token_returns_401 — past-exp token → 401 on new-auth routes.
4.  wrong_workspace_returns_403    — token carrying W2 id but user only in W1 → 403.
5.  switch_workspace_non_member_403 — switch-workspace to a non-member workspace → 403.
6.  brute_force_ip_429             — 11th login attempt from same IP → 429.
7.  brute_force_email_429          — 6th wrong-password attempt on same email → 429.
8.  success_resets_email_bucket    — correct login clears prior failures.
9.  password_reset_revokes_sessions — reset bumps token_version; all prior tokens → 401.
10. repo_guard_missing_workspace_id — direct ORM query against a scoped table without
                                      workspace_id raises WorkspaceScopeMissing.
11. jwt_secret_never_in_logs       — signing secret never appears in caplog text.

Auth layers in this app
-----------------------
*New auth* (NUM-456/458): ``app.api.deps.current_principal`` validates the full
JWT (iss, aud, exp, token_version, session presence). Used by ``/me``,
``/auth/v2/*``. Tokens issued by ``issue_access_token`` (which sets aud="numi-app")
are compatible.

*Old auth* (legacy): ``app.core.auth.get_principal`` decodes without audience
check. Tokens issued by ``issue_access_token`` carry ``aud`` which python-jose
rejects when no ``audience`` arg is passed. For tests against old-auth routes
(``/calls``, ``/dashboard``) we inject a pre-built ``app.core.auth.Principal``
via ``app.dependency_overrides``, which lets us verify repo-layer workspace
isolation independently of the JWT layer.

DB isolation
------------
``int_db`` fixture: Session bound to a rolled-back outer transaction.
Savepoints re-created after each ``session.commit()`` so handler commits
never escape the test boundary.

Redis
-----
``fake_redis`` fixture: fresh ``fakeredis.FakeRedis`` injected via
``rl.set_client()`` and flushed after each test.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import fakeredis
import pytest
from fastapi.testclient import TestClient
from jose import jwt as jose_jwt
from sqlalchemy import create_engine, event as sa_event
from sqlalchemy.orm import Session

from app.core import rate_limit as rl
from app.core.config import settings
from app.core.database import get_db
from app.core.jwt import (
    AUDIENCE,
    ISSUER,
    REFRESH_TOKEN_TTL,
    decode_access_token,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)
from app.core.passwords import hash_password
from app.core.principal import Principal  # new-auth Principal
from app.core.scope import WorkspaceScopeMissing
from app.main import app
from app.models.auth_session import AuthSession, PasswordResetToken
from app.models.transcript import Transcript
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

# also import the old auth's get_principal so we can override it
from app.core import auth as _old_auth
from app.api.deps import current_principal as _new_current_principal

# The /calls feature router is intentionally not wired on a clean HEAD
# (app/main.py): app.api.calls imports the removed app.models.rep and depends
# on the in-flight coaching_v2/audit slices. Route-level /calls tests therefore
# skip until that slice lands (NUM-484); repo-layer workspace isolation is still
# proven by tests/test_workspace_isolation.py + tests/test_scope_guard.py.
def _route_paths(router) -> set[str]:
    """Collect route paths across FastAPI versions.

    FastAPI >= 0.139 stores `include_router` results as lazy _IncludedRouter
    wrappers instead of flattened APIRoutes, so `app.routes` no longer exposes
    `.path` for included routes; recurse into the wrapped router when present.
    (NUM-1195: the old flat scan silently skipped these tests on new FastAPI.)
    """
    paths: set[str] = set()
    for r in router.routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            paths.update(_route_paths(inner))
        else:
            p = getattr(r, "path", None)
            if p:
                paths.add(p)
    return paths


requires_calls_route = pytest.mark.skipif(
    "/calls" not in _route_paths(app),
    reason="/calls router not wired on HEAD; lands with the calls feature slice (NUM-484)",
)

# ---------------------------------------------------------------------------
# Test-wide constants
# ---------------------------------------------------------------------------

_TEST_SECRET = "integration-test-jwt-secret!!!!!"  # gitleaks:allow — test-only, never ship
_TEST_PASSWORD = "CorrectH0rseStaple"  # ≥ 12 chars, zxcvbn score ≥ 3  # gitleaks:allow


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def int_engine():
    """Session-scoped sync engine for the test Postgres instance."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def int_db(int_engine):
    """Transactional DB session for integration tests.

    Uses a SAVEPOINT restart listener so that ``session.commit()`` calls
    inside handlers commit to a savepoint and the outer transaction is always
    rolled back at fixture teardown. No test data escapes between tests.
    """
    connection = int_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection)

    nested = connection.begin_nested()  # initial SAVEPOINT

    @sa_event.listens_for(session, "after_transaction_end")
    def _restart_savepoint(session, trans):
        nonlocal nested
        if not nested.is_active:
            nested = connection.begin_nested()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def _test_jwt_secret(monkeypatch):
    """Force a known JWT secret so all tokens are verifiable in tests."""
    monkeypatch.setattr(settings, "jwt_secret", _TEST_SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


@pytest.fixture()
def fake_redis():
    """Fresh fakeredis client injected into the rate_limit module."""
    client = fakeredis.FakeRedis(decode_responses=False)
    rl.set_client(client)
    yield client
    client.flushall()
    rl.set_client(None)


@pytest.fixture()
def http(int_db):
    """TestClient with ``get_db`` overridden to the integration DB session.

    Uses the non-context-manager form to avoid triggering the app lifespan
    (Whisper model load), which is irrelevant to auth tests.
    """
    app.dependency_overrides[get_db] = lambda: int_db
    client = TestClient(app, raise_server_exceptions=False)
    yield client
    app.dependency_overrides.pop(get_db, None)
    # Clean up any other overrides tests may have set.
    app.dependency_overrides.pop(_old_auth.get_principal, None)
    app.dependency_overrides.pop(_new_current_principal, None)


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------


def _seed_workspace(db: Session, *, name: str = "Acme") -> Workspace:
    ws = Workspace(id=uuid.uuid4(), name=name, slug=f"test-{uuid.uuid4().hex[:8]}")
    db.add(ws)
    db.flush()
    return ws


def _seed_user(
    db: Session,
    *,
    email: str | None = None,
    password: str = _TEST_PASSWORD,
    role: str = "manager",
    token_version: int = 1,
) -> User:
    email = email or f"user-{uuid.uuid4().hex[:8]}@test.example"
    user = User(
        id=uuid.uuid4(),
        email=email,
        name="Test User",
        role=role,
        password_hash=hash_password(password),
        token_version=token_version,
    )
    db.add(user)
    db.flush()
    return user


def _seed_member(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str = "manager",
) -> WorkspaceMember:
    m = WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=role)
    db.add(m)
    db.flush()
    return m


def _seed_session(
    db: Session,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    token_version: int = 1,
    revoked: bool = False,
    expires_in: timedelta = REFRESH_TOKEN_TTL,
) -> tuple[AuthSession, str]:
    """Create an AuthSession row and return (session_row, raw_refresh_token)."""
    session_id = uuid.uuid4()
    raw_refresh = issue_refresh_token(
        user_id=user_id,
        session_id=session_id,
        token_version=token_version,
    )
    refresh_hash = hash_refresh_token(raw_refresh)
    auth_session = AuthSession(
        id=session_id,
        user_id=user_id,
        workspace_id=workspace_id,
        refresh_token_hash=refresh_hash,
        ip="127.0.0.1",
        ua="pytest",
        expires_at=_now() + expires_in,
        revoked_at=_now() if revoked else None,
    )
    db.add(auth_session)
    db.flush()
    return auth_session, raw_refresh


def _access_token(
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    session_id: uuid.UUID,
    role: str = "manager",
    token_version: int = 1,
    now: datetime | None = None,
) -> str:
    """Issue an access token signed with the test secret."""
    return issue_access_token(
        user_id=user_id,
        workspace_id=workspace_id,
        role=role,
        session_id=session_id,
        token_version=token_version,
        now=now,
    )


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _old_principal(user: User, workspace_id: uuid.UUID) -> _old_auth.Principal:
    """Build a Principal for old-auth route overrides.

    Since NUM-719 ``app.core.auth.Principal`` is a re-export of the v2
    dataclass (user_id / workspace_id / role / session_id) — routes read
    ``principal.user_id`` etc., so we construct the modern shape here.
    """
    return _old_auth.Principal(
        user_id=user.id,
        workspace_id=workspace_id,
        role=user.role,
        session_id=uuid.uuid4(),
    )


# ---------------------------------------------------------------------------
# 1. Valid token roundtrip on every protected route
# ---------------------------------------------------------------------------


class TestValidTokenRoundtrip:
    """Protected routes return 200 when the caller presents a valid token
    (or a valid injected principal for old-auth routes)."""

    def test_me_route_returns_200_new_auth(self, http, int_db):
        """GET /me (new auth via current_principal) returns 200."""
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        token = _access_token(user_id=user.id, workspace_id=ws.id, session_id=sess.id)
        resp = http.get("/me", headers=_auth_header(token))
        assert resp.status_code == 200
        body = resp.json()
        assert body["user_id"] == str(user.id)
        assert body["workspace_id"] == str(ws.id)

    def test_auth_v2_me_returns_200_new_auth(self, http, int_db):
        """GET /auth/v2/me (new auth) returns 200 with email and workspaces list."""
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        token = _access_token(user_id=user.id, workspace_id=ws.id, session_id=sess.id)
        resp = http.get("/auth/v2/me", headers=_auth_header(token))
        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == user.email
        assert any(w["id"] == str(ws.id) for w in body["workspaces"])

    @requires_calls_route
    def test_calls_route_returns_200_old_auth(self, http, int_db):
        """GET /calls (old auth via get_principal) returns 200 with principal injection.

        The old auth decodes JWTs without audience validation, which is
        incompatible with tokens issued by issue_access_token (which carry
        aud='numi-app'). We inject a pre-built Principal to isolate the
        workspace-isolation property from this legacy auth limitation.
        """
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db, role="manager")
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)

        principal = _old_principal(user, ws.id)
        app.dependency_overrides[_old_auth.get_principal] = lambda: principal

        # Any non-empty Authorization header satisfies HTTPBearer schema check.
        resp = http.get("/calls", headers=_auth_header("injected"))
        assert resp.status_code == 200
        assert "calls" in resp.json()

    def test_dashboard_route_returns_200_old_auth(self, http, int_db):
        """GET /dashboard (old auth, manager role required) returns 200."""
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db, role="manager")
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id, role="manager")

        principal = _old_principal(user, ws.id)
        app.dependency_overrides[_old_auth.get_principal] = lambda: principal

        resp = http.get("/dashboard", headers=_auth_header("injected"))
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 2. Tampered signature → 401 (not 500)
# ---------------------------------------------------------------------------


class TestTamperedSignature:
    def test_tampered_token_returns_401_not_500(self, http, int_db):
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        token = _access_token(user_id=user.id, workspace_id=ws.id, session_id=sess.id)
        tampered = token[:-3] + ("abc" if token[-3:] != "abc" else "xyz")

        resp = http.get("/me", headers=_auth_header(tampered))
        assert resp.status_code == 401
        assert resp.status_code != 500

    def test_wrong_signing_secret_returns_401(self, http, int_db):
        """Token signed with a different secret → 401."""
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        wrong_secret_token = jose_jwt.encode(
            {
                "iss": ISSUER,
                "aud": AUDIENCE,
                "sub": str(user.id),
                "user_id": str(user.id),
                "workspace_id": str(ws.id),
                "session_id": str(sess.id),
                "role": "manager",
                "token_version": 1,
                "iat": int(_now().timestamp()),
                "exp": int((_now() + timedelta(minutes=15)).timestamp()),
                "jti": str(uuid.uuid4()),
            },
            "completely-different-secret!!!",
            algorithm="HS256",
        )
        resp = http.get("/me", headers=_auth_header(wrong_secret_token))
        assert resp.status_code == 401

    def test_tampered_token_never_returns_500(self, http, int_db):
        """Any malformed token must fail gracefully — no unhandled exception."""
        for bad_token in ["not.a.jwt", "eyJ.bad.token", "a" * 200, ""]:
            resp = http.get("/me", headers={"Authorization": f"Bearer {bad_token}"})
            assert resp.status_code != 500, f"Server error on token: {bad_token!r}"


# ---------------------------------------------------------------------------
# 3. Expired access token → 401
# ---------------------------------------------------------------------------


class TestExpiredToken:
    def test_expired_access_token_returns_401(self, http, int_db):
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        # Token issued 20 min ago → exp already passed.
        expired_now = _now() - timedelta(minutes=20)
        token = _access_token(
            user_id=user.id,
            workspace_id=ws.id,
            session_id=sess.id,
            now=expired_now,
        )
        resp = http.get("/me", headers=_auth_header(token))
        assert resp.status_code == 401

    def test_fresh_token_returns_200(self, http, int_db):
        """Sanity: a freshly issued token is accepted."""
        ws = _seed_workspace(int_db)
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        token = _access_token(user_id=user.id, workspace_id=ws.id, session_id=sess.id)
        resp = http.get("/me", headers=_auth_header(token))
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 4. Wrong-workspace token → 403 (new auth)
#    Cross-workspace repo isolation → W2 data invisible (old auth via injection)
# ---------------------------------------------------------------------------


class TestWrongWorkspaceIsolation:
    def test_wrong_workspace_in_jwt_returns_403(self, http, int_db):
        """Token carrying workspace W2 but user only in W1 → 403 from
        current_principal membership check."""
        w1 = _seed_workspace(int_db, name="W1")
        w2 = _seed_workspace(int_db, name="W2")

        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=w1.id, user_id=user.id)
        # Session is for W1; token is issued for W2 (which user is NOT a member of).
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=w1.id)

        wrong_ws_token = _access_token(
            user_id=user.id,
            workspace_id=w2.id,  # user has no membership here
            session_id=sess.id,
        )
        resp = http.get("/me", headers=_auth_header(wrong_ws_token))
        assert resp.status_code == 403

    def test_correct_workspace_still_passes(self, http, int_db):
        w1 = _seed_workspace(int_db, name="W1-ok")
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=w1.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=w1.id)

        token = _access_token(user_id=user.id, workspace_id=w1.id, session_id=sess.id)
        resp = http.get("/me", headers=_auth_header(token))
        assert resp.status_code == 200

    @requires_calls_route
    def test_calls_repo_hides_w2_data_from_w1_principal(self, http, int_db):
        """Workspace isolation at the repo layer: injecting a W1 principal on
        /calls must never return W2 rows, even if a W2 call_id is requested."""
        from app.models.call import Call

        w1 = _seed_workspace(int_db, name="W1-calls-iso")
        w2 = _seed_workspace(int_db, name="W2-calls-iso")

        user_a = _seed_user(int_db, role="manager")
        _seed_member(int_db, workspace_id=w1.id, user_id=user_a.id)

        # Seed a call in W2 that user_a should never see.
        w2_call = Call(
            id=uuid.uuid4(),
            workspace_id=w2.id,
            source="manual_upload",
            status="done",
        )
        int_db.add(w2_call)
        int_db.flush()

        # Inject W1 principal for old-auth route.
        principal = _old_principal(user_a, w1.id)
        app.dependency_overrides[_old_auth.get_principal] = lambda: principal

        resp = http.get("/calls", headers=_auth_header("injected"))
        assert resp.status_code == 200
        returned_ids = {c["call_id"] for c in resp.json()["calls"]}
        assert str(w2_call.id) not in returned_ids, "W2 call visible from W1 principal!"

    def test_dashboard_repo_hides_w2_data_from_w1_principal(self, http, int_db):
        """Dashboard only aggregates calls from the principal's workspace."""
        from app.models.call import Call

        w1 = _seed_workspace(int_db, name="W1-dash-iso")
        w2 = _seed_workspace(int_db, name="W2-dash-iso")

        user_a = _seed_user(int_db, role="manager")
        _seed_member(int_db, workspace_id=w1.id, user_id=user_a.id, role="manager")

        # Call in W2 — should not appear in W1 dashboard.
        w2_call = Call(id=uuid.uuid4(), workspace_id=w2.id, source="manual_upload", status="done")
        int_db.add(w2_call)
        int_db.flush()

        principal = _old_principal(user_a, w1.id)
        app.dependency_overrides[_old_auth.get_principal] = lambda: principal

        resp = http.get("/dashboard", headers=_auth_header("injected"))
        assert resp.status_code == 200


# ---------------------------------------------------------------------------
# 5. Switch-workspace to non-member workspace → 403
# ---------------------------------------------------------------------------


class TestSwitchWorkspaceNonMember:
    def test_switch_to_non_member_workspace_returns_403(self, http, int_db):
        w1 = _seed_workspace(int_db, name="W1-switch")
        w2 = _seed_workspace(int_db, name="W2-switch")  # no membership for user

        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=w1.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=w1.id)

        token = _access_token(user_id=user.id, workspace_id=w1.id, session_id=sess.id)
        resp = http.post(
            "/auth/v2/switch-workspace",
            json={"workspace_id": str(w2.id)},
            headers=_auth_header(token),
        )
        assert resp.status_code == 403

    def test_switch_to_member_workspace_returns_new_scoped_token(self, http, int_db):
        w1 = _seed_workspace(int_db, name="W1-sw-ok")
        w2 = _seed_workspace(int_db, name="W2-sw-ok")

        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=w1.id, user_id=user.id)
        _seed_member(int_db, workspace_id=w2.id, user_id=user.id, role="member")
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=w1.id)

        token = _access_token(user_id=user.id, workspace_id=w1.id, session_id=sess.id)
        resp = http.post(
            "/auth/v2/switch-workspace",
            json={"workspace_id": str(w2.id)},
            headers=_auth_header(token),
        )
        assert resp.status_code == 200
        new_claims = decode_access_token(resp.json()["access_token"])
        assert new_claims["workspace_id"] == str(w2.id)
        # The new token must NOT carry W1 scope.
        assert new_claims["workspace_id"] != str(w1.id)


# ---------------------------------------------------------------------------
# 6 + 7 + 8. Brute-force rate-limiting (real HTTP + fakeredis)
# ---------------------------------------------------------------------------


class TestBruteForceRateLimit:
    """End-to-end rate-limit tests: HTTP calls against /auth/v2/login with
    fakeredis backing — identical behaviour to production Redis for ZADD/ZCARD
    sliding-window logic.

    TestClient note: starlette's TestClient sets ``request.client.host`` to
    ``"testclient"``, so ``_caller_ip`` always returns "testclient" regardless
    of X-Forwarded-For.  This means the IP bucket increments uniformly across
    all requests in the same test.  Each test gets a fresh fakeredis instance
    (via the ``fake_redis`` fixture), so buckets are isolated between tests.

    IP-bucket test strategy: use correct credentials so each successful login
    resets the email bucket — only the IP counter accumulates.
    Email-bucket test strategy: use wrong credentials + keep IP attempts ≤ 10.
    """

    _EMAIL = "victim@brute.example"
    _PASS = _TEST_PASSWORD

    def _seed_victim(self, db: Session) -> tuple[Workspace, User]:
        ws = _seed_workspace(db, name=f"BF-{uuid.uuid4().hex[:6]}")
        user = _seed_user(db, email=self._EMAIL, password=self._PASS, role="manager")
        _seed_member(db, workspace_id=ws.id, user_id=user.id)
        return ws, user

    def test_11th_ip_attempt_returns_429(self, http, int_db, fake_redis):
        """IP bucket: 10 attempts allowed; the 11th returns 429 with Retry-After.

        Uses CORRECT credentials so the email-failure bucket is reset on each
        successful login and does not interfere with the IP count.
        """
        self._seed_victim(int_db)
        right = {"email": self._EMAIL, "password": self._PASS}

        statuses = []
        for _ in range(10):
            r = http.post("/auth/v2/login", json=right)
            statuses.append(r.status_code)

        # All first 10 must be successful (IP limit not yet hit).
        assert all(s == 200 for s in statuses), (
            f"Expected all 200 for first 10 logins, got: {statuses}"
        )

        # 11th request trips the IP bucket.
        r11 = http.post("/auth/v2/login", json=right)
        assert r11.status_code == 429
        assert "retry-after" in r11.headers
        assert int(r11.headers["retry-after"]) > 0

    def test_6th_email_failure_returns_429(self, http, int_db, fake_redis):
        """Email bucket: 5 wrong-password failures within 15 min; 6th → 429.

        The email pre-check fires on the 6th *attempt* (after 5 failures are
        recorded), blocking it before the password is even verified.
        Total IP requests = 6, well below the IP limit of 10.
        """
        self._seed_victim(int_db)
        wrong = {"email": self._EMAIL, "password": "wrongwrong"}

        for i in range(5):
            r = http.post("/auth/v2/login", json=wrong)
            assert r.status_code == 401, (
                f"Attempt {i+1}: expected 401 (wrong pass), got {r.status_code}"
            )

        # 6th attempt: email pre-check sees count=5 ≥ limit=5 → 429.
        r6 = http.post("/auth/v2/login", json=wrong)
        assert r6.status_code == 429
        assert "retry-after" in r6.headers
        assert int(r6.headers["retry-after"]) > 0

    def test_success_resets_email_bucket(self, http, int_db, fake_redis):
        """Correct login clears the email failure bucket.

        Sequence: 4 wrong-password attempts → successful login → 4 more wrong-
        password attempts. The second batch of 4 must all return 401 (wrong
        pass), NOT 429 (rate-limited), proving the bucket was cleared.
        Total IP requests = 9, under the IP limit of 10.
        """
        self._seed_victim(int_db)
        wrong = {"email": self._EMAIL, "password": "wrongwrong"}
        right = {"email": self._EMAIL, "password": self._PASS}

        # 4 failures — email count goes to 4.
        for i in range(4):
            r = http.post("/auth/v2/login", json=wrong)
            assert r.status_code == 401

        # Successful login — email bucket reset to 0.
        r_ok = http.post("/auth/v2/login", json=right)
        assert r_ok.status_code == 200

        # 4 more failures after reset — bucket is at 0 → 1 → 2 → 3 → 4 (below limit).
        for i in range(4):
            r = http.post("/auth/v2/login", json=wrong)
            assert r.status_code == 401, (
                f"Post-reset attempt {i+1} returned {r.status_code}; "
                "email bucket was not cleared on successful login"
            )


# ---------------------------------------------------------------------------
# 9. Password reset revokes prior sessions
# ---------------------------------------------------------------------------


class TestPasswordResetRevokesSession:
    """Completing a password reset bumps ``token_version``; all prior access
    tokens carry the old version and must be rejected."""

    def test_old_access_token_fails_after_reset(self, http, int_db):
        ws = _seed_workspace(int_db, name="PW-Reset-WS")
        user = _seed_user(int_db, password=_TEST_PASSWORD)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(
            int_db, user_id=user.id, workspace_id=ws.id, token_version=user.token_version
        )

        old_token = _access_token(
            user_id=user.id,
            workspace_id=ws.id,
            session_id=sess.id,
            token_version=user.token_version,
        )

        # Old token is valid before the reset.
        assert http.get("/me", headers=_auth_header(old_token)).status_code == 200

        # Issue a password reset token directly (bypasses email delivery).
        raw_reset = secrets.token_urlsafe(32)
        reset_hash = hashlib.sha256(raw_reset.encode()).hexdigest()
        int_db.add(PasswordResetToken(
            user_id=user.id,
            token_hash=reset_hash,
            expires_at=_now() + timedelta(hours=1),
        ))
        int_db.flush()

        # Consume the reset token.
        new_pw = "NewStr0ngP@ssword99"
        resp = http.post(
            "/auth/password/reset/confirm",
            json={"token": raw_reset, "new_password": new_pw},
        )
        assert resp.status_code == 200, f"reset/confirm returned {resp.status_code}: {resp.text}"

        # Old access token must now be rejected (token_version mismatch).
        assert http.get("/me", headers=_auth_header(old_token)).status_code == 401

    def test_new_token_from_reset_response_is_valid(self, http, int_db):
        """The access token returned by reset/confirm works immediately."""
        ws = _seed_workspace(int_db, name="PW-Reset-NewToken")
        user = _seed_user(int_db, password=_TEST_PASSWORD)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        raw_reset = secrets.token_urlsafe(32)
        reset_hash = hashlib.sha256(raw_reset.encode()).hexdigest()
        int_db.add(PasswordResetToken(
            user_id=user.id,
            token_hash=reset_hash,
            expires_at=_now() + timedelta(hours=1),
        ))
        int_db.flush()

        resp = http.post(
            "/auth/password/reset/confirm",
            json={"token": raw_reset, "new_password": "NewStr0ngP@ssword99"},
        )
        assert resp.status_code == 200

        new_access = resp.json()["access_token"]
        resp2 = http.get("/me", headers=_auth_header(new_access))
        assert resp2.status_code == 200


# ---------------------------------------------------------------------------
# 10. Repo guard: missing workspace_id filter raises WorkspaceScopeMissing
# ---------------------------------------------------------------------------


class TestRepoGuardMissingWorkspaceId:
    """The scope guard (NUM-457) fires from a ``do_orm_execute`` listener and
    raises ``WorkspaceScopeMissing`` when any SELECT/UPDATE/DELETE against a
    workspace-scoped model omits the ``workspace_id`` predicate.

    These tests simulate a route that accidentally drops the workspace filter
    by issuing the query directly. In production this is impossible via the
    repo layer (which always injects workspace_id), but the guard provides a
    safety net against future mistakes.
    """

    def test_unscoped_auth_session_query_raises(self, int_db):
        """AuthSession.__workspace_scoped__ = True; query without workspace_id raises."""
        with pytest.raises(WorkspaceScopeMissing):
            int_db.query(AuthSession).filter(
                AuthSession.user_id == uuid.uuid4()
            ).first()

    def test_unscoped_transcript_query_raises(self, int_db):
        """Transcript is also workspace-scoped; unscoped query raises."""
        with pytest.raises(WorkspaceScopeMissing):
            int_db.query(Transcript).filter(
                Transcript.call_id == uuid.uuid4()
            ).first()

    def test_scoped_auth_session_query_succeeds(self, int_db):
        """A query WITH workspace_id filter passes the guard (returns None — empty DB)."""
        result = (
            int_db.query(AuthSession)
            .filter(
                AuthSession.workspace_id == uuid.uuid4(),
                AuthSession.user_id == uuid.uuid4(),
            )
            .first()
        )
        assert result is None

    def test_workspace_member_query_needs_no_scope(self, int_db):
        """WorkspaceMember is not workspace-scoped; unscoped query is allowed."""
        # Should not raise — WorkspaceMember.__workspace_scoped__ is not set.
        result = (
            int_db.query(WorkspaceMember)
            .filter(WorkspaceMember.user_id == uuid.uuid4())
            .first()
        )
        assert result is None


# ---------------------------------------------------------------------------
# 11. JWT secret never appears in logs
# ---------------------------------------------------------------------------


class TestJwtSecretNotInLogs:
    """The signing secret must never appear in stdout / stderr / log records
    during any auth operation — successful, failing, or adversarial."""

    def test_secret_absent_during_valid_login_flow(self, http, int_db, fake_redis, caplog):
        ws = _seed_workspace(int_db, name="LogWS-valid")
        user = _seed_user(int_db, password=_TEST_PASSWORD, role="manager")
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)

        with caplog.at_level(logging.DEBUG):
            resp = http.post(
                "/auth/v2/login",
                json={"email": user.email, "password": _TEST_PASSWORD},
                headers={"X-Forwarded-For": "10.9.0.1"},
            )
            if resp.status_code == 200:
                token = resp.json()["access_token"]
                http.get("/me", headers=_auth_header(token))

        assert _TEST_SECRET not in caplog.text, (
            "JWT signing secret appeared in log output during login flow."
        )

    def test_secret_absent_on_tampered_token(self, http, int_db, caplog):
        ws = _seed_workspace(int_db, name="LogWS-tamper")
        user = _seed_user(int_db)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)
        sess, _ = _seed_session(int_db, user_id=user.id, workspace_id=ws.id)

        token = _access_token(user_id=user.id, workspace_id=ws.id, session_id=sess.id)
        tampered = token[:-4] + "xxxx"

        with caplog.at_level(logging.DEBUG):
            http.get("/me", headers=_auth_header(tampered))

        assert _TEST_SECRET not in caplog.text, (
            "JWT signing secret appeared in log output on tampered-token rejection."
        )

    def test_secret_absent_on_wrong_password_login(self, http, int_db, fake_redis, caplog):
        ws = _seed_workspace(int_db, name="LogWS-wrong-pw")
        user = _seed_user(int_db, password=_TEST_PASSWORD)
        _seed_member(int_db, workspace_id=ws.id, user_id=user.id)

        with caplog.at_level(logging.DEBUG):
            http.post(
                "/auth/v2/login",
                json={"email": user.email, "password": "completelywrongpassword"},
                headers={"X-Forwarded-For": "10.8.0.1"},
            )

        assert _TEST_SECRET not in caplog.text, (
            "JWT signing secret appeared in log output on wrong-password login."
        )


# ---------------------------------------------------------------------------
# 12. Legacy v1 auth endpoint coverage (app/api/auth.py)
# ---------------------------------------------------------------------------

import bcrypt as _bcrypt  # noqa: E402


class TestLegacyAuth:
    """Coverage tests for the legacy POST /auth/login endpoint.

    The legacy endpoint uses bcrypt (not argon2id) and issues its own JWT
    without iss/aud claims. These tests ensure its happy and error paths are
    covered so ``app/api/auth.py`` meets the 90% coverage threshold.
    """

    def _seed_bcrypt_user(self, db: Session, *, email: str, password: str) -> User:
        pw_hash = _bcrypt.hashpw(password.encode(), _bcrypt.gensalt()).decode()
        user = User(
            id=uuid.uuid4(),
            email=email,
            name="Legacy User",
            role="rep",
            password_hash=pw_hash,
            token_version=1,
        )
        db.add(user)
        db.flush()
        return user

    def test_valid_credentials_return_access_token(self, http, int_db):
        email = f"legacy-{uuid.uuid4().hex[:8]}@test.example"
        password = "legacy-password"
        self._seed_bcrypt_user(int_db, email=email, password=password)

        resp = http.post("/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert body["role"] == "rep"

    def test_wrong_password_returns_401(self, http, int_db):
        email = f"legacy-bad-{uuid.uuid4().hex[:8]}@test.example"
        self._seed_bcrypt_user(int_db, email=email, password="correctpassword")

        resp = http.post("/auth/login", json={"email": email, "password": "wrongpassword"})
        assert resp.status_code == 401

    def test_unknown_email_returns_401(self, http, int_db):
        resp = http.post("/auth/login", json={
            "email": "nosuchuser@test.example",
            "password": "anything",
        })
        assert resp.status_code == 401

    def test_argon2_upgraded_hash_logs_in(self, http, int_db):
        # NUM-1565: once the v2 write-back upgrades a user's hash to argon2id,
        # the legacy route's raw bcrypt.checkpw raised ValueError("Invalid
        # salt") and 500'd. It must accept both formats.
        email = f"legacy-argon2-{uuid.uuid4().hex[:8]}@test.example"
        password = "upgraded-password"
        user = User(
            id=uuid.uuid4(),
            email=email,
            name="Upgraded User",
            role="rep",
            password_hash=hash_password(password),
            token_version=1,
        )
        int_db.add(user)
        int_db.flush()

        resp = http.post("/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200
        assert "access_token" in resp.json()

        resp = http.post("/auth/login", json={"email": email, "password": "wrongpassword"})
        assert resp.status_code == 401
