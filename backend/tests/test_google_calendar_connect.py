"""Tests for the Google Calendar connect flow + token crypto (NUM-1248).

Foundation for calendar auto-join (NUM-1245). We pin the contract that matters:

  * the refresh-token crypto round-trips and fails closed on a wrong/missing key;
  * `/start` builds an offline, consent-forcing auth URL with the sensitive
    calendar scope and a signed state that carries the initiating principal;
  * the callback exchanges the code and persists a workspace-scoped
    GoogleCalendarConnection whose stored refresh token DECRYPTS to the original
    (reversible, unlike the hash-only MeetingApiToken);
  * a reconnect updates the row in place (no duplicate);
  * the surface is 404 when the feature flag is off, and 403 for a non-pilot
    user when the app-level allowlist is set.

Google itself is faked; the flow runs against a real DB like test_bot_invite.
"""

from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.auth_google_calendar as gcal
from app.api.auth_google_calendar import CALENDAR_SCOPE
from app.api.auth_google_calendar import router as gcal_router
from app.core import crypto
from app.core.auth import get_principal
from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.principal import Principal
from app.core.scope import with_unscoped
from app.models.google_calendar_connection import GoogleCalendarConnection
from app.models.user import User
from app.models.workspace import Workspace


# --- fake Google -------------------------------------------------------------

class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class _FakeClient:
    """Drop-in for httpx.Client scripting Google's token endpoint per test."""

    handler = None  # (method, url, kwargs) -> _FakeResponse

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, **kw):
        assert _FakeClient.handler is not None, "no fake Google handler set"
        return _FakeClient.handler("POST", url, kw)


_FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    monkeypatch.setattr(gcal.httpx, "Client", _FakeClient)
    monkeypatch.setattr(settings, "google_calendar_connect_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "test-client-id")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(settings, "app_base_url", "http://api.test")
    monkeypatch.setattr(settings, "frontend_url", "http://localhost:3000")
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "calendar_token_enc_key", _FERNET_KEY)
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    monkeypatch.setattr(settings, "calendar_connect_allowlist", "")
    _FakeClient.handler = None
    yield
    _FakeClient.handler = None


# --- seed --------------------------------------------------------------------

@pytest.fixture()
def seeded():
    db = SessionLocal()
    try:
        ws = Workspace(
            id=uuid.uuid4(), name="WS", slug=f"c-{uuid.uuid4().hex[:8]}",
            consent_attested=True, consent_copy_version="2026-05-v1",
        )
        db.add(ws)
        db.flush()
        user = User(
            id=uuid.uuid4(), email=f"pilot-{uuid.uuid4().hex[:8]}@example.com",
            name="Pilot", role="rep", password_hash="x", token_version=1,
        )
        db.add(user)
        db.commit()
        ids = {"ws": ws.id, "user": user.id, "email": user.email}
        yield ids
    finally:
        cleanup = SessionLocal()
        try:
            with with_unscoped():
                cleanup.query(GoogleCalendarConnection).filter(
                    GoogleCalendarConnection.workspace_id == ids["ws"]
                ).delete(synchronize_session=False)
                cleanup.commit()
        except Exception:
            cleanup.rollback()
        finally:
            cleanup.close()
        db.close()


def _client(workspace_id, user_id) -> TestClient:
    app = FastAPI()
    app.include_router(gcal_router)

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_principal():
        return Principal(
            user_id=user_id, workspace_id=workspace_id,
            role="member", session_id=uuid.uuid4(),
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_principal] = _override_principal
    # Don't chase the 302 to the (external) frontend URL.
    return TestClient(app, follow_redirects=False)


def _token_payload(**overrides) -> dict:
    base = {
        "access_token": "ya29.fake-access",
        "refresh_token": "1//fake-refresh-token",
        "scope": f"openid email {CALENDAR_SCOPE}",
        "token_type": "Bearer",
        "expires_in": 3599,
    }
    base.update(overrides)
    return base


def _start_and_get_state(client) -> str:
    r = client.get("/auth/google/calendar/start")
    assert r.status_code == 200, r.text
    auth_url = r.json()["auth_url"]
    q = parse_qs(urlparse(auth_url).query)
    # offline + consent are what force a refresh token every time.
    assert q["access_type"] == ["offline"]
    assert q["prompt"] == ["consent"]
    assert CALENDAR_SCOPE in q["scope"][0]
    return q["state"][0]


