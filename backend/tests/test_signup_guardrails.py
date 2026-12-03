"""NUM-1400 open-signup guardrails: kill switch + signup IP rate limit.

The kill switch (SIGNUP_MODE) is read from the environment on every request,
so tests toggle it with monkeypatch.setenv — no settings reload needed. The
rate-limit bucket runs against fakeredis, same as test_auth_v2_ratelimit.

Test matrix
-----------
Kill switch
  - SIGNUP_MODE=invite_only → 403 before any DB/bucket work
  - unrecognised value fails CLOSED → 403
  - unset / "open" → signup proceeds (204)

Signup IP rate limit
  - 10 signups per IP per hour allowed; 11th is 429 with Retry-After
  - kill-switch 403 does not consume the bucket
"""

from __future__ import annotations

from typing import Any

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.core import rate_limit as rl
from app.core.config import signup_mode
from app.core.rate_limit import _SIGNUP_IP_LIMIT, set_client
from app.main import app

client = TestClient(app)


def _body(n: int = 0) -> dict:
    return {
        "email": f"guard-{n}@example.com",
        "password": "Str0ng-Passw0rd!",
        "name": "Guard",
    }


class _FakeQuery:
    def filter(self, *args, **kwargs) -> "_FakeQuery":
        return self

    def first(self) -> Any | None:
        return None


class _FakeDB:
    """Every email is unknown → each signup takes the new-user branch."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    def query(self, model) -> _FakeQuery:
        return _FakeQuery()

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture()
def fake_redis():
    r = fakeredis.FakeRedis()
    set_client(r)
    yield r
    r.flushall()
    set_client(None)


@pytest.fixture()
def fake_db():
    db = _FakeDB()
    app.dependency_overrides[get_db] = lambda: db
    yield db
    app.dependency_overrides.pop(get_db, None)


# ---------------------------------------------------------------------------
# signup_mode()
# ---------------------------------------------------------------------------


def test_signup_mode_defaults_open(monkeypatch):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    assert signup_mode() == "open"


@pytest.mark.parametrize("raw", ["invite_only", "invite-only", "closed", "OPNE", "off"])
def test_signup_mode_fails_closed_on_anything_but_open(monkeypatch, raw):
    monkeypatch.setenv("SIGNUP_MODE", raw)
    assert signup_mode() == "invite_only"


# ---------------------------------------------------------------------------
# Kill switch on POST /auth/signup
# ---------------------------------------------------------------------------


def test_signup_closed_returns_403(monkeypatch):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    resp = client.post("/auth/signup", json=_body())
    assert resp.status_code == 403
    assert "invite" in resp.json()["detail"].lower()


def test_signup_open_returns_204(monkeypatch, fake_redis, fake_db):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    resp = client.post("/auth/signup", json=_body())
    assert resp.status_code == 204
    assert any(type(o).__name__ == "User" for o in fake_db.added)


def test_signup_closed_does_not_consume_rate_bucket(monkeypatch, fake_redis, fake_db):
    monkeypatch.setenv("SIGNUP_MODE", "invite_only")
    for _ in range(_SIGNUP_IP_LIMIT + 5):
        assert client.post("/auth/signup", json=_body()).status_code == 403
    # Re-open: the full budget must still be available.
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    resp = client.post("/auth/signup", json=_body())
    assert resp.status_code == 204


# ---------------------------------------------------------------------------
# Signup IP rate limit
# ---------------------------------------------------------------------------


def test_signup_rate_limit_blocks_after_limit(monkeypatch, fake_redis, fake_db):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    for n in range(_SIGNUP_IP_LIMIT):
        assert client.post("/auth/signup", json=_body(n)).status_code == 204

    resp = client.post("/auth/signup", json=_body(99))
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    # The over-limit attempt created nothing.
    assert len(fake_db.added) == 2 * _SIGNUP_IP_LIMIT  # User + verify token each


def test_rate_limited_signup_leaks_nothing_about_accounts(monkeypatch, fake_redis, fake_db):
    monkeypatch.delenv("SIGNUP_MODE", raising=False)
    for n in range(_SIGNUP_IP_LIMIT):
        client.post("/auth/signup", json=_body(n))
    resp = client.post("/auth/signup", json=_body(0))
    assert resp.status_code == 429
    assert resp.json() == {"detail": "Too many requests — please try again later."}
