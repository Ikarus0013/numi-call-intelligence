"""Tests for the desktop OAuth flow (NUM-1466).

Two surfaces:

  /auth/google/start?client=desktop  — 302s straight to Google, binding the
      desktop state nonce + PKCE challenge into the signed state (FakeDB, no
      real Postgres needed).
  /auth/google/callback (desktop state) — mints a single-use one-time code and
      serves an HTML hand-back page that location.replace()s to
      numi://auth/callback?code=...&state=<nonce> (NUM-1471; FakeDB).
  POST /api/auth/desktop/exchange — swaps {code, code_verifier} for a session,
      validating single-use + TTL + PKCE (real Postgres, hits the actual table
      + SELECT FOR UPDATE + commit).

The exchange tests need a migrated DB (DATABASE_URL); the start/callback tests
run purely in-process against a FakeDB, mirroring test_auth_google.py.
"""
from __future__ import annotations

import base64
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.auth_google import _build_state_token, _now
from app.core.config import settings
from app.core.database import get_db
from app.main import app
from app.models.desktop_auth_code import (
    RESULT_ONBOARDING,
    RESULT_SESSION,
    DesktopAuthCode,
)
from app.models.user import User
from app.models.workspace import Workspace, WorkspaceMember

# Reuse the FakeDB harness from the sibling suite (call-order aware).
from tests.test_auth_google import FakeDB

_SECRET = "test-jwt-secret-32bytes!!!!!!!"

client = TestClient(app, follow_redirects=False)


# ---------------------------------------------------------------------------
# PKCE helpers
# ---------------------------------------------------------------------------


def _verifier() -> str:
    return base64.urlsafe_b64encode(b"\x11" * 32).rstrip(b"=").decode("ascii")


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _google_http_mocks(userinfo: dict | None = None):
    token_resp = MagicMock()
    token_resp.status_code = 200
    token_resp.json.return_value = {"access_token": "goog-at"}
    info = userinfo or {
        "sub": "goog-desktop-1",
        "email": "desk@example.com",
        "email_verified": True,
        "name": "Desk",
    }
    userinfo_resp = MagicMock()
    userinfo_resp.status_code = 200
    userinfo_resp.json.return_value = info
    return token_resp, userinfo_resp


def _patch_google_http(token_resp, userinfo_resp):
    """Context manager patching httpx.Client for the callback's two calls."""
    mock_cls = patch("app.api.auth_google.httpx.Client")
    m = mock_cls.start()

    ctx1 = MagicMock()
    ctx1.__enter__ = MagicMock(return_value=ctx1)
    ctx1.__exit__ = MagicMock(return_value=False)
    ctx1.post.return_value = token_resp

    ctx2 = MagicMock()
    ctx2.__enter__ = MagicMock(return_value=ctx2)
    ctx2.__exit__ = MagicMock(return_value=False)
    ctx2.get.return_value = userinfo_resp

    m.side_effect = [ctx1, ctx2]
    return mock_cls


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _use_test_secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "desktop_oauth_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-client-secret")
    monkeypatch.setattr(settings, "app_base_url", "http://localhost:8000")
    monkeypatch.setattr(settings, "frontend_url", "http://localhost:3000")
    monkeypatch.setattr(settings, "desktop_redirect_uri", "numi://auth/callback")
    # Signup open so brand-new desktop users are created (mirrors web).
    monkeypatch.setenv("SIGNUP_MODE", "open")


def _use_db(db: FakeDB) -> None:
    app.dependency_overrides[get_db] = lambda: db


# ===========================================================================
# /auth/google/start?client=desktop
# ===========================================================================


def test_start_desktop_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "desktop_oauth_enabled", False)
    v = _verifier()
    resp = client.get(
        f"/auth/google/start?client=desktop&state=abc&code_challenge={_challenge(v)}"
    )
    assert resp.status_code == 404


def test_start_desktop_requires_state_and_challenge(enabled):
    # Missing code_challenge.
    resp = client.get("/auth/google/start?client=desktop&state=abc")
    assert resp.status_code == 400
    # Missing state.
    resp = client.get(
        f"/auth/google/start?client=desktop&code_challenge={_challenge(_verifier())}"
    )
    assert resp.status_code == 400


def test_start_desktop_rejects_malformed_challenge(enabled):
    resp = client.get(
        "/auth/google/start?client=desktop&state=abc&code_challenge=too-short"
    )
    assert resp.status_code == 400