# --- crypto ------------------------------------------------------------------

def test_crypto_round_trips():
    secret = "1//0g-super-secret-refresh-token"
    ciphertext = crypto.encrypt(secret)
    assert ciphertext != secret
    assert secret not in ciphertext
    assert crypto.decrypt(ciphertext) == secret


def test_crypto_previous_key_decrypts_after_rotation(monkeypatch):
    old_key = _FERNET_KEY
    new_key = Fernet.generate_key().decode()
    # Encrypt under the old key.
    monkeypatch.setattr(settings, "calendar_token_enc_key", old_key)
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    ciphertext = crypto.encrypt("rotate-me")
    # Rotate: new primary, old kept as previous — decrypt must still work.
    monkeypatch.setattr(settings, "calendar_token_enc_key", new_key)
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", old_key)
    assert crypto.decrypt(ciphertext) == "rotate-me"


def test_crypto_wrong_key_fails_closed(monkeypatch):
    ciphertext = crypto.encrypt("secret")
    monkeypatch.setattr(settings, "calendar_token_enc_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    with pytest.raises(crypto.CalendarTokenDecryptError):
        crypto.decrypt(ciphertext)


def test_crypto_unconfigured_raises(monkeypatch):
    monkeypatch.setattr(settings, "calendar_token_enc_key", "")
    monkeypatch.setattr(settings, "calendar_token_enc_key_previous", "")
    assert crypto.is_configured() is False
    with pytest.raises(crypto.CalendarTokenCryptoUnavailable):
        crypto.encrypt("x")


# --- connect flow ------------------------------------------------------------

def test_connect_happy_path_persists_encrypted_token(seeded):
    client = _client(seeded["ws"], seeded["user"])
    state = _start_and_get_state(client)

    _FakeClient.handler = lambda m, u, kw: _FakeResponse(200, _token_payload())
    r = client.get(f"/auth/google/calendar/callback?state={state}&code=fake-code")
    assert r.status_code == 302
    assert "/meet/integrations?connected=google" in r.headers["location"]

    db = SessionLocal()
    try:
        with with_unscoped():
            row = (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.workspace_id == seeded["ws"])
                .one()
            )
        assert row.user_id == seeded["user"]
        assert row.provider == "google"
        assert row.status == "connected"
        assert CALENDAR_SCOPE in row.scopes
        # The refresh token is stored ENCRYPTED and round-trips to the original.
        assert row.refresh_token_ciphertext != "1//fake-refresh-token"
        assert crypto.decrypt(row.refresh_token_ciphertext) == "1//fake-refresh-token"
    finally:
        db.close()


def test_reconnect_updates_in_place(seeded):
    client = _client(seeded["ws"], seeded["user"])

    state1 = _start_and_get_state(client)
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(
        200, _token_payload(refresh_token="1//first")
    )
    client.get(f"/auth/google/calendar/callback?state={state1}&code=c1")

    state2 = _start_and_get_state(client)
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(
        200, _token_payload(refresh_token="1//second")
    )
    client.get(f"/auth/google/calendar/callback?state={state2}&code=c2")

    db = SessionLocal()
    try:
        with with_unscoped():
            rows = (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.workspace_id == seeded["ws"])
                .all()
            )
        assert len(rows) == 1  # updated in place, not duplicated
        assert crypto.decrypt(rows[0].refresh_token_ciphertext) == "1//second"
    finally:
        db.close()


def test_callback_rejects_grant_without_calendar_scope(seeded):
    client = _client(seeded["ws"], seeded["user"])
    state = _start_and_get_state(client)
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(
        200, _token_payload(scope="openid email")  # calendar scope withheld
    )
    r = client.get(f"/auth/google/calendar/callback?state={state}&code=fake")
    assert r.status_code == 302
    assert "calendar_error=scope_not_granted" in r.headers["location"]

    db = SessionLocal()
    try:
        with with_unscoped():
            count = (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.workspace_id == seeded["ws"])
                .count()
            )
        assert count == 0  # nothing persisted on a bad grant
    finally:
        db.close()


