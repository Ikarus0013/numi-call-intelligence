"""Unit tests for app/core/jwt.py — issue/verify, expiry, claims, rotation."""

from datetime import timedelta

import pytest
from jose import jwt as jose_jwt

from app.core import jwt as jwtmod
from app.core.config import settings
from app.core.jwt import (
    AUDIENCE,
    ISSUER,
    TokenError,
    decode_access_token,
    decode_refresh_token,
    hash_refresh_token,
    issue_access_token,
    issue_refresh_token,
)

_SECRET = "unit-test-secret-32-bytes-long!!"
_PREVIOUS = "unit-test-previous-secret-xyzzy!"

USER_ID = "11111111-1111-1111-1111-111111111111"
WORKSPACE_ID = "22222222-2222-2222-2222-222222222222"
SESSION_ID = "33333333-3333-3333-3333-333333333333"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")


def _access(**overrides):
    kwargs = dict(
        user_id=USER_ID,
        workspace_id=WORKSPACE_ID,
        role="rep",
        session_id=SESSION_ID,
        token_version=1,
    )
    kwargs.update(overrides)
    return issue_access_token(**kwargs)


def test_access_token_roundtrip_carries_full_claim_set():
    claims = decode_access_token(_access(role="manager", token_version=3))
    assert claims["iss"] == ISSUER
    assert claims["aud"] == AUDIENCE
    assert claims["sub"] == USER_ID
    assert claims["user_id"] == USER_ID
    assert claims["workspace_id"] == WORKSPACE_ID
    assert claims["role"] == "manager"
    assert claims["session_id"] == SESSION_ID
    assert claims["token_version"] == 3
    assert "iat" in claims and "exp" in claims and "jti" in claims


def test_access_token_default_ttl_is_15_minutes():
    claims = decode_access_token(_access())
    assert claims["exp"] - claims["iat"] == int(timedelta(minutes=15).total_seconds())


def test_expired_access_token_rejected():
    expired = _access(now=jwtmod._now() - timedelta(minutes=20))
    with pytest.raises(TokenError):
        decode_access_token(expired)


def test_wrong_audience_rejected():
    token = jose_jwt.encode(
        {"iss": ISSUER, "aud": "someone-else", "sub": USER_ID,
         "iat": jwtmod._epoch(jwtmod._now()),
         "exp": jwtmod._epoch(jwtmod._now() + timedelta(minutes=5))},
        _SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_wrong_issuer_rejected():
    token = jose_jwt.encode(
        {"iss": "evil-issuer", "aud": AUDIENCE, "sub": USER_ID,
         "iat": jwtmod._epoch(jwtmod._now()),
         "exp": jwtmod._epoch(jwtmod._now() + timedelta(minutes=5))},
        _SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_tampered_signature_rejected():
    token = _access()
    tampered = token[:-3] + ("abc" if token[-3:] != "abc" else "xyz")
    with pytest.raises(TokenError):
        decode_access_token(tampered)


def test_token_signed_with_wrong_secret_rejected(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", "a-totally-different-secret-value")
    bad = _access()
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    with pytest.raises(TokenError):
        decode_access_token(bad)


def test_secret_rotation_previous_secret_still_verifies(monkeypatch):
    # Token issued under the old secret...
    monkeypatch.setattr(settings, "jwt_secret", _PREVIOUS)
    token = _access()
    # ...then the secret rotates; old becomes JWT_SECRET_PREVIOUS.
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_secret_previous", _PREVIOUS)
    claims = decode_access_token(token)
    assert claims["sub"] == USER_ID


def test_no_secret_configured_raises_token_error(monkeypatch):
    token = _access()
    monkeypatch.setattr(settings, "jwt_secret", "")
    monkeypatch.setattr(settings, "jwt_secret_previous", "")
    with pytest.raises(TokenError):
        decode_access_token(token)


def test_refresh_token_roundtrip_and_type():
    token = issue_refresh_token(user_id=USER_ID, session_id=SESSION_ID, token_version=1)
    claims = decode_refresh_token(token)
    assert claims["type"] == "refresh"
    assert claims["sub"] == USER_ID
    assert claims["session_id"] == SESSION_ID
    # 14-day TTL
    assert claims["exp"] - claims["iat"] == int(timedelta(days=14).total_seconds())


def test_access_token_is_not_accepted_as_refresh():
    with pytest.raises(TokenError):
        decode_refresh_token(_access())


def test_hash_refresh_token_is_stable_sha256_hex():
    token = issue_refresh_token(user_id=USER_ID, session_id=SESSION_ID, token_version=1)
    digest = hash_refresh_token(token)
    assert digest == hash_refresh_token(token)
    assert len(digest) == 64
    assert token not in digest  # the raw token is never embedded in the hash