def test_start_desktop_redirects_to_google_with_signed_state(enabled):
    v = _verifier()
    ch = _challenge(v)
    resp = client.get(
        f"/auth/google/start?client=desktop&state=nonce-xyz&code_challenge={ch}"
    )
    assert resp.status_code == 302
    loc = resp.headers["location"]
    assert loc.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert "test-client-id" in loc
    assert "state=" in loc
    # The state carried to Google is our signed JWT, not the raw nonce.
    assert "nonce-xyz" not in loc
    # NUM-1485: the desktop leg always forces the account chooser, otherwise
    # an existing Google session + prior consent completes silently and the
    # user never sees which account signed in.
    assert "prompt=select_account" in loc


def test_start_web_still_returns_json(enabled):
    resp = client.get("/auth/google/start")
    assert resp.status_code == 200
    auth_url = resp.json()["auth_url"]
    assert auth_url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    # NUM-1485 is desktop-only: the web SPA keeps Google's default behaviour.
    assert "prompt=" not in auth_url


# ===========================================================================
# /auth/google/callback  (desktop state) -> numi:// deep-link
# ===========================================================================


def _desktop_state(nonce="nonce-abc", challenge=None):
    return _build_state_token(
        desktop_state=nonce,
        code_challenge=challenge or _challenge(_verifier()),
    )


def test_callback_desktop_new_user_mints_onboarding_code(enabled):
    # New user (no google_subject, no email match), no membership -> onboarding.
    db = FakeDB(side_effects={User: [[], []]}, rows={WorkspaceMember: []})
    _use_db(db)
    ch = _challenge(_verifier())
    state = _desktop_state(nonce="nonce-onb", challenge=ch)
    token_resp, userinfo_resp = _google_http_mocks()
    mock_cls = _patch_google_http(token_resp, userinfo_resp)
    try:
        resp = client.get(f"/auth/google/callback?code=goog-code&state={state}")
    finally:
        mock_cls.stop()

    # NUM-1471: hand-back is now an HTML page that location.replace()s to the
    # deep-link, not a bare 302, so the initiating tab isn't stranded blank.
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "no-store"
    assert "noindex" in resp.headers["x-robots-tag"]
    body = resp.text
    assert "Signed in." in body
    # The deep-link (with the one-time code + desktop nonce) rides inside the
    # page's link/redirect, never a session/onboarding token.
    assert "numi://auth/callback?" in body
    assert "state=nonce-onb" in body
    assert "code=" in body
    assert "access_token" not in body and "onboarding_token" not in body
    minted = [o for o in db.added if isinstance(o, DesktopAuthCode)]
    assert len(minted) == 1
    assert minted[0].result_kind == RESULT_ONBOARDING
    assert minted[0].code_challenge == ch
    assert db.committed


def test_callback_desktop_member_mints_session_code(enabled):
    existing = User(
        id=uuid.uuid4(),
        email="desk@example.com",
        name="Desk",
        role="manager",
        password_hash=None,
        token_version=1,
        google_subject="goog-desktop-1",
        is_active=True,
    )
    existing.active_workspace_id = None
    ws_id = uuid.uuid4()
    member = WorkspaceMember(workspace_id=ws_id, user_id=existing.id, role="manager")
    db = FakeDB(
        rows={User: [existing], WorkspaceMember: [member]},
    )
    _use_db(db)
    ch = _challenge(_verifier())
    state = _desktop_state(nonce="nonce-sess", challenge=ch)
    token_resp, userinfo_resp = _google_http_mocks()
    mock_cls = _patch_google_http(token_resp, userinfo_resp)
    try:
        resp = client.get(f"/auth/google/callback?code=goog-code&state={state}")
    finally:
        mock_cls.stop()

    # NUM-1471: HTML hand-back page rather than a bare 302.
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "no-store"
    body = resp.text
    assert "Signed in." in body
    assert "numi://auth/callback?" in body
    assert "state=nonce-sess" in body
    minted = [o for o in db.added if isinstance(o, DesktopAuthCode)]
    assert len(minted) == 1
    assert minted[0].result_kind == RESULT_SESSION
    assert minted[0].workspace_id == ws_id
    # The session itself is NOT minted at callback time (deferred to exchange).
    from app.models.auth_session import AuthSession

    assert not any(isinstance(o, AuthSession) for o in db.added)


