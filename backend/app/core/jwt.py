"""app/core/jwt.py — access/refresh token issue + verify (NUM-456, plan §1).

Access tokens are short-lived (15 min) bearer credentials carrying the full
workspace-scoped claim set. Refresh tokens are long-lived (14 d), opaque to
the client, and stored *hashed* in ``auth_sessions.refresh_token_hash`` —
only the hash returned by :func:`hash_refresh_token` is ever persisted.

Secret rotation
---------------
Signing always uses the current ``JWT_SECRET``. Verification accepts a token
signed by ``JWT_SECRET`` *or* ``JWT_SECRET_PREVIOUS`` so a secret can be
rotated without invalidating tokens still in flight.

This module never logs the signing secret or token contents.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from jose import JWTError, jwt

from app.core.config import settings

ISSUER = "numi-api"
AUDIENCE = "numi-app"

ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=14)

# Allowed clock skew (seconds) when validating exp/nbf (plan §2 step 2).
CLOCK_SKEW_LEEWAY = 30

REFRESH_TOKEN_TYPE = "refresh"


class TokenError(Exception):
    """Raised when a token fails to decode, verify, or is the wrong type."""


def _algorithm() -> str:
    return settings.jwt_algorithm or "HS256"


def _verification_secrets() -> list[str]:
    """Ordered list of secrets to try when verifying (current, then previous)."""
    return [s for s in (settings.jwt_secret, settings.jwt_secret_previous) if s]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _epoch(moment: datetime) -> int:
    return int(moment.timestamp())


def issue_access_token(
    *,
    user_id: uuid.UUID | str,
    workspace_id: uuid.UUID | str,
    role: str,
    session_id: uuid.UUID | str,
    token_version: int,
    now: datetime | None = None,
) -> str:
    """Issue a 15-minute HS256 access token (plan §1).

    ``role`` is the caller's role in the active workspace. ``token_version``
    mirrors ``users.token_version`` so bumping it invalidates every
    outstanding token.
    """
    now = now or _now()
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(user_id),
        "user_id": str(user_id),
        "workspace_id": str(workspace_id),
        "role": role,
        "session_id": str(session_id),
        "token_version": token_version,
        "iat": _epoch(now),
        "exp": _epoch(now + ACCESS_TOKEN_TTL),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=_algorithm())


def issue_onboarding_token(
    *,
    user_id: uuid.UUID | str,
    now: datetime | None = None,
) -> str:
    """Issue a 15-minute onboarding token after email verification (NUM-608).

    Carries purpose=onboarding so downstream endpoints can gate on this
    claim. No workspace_id or role — the user has no workspace at this point.
    """
    now = now or _now()
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(user_id),
        "user_id": str(user_id),
        "purpose": "onboarding",
        "iat": _epoch(now),
        "exp": _epoch(now + ACCESS_TOKEN_TTL),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=_algorithm())


def issue_refresh_token(
    *,
    user_id: uuid.UUID | str,
    session_id: uuid.UUID | str,
    token_version: int,
    now: datetime | None = None,
) -> str:
    """Issue a 14-day refresh token (``type=refresh``).

    The caller persists ``hash_refresh_token(token)`` in
    ``auth_sessions.refresh_token_hash`` — never the raw token.
    """
    now = now or _now()
    claims = {
        "sub": str(user_id),
        "session_id": str(session_id),
        "token_version": token_version,
        "type": REFRESH_TOKEN_TYPE,
        "iat": _epoch(now),
        "exp": _epoch(now + REFRESH_TOKEN_TTL),
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=_algorithm())


def hash_refresh_token(token: str) -> str:
    """Return the SHA-256 hex digest stored in ``auth_sessions``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _decode(token: str, *, audience: str | None, issuer: str | None) -> dict:
    """Decode + verify against each rotation secret. Raise TokenError on failure."""
    secrets = _verification_secrets()
    if not secrets:
        raise TokenError("no JWT verification secret configured")

    options = {
        "leeway": CLOCK_SKEW_LEEWAY,
        "require_exp": True,
        "require_iat": True,
    }
    last_error: JWTError | None = None
    for secret in secrets:
        try:
            return jwt.decode(
                token,
                secret,
                algorithms=[_algorithm()],
                audience=audience,
                issuer=issuer,
                options=options,
            )
        except JWTError as exc:  # signature / claims failure — try next secret
            last_error = exc
    raise TokenError(str(last_error) if last_error else "token verification failed")


def decode_access_token(token: str) -> dict:
    """Verify an access token's signature, ``iss``, ``aud``, ``exp``, ``iat``.

    Raises
    ------
    TokenError
        If the token is invalid, expired, or fails any registered claim check.
    """
    return _decode(token, audience=AUDIENCE, issuer=ISSUER)


def decode_refresh_token(token: str) -> dict:
    """Verify a refresh token and assert ``type=refresh``."""
    claims = _decode(token, audience=None, issuer=None)
    if claims.get("type") != REFRESH_TOKEN_TYPE:
        raise TokenError("not a refresh token")
    return claims


def decode_onboarding_token(token: str) -> dict:
    """Verify an onboarding JWT and assert ``purpose=onboarding`` (NUM-611).

    Onboarding tokens are issued by /auth/verify-email and the Google OAuth
    callback after email verification. They authorize the four wizard
    endpoints only — no workspace_id / role claims exist yet.
    """
    claims = _decode(token, audience=AUDIENCE, issuer=ISSUER)
    if claims.get("purpose") != "onboarding":
        raise TokenError("not an onboarding token")
    return claims