def test_callback_no_refresh_token_and_no_existing_is_honest_error(seeded):
    client = _client(seeded["ws"], seeded["user"])
    state = _start_and_get_state(client)
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(
        200, _token_payload(refresh_token=None)
    )
    r = client.get(f"/auth/google/calendar/callback?state={state}&code=fake")
    assert r.status_code == 302
    assert "calendar_error=no_refresh_token" in r.headers["location"]


def test_callback_rejects_bad_state(seeded):
    client = _client(seeded["ws"], seeded["user"])
    r = client.get("/auth/google/calendar/callback?state=not-a-jwt&code=fake")
    assert r.status_code == 400


def test_start_sets_httponly_binding_cookie(seeded):
    """NUM-1340: /start drops an HttpOnly SameSite=Lax cookie that binds the state
    to this browser. Without it the state JWT authenticates nothing at callback."""
    client = _client(seeded["ws"], seeded["user"])
    r = client.get("/auth/google/calendar/start")
    assert r.status_code == 200
    set_cookie = r.headers.get("set-cookie", "")
    assert "numi_gcal_state=" in set_cookie
    lc = set_cookie.lower()
    assert "httponly" in lc
    assert "samesite=lax" in lc


def test_callback_rejects_state_not_bound_to_this_browser(seeded):
    """NUM-1340 core fix — cross-account grant injection. A harvested state (valid
    signature, attacker's principal) must NOT complete in a browser that never got
    the binding cookie. Models: attacker mints state at /start, sends the auth_url
    to a victim; the victim clicks Allow and Google redirects to the callback with
    the victim's code and the attacker's state — but the victim's browser has no
    binding cookie, so it is rejected and nothing is persisted."""
    client = _client(seeded["ws"], seeded["user"])
    state = _start_and_get_state(client)  # binding cookie now lives in this jar

    # The redeeming browser is a different one — it never received the cookie.
    client.cookies.clear()
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(200, _token_payload())
    r = client.get(
        f"/auth/google/calendar/callback?state={state}&code=victim-code"
    )
    assert r.status_code == 302
    assert "calendar_error=state_binding_failed" in r.headers["location"]

    db = SessionLocal()
    try:
        with with_unscoped():
            count = (
                db.query(GoogleCalendarConnection)
                .filter(GoogleCalendarConnection.workspace_id == seeded["ws"])
                .count()
            )
        assert count == 0  # the attacker's workspace got nothing
    finally:
        db.close()


def test_callback_state_is_single_use(seeded):
    """NUM-1340: the binding cookie is cleared on first use, so replaying the same
    state — even from the original browser — is rejected the second time."""
    client = _client(seeded["ws"], seeded["user"])
    state = _start_and_get_state(client)
    _FakeClient.handler = lambda m, u, kw: _FakeResponse(200, _token_payload())

    r1 = client.get(f"/auth/google/calendar/callback?state={state}&code=c1")
    assert r1.status_code == 302
    assert "connected=google" in r1.headers["location"]

    # Cookie deleted on first use -> replay has no binding.
    r2 = client.get(f"/auth/google/calendar/callback?state={state}&code=c2")
    assert "calendar_error=state_binding_failed" in r2.headers["location"]


def test_start_404_when_flag_disabled(seeded, monkeypatch):
    monkeypatch.setattr(settings, "google_calendar_connect_enabled", False)
    client = _client(seeded["ws"], seeded["user"])
    assert client.get("/auth/google/calendar/start").status_code == 404


def test_start_503_when_no_encryption_key(seeded, monkeypatch):
    monkeypatch.setattr(settings, "calendar_token_enc_key", "")
    client = _client(seeded["ws"], seeded["user"])
    assert client.get("/auth/google/calendar/start").status_code == 503


def test_start_allowlist_blocks_non_pilot(seeded, monkeypatch):
    monkeypatch.setattr(settings, "calendar_connect_allowlist", "someone-else@x.com")
    client = _client(seeded["ws"], seeded["user"])
    assert client.get("/auth/google/calendar/start").status_code == 403


def test_start_allowlist_admits_pilot(seeded, monkeypatch):
    monkeypatch.setattr(settings, "calendar_connect_allowlist", seeded["email"])
    client = _client(seeded["ws"], seeded["user"])
    assert client.get("/auth/google/calendar/start").status_code == 200