def _desktop_state_aged(age: timedelta, nonce="nonce-aged", challenge=None):
    """A desktop state token minted `age` ago (simulates dwell at the Google
    credential screens between /start and the callback — NUM-1487)."""
    from jose import jwt as _jose

    iat = datetime.now(timezone.utc) - age
    return _jose.encode(
        {
            "type": "oauth-state",
            "nonce": "server-nonce",
            "iat": int(iat.timestamp()),
            "exp": int((iat + timedelta(minutes=10)).timestamp()),
            "client": "desktop",
            "dstate": nonce,
            "cc": challenge or _challenge(_verifier()),
        },
        _SECRET,
        algorithm="HS256",
    )


def test_callback_desktop_slow_signin_within_state_ttl_completes(enabled):
    # NUM-1487: signed-out browser, full credential entry (password + 2FA)
    # takes ~3 minutes at Google. The state JWT is minted at /start, so the
    # dwell burns the 10-minute state TTL — a 3-minute-old state must still
    # complete into the hand-back page with a fresh one-time code.
    db = FakeDB(side_effects={User: [[], []]}, rows={WorkspaceMember: []})
    _use_db(db)
    state = _desktop_state_aged(timedelta(minutes=3), nonce="nonce-slow")
    token_resp, userinfo_resp = _google_http_mocks()
    mock_cls = _patch_google_http(token_resp, userinfo_resp)
    try:
        resp = client.get(f"/auth/google/callback?code=goog-code&state={state}")
    finally:
        mock_cls.stop()

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "numi://auth/callback?" in resp.text
    assert "state=nonce-slow" in resp.text
    minted = [o for o in db.added if isinstance(o, DesktopAuthCode)]
    assert len(minted) == 1
    # The 60s one-time-code clock starts at CALLBACK time, not /start — slow
    # credential entry must not shrink the exchange window.
    remaining = minted[0].expires_at - datetime.now(timezone.utc)
    assert remaining > timedelta(seconds=55)


def test_callback_desktop_state_expired_returns_400_no_code(enabled):
    # NUM-1487 characterization: past the 10-minute state TTL the callback
    # 400s as bare JSON in the user's browser tab — no hand-back page, no
    # deep-link, so the desktop app is never notified. (Flagged to NUM-1491:
    # this should become a human-readable retry page for the desktop leg.)
    db = FakeDB()
    _use_db(db)
    state = _desktop_state_aged(timedelta(minutes=11))
    resp = client.get(f"/auth/google/callback?code=goog-code&state={state}")

    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["detail"] == "Invalid or expired OAuth state."
    assert "numi://" not in resp.text
    # No one-time code minted for an expired flow.
    assert not [o for o in db.added if isinstance(o, DesktopAuthCode)]


def test_callback_desktop_denial_hands_error_back_over_deeplink(enabled):
    # NUM-1489: the user hits "Cancel" on Google's consent screen. Google
    # returns ?error=access_denied&state=... with NO code param at all. The
    # desktop flow must hear about the failure over the numi:// deep-link so
    # the sign-in shell can reset with a try-again message — not a web
    # redirect (which strands the app on "Opening your browser…") and not the
    # 422 that a required `code` query param used to produce.
    db = FakeDB()
    _use_db(db)
    state = _desktop_state(nonce="nonce-deny")
    resp = client.get(f"/auth/google/callback?error=access_denied&state={state}")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["cache-control"] == "no-store"
    body = resp.text
    assert "numi://auth/callback?" in body
    assert "error=access_denied" in body
    assert "state=nonce-deny" in body
    # The failure leg carries no one-time code and mints nothing.
    assert "code=" not in body
    assert "Sign-in was not completed." in body
    assert not db.added


def test_callback_desktop_denial_error_value_is_sanitized(enabled):
    # The ?error= value is attacker-reachable; only [a-z0-9_] may survive onto
    # the deep-link.
    db = FakeDB()
    _use_db(db)
    state = _desktop_state(nonce="nonce-san")
    resp = client.get(
        "/auth/google/callback?error=%3Cscript%3EAlert(1)%3C/script%3E"
        f"&state={state}"
    )

    assert resp.status_code == 200
    body = resp.text
    # The raw payload never survives; only the stripped snake_case token does.
    assert "Alert(1)" not in body
    assert "error=scriptalert1script" in body
    assert "state=nonce-san" in body


# ===========================================================================
# POST /api/auth/desktop/exchange  (real Postgres)
# ===========================================================================


def _seed(session, *, result_kind, code_challenge, expires_delta=timedelta(seconds=60),
          with_membership=True):
    """Commit a user (+optional workspace/member) and a DesktopAuthCode row.

    Returns (raw_code, user_id, workspace_id).
    """
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=f"desk-{uid.hex[:8]}@example.com",
        name="Desk",
        role="manager",
        password_hash=None,
        token_version=1,
        google_subject=f"goog-{uid.hex[:8]}",
        is_active=True,
    )
    session.add(user)

    ws_id = None
    if with_membership:
        ws_id = uuid.uuid4()
        session.add(
            Workspace(
                id=ws_id,
                name="Desk WS",
                slug=f"desk-{ws_id.hex[:8]}",
                consent_attested=True,
                consent_copy_version="2026-05-v1",
            )
        )
        session.add(WorkspaceMember(workspace_id=ws_id, user_id=uid, role="manager"))

    # Commit the user/workspace/member first so the code row's FK is satisfied.
    session.commit()

    raw_code = f"otc-{uuid.uuid4().hex}"
    session.add(
        DesktopAuthCode(
            id=uuid.uuid4(),
            code_hash=hashlib.sha256(raw_code.encode()).hexdigest(),
            code_challenge=code_challenge,
            user_id=uid,
            result_kind=result_kind,
            workspace_id=ws_id if result_kind == RESULT_SESSION else None,
            expires_at=_now() + expires_delta,
        )
    )
    session.commit()
    return raw_code, uid, ws_id


@pytest.fixture()
def real_db():
    """A committing SessionLocal session for exchange tests (needs DATABASE_URL)."""
    from app.core.database import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def test_exchange_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "desktop_oauth_enabled", False)
    resp = client.post(
        "/api/auth/desktop/exchange",
        json={"code": "x", "code_verifier": _verifier()},
    )
    assert resp.status_code == 404


def test_exchange_session_happy_path_and_replay(enabled, real_db):
    v = _verifier()
    raw_code, uid, ws_id = _seed(
        real_db, result_kind=RESULT_SESSION, code_challenge=_challenge(v)
    )

    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "session"
    assert body["access_token"] and body["refresh_token"]

    # Single-use: the code is now consumed; a replay is rejected.
    real_db.expire_all()
    row = (
        real_db.query(DesktopAuthCode)
        .filter(DesktopAuthCode.code_hash == hashlib.sha256(raw_code.encode()).hexdigest())
        .first()
    )
    assert row.used_at is not None

    replay = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert replay.status_code == 400


def test_exchange_onboarding_kind(enabled, real_db):
    v = _verifier()
    raw_code, uid, _ = _seed(
        real_db,
        result_kind=RESULT_ONBOARDING,
        code_challenge=_challenge(v),
        with_membership=False,
    )
    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "onboarding"
    assert body["onboarding_token"]
    assert body["access_token"] is None


def test_exchange_pkce_mismatch_rejected_and_not_consumed(enabled, real_db):
    v = _verifier()
    raw_code, _, _ = _seed(
        real_db, result_kind=RESULT_SESSION, code_challenge=_challenge(v)
    )
    wrong = base64.urlsafe_b64encode(b"\x22" * 32).rstrip(b"=").decode("ascii")
    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": wrong}
    )
    assert resp.status_code == 400
    # A failed PKCE check must NOT burn the code (row still redeemable).
    real_db.expire_all()
    row = (
        real_db.query(DesktopAuthCode)
        .filter(DesktopAuthCode.code_hash == hashlib.sha256(raw_code.encode()).hexdigest())
        .first()
    )
    assert row.used_at is None


def test_exchange_expired_code_rejected(enabled, real_db):
    v = _verifier()
    raw_code, _, _ = _seed(
        real_db,
        result_kind=RESULT_SESSION,
        code_challenge=_challenge(v),
        expires_delta=timedelta(seconds=-1),
    )
    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 400


def test_exchange_unknown_code_rejected(enabled):
    resp = client.post(
        "/api/auth/desktop/exchange",
        json={"code": "does-not-exist", "code_verifier": _verifier()},
    )
    assert resp.status_code == 400


def test_exchange_deactivated_user_returns_403_account_deactivated(enabled, real_db):
    """NUM-1490: a valid, unexpired code + matching verifier whose account is
    disabled gets a distinguishable 403 — the desktop must say "account
    deactivated", not the opaque redemption 400's "link expired, try again".
    Only redemption failures (unknown/expired/used/PKCE) stay opaque."""
    v = _verifier()
    raw_code, uid, _ = _seed(
        real_db, result_kind=RESULT_SESSION, code_challenge=_challenge(v)
    )
    user = real_db.get(User, uid)
    user.is_active = False
    real_db.commit()

    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "account_deactivated"


# ===========================================================================
# NUM-1545: first-open event + free-month promo stamps (real Postgres)
# ===========================================================================


def _add_session_code(session, *, user_id, workspace_id, code_challenge):
    """A follow-up session-kind code for an already-seeded user (re-auth)."""
    raw_code = f"otc-{uuid.uuid4().hex}"
    session.add(
        DesktopAuthCode(
            id=uuid.uuid4(),
            code_hash=hashlib.sha256(raw_code.encode()).hexdigest(),
            code_challenge=code_challenge,
            user_id=user_id,
            result_kind=RESULT_SESSION,
            workspace_id=workspace_id,
            expires_at=_now() + timedelta(seconds=60),
        )
    )
    session.commit()
    return raw_code


@pytest.fixture()
def captured_events(monkeypatch):
    """Record analytics.capture calls; PostHog is no-op in tests anyway."""
    from app.services import analytics

    events: list[tuple[str, dict]] = []

    def _record(event, workspace_id, rep_id, plan=None, consent_attested=True, **props):
        events.append(
            (event, {"workspace_id": workspace_id, "rep_id": rep_id, **props})
        )

    monkeypatch.setattr(analytics, "capture", _record)
    return events


def test_exchange_first_open_and_promo_stamped_once(enabled, real_db, captured_events):
    """First desktop sign-in stamps user + workspace and emits the event;
    a re-auth (fresh code, same user/workspace) must dupe neither."""
    v = _verifier()
    raw_code, uid, ws_id = _seed(
        real_db, result_kind=RESULT_SESSION, code_challenge=_challenge(v)
    )

    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 200, resp.text

    real_db.expire_all()
    user = real_db.get(User, uid)
    ws = real_db.get(Workspace, ws_id)
    assert user.desktop_first_opened_at is not None
    assert ws.desktop_promo_free_month is True
    assert ws.desktop_promo_free_month_at is not None
    first_opened_at = user.desktop_first_opened_at
    promo_at = ws.desktop_promo_free_month_at

    opened = [e for e in captured_events if e[0] == "desktop_app_first_opened"]
    assert len(opened) == 1
    assert opened[0][1]["workspace_id"] == str(ws_id)
    assert opened[0][1]["rep_id"] == str(uid)
    assert opened[0][1]["kind"] == "session"

    # Re-auth: new one-time code, same user + workspace.
    raw_code2 = _add_session_code(
        real_db, user_id=uid, workspace_id=ws_id, code_challenge=_challenge(v)
    )
    resp2 = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code2, "code_verifier": v}
    )
    assert resp2.status_code == 200, resp2.text

    real_db.expire_all()
    user = real_db.get(User, uid)
    ws = real_db.get(Workspace, ws_id)
    # Idempotent: stamps untouched, no second event.
    assert user.desktop_first_opened_at == first_opened_at
    assert ws.desktop_promo_free_month_at == promo_at
    opened = [e for e in captured_events if e[0] == "desktop_app_first_opened"]
    assert len(opened) == 1


def test_exchange_onboarding_first_open_event_no_promo(enabled, real_db, captured_events):
    """Onboarding-kind exchange still counts as the app's first open (per
    user), but there is no workspace yet so no promo credit is stamped."""
    v = _verifier()
    raw_code, uid, _ = _seed(
        real_db,
        result_kind=RESULT_ONBOARDING,
        code_challenge=_challenge(v),
        with_membership=False,
    )
    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": v}
    )
    assert resp.status_code == 200, resp.text

    real_db.expire_all()
    user = real_db.get(User, uid)
    assert user.desktop_first_opened_at is not None

    opened = [e for e in captured_events if e[0] == "desktop_app_first_opened"]
    assert len(opened) == 1
    assert opened[0][1]["workspace_id"] is None
    assert opened[0][1]["kind"] == "onboarding"


def test_exchange_failed_redemption_stamps_nothing(enabled, real_db, captured_events):
    """A PKCE-mismatch failure must not stamp the user or emit the event."""
    v = _verifier()
    raw_code, uid, ws_id = _seed(
        real_db, result_kind=RESULT_SESSION, code_challenge=_challenge(v)
    )
    wrong = base64.urlsafe_b64encode(b"\x33" * 32).rstrip(b"=").decode("ascii")
    resp = client.post(
        "/api/auth/desktop/exchange", json={"code": raw_code, "code_verifier": wrong}
    )
    assert resp.status_code == 400

    real_db.expire_all()
    user = real_db.get(User, uid)
    ws = real_db.get(Workspace, ws_id)
    assert user.desktop_first_opened_at is None
    assert ws.desktop_promo_free_month is False
    assert not [e for e in captured_events if e[0] == "desktop_app_first_opened"]
