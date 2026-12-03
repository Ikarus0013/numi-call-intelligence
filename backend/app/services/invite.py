"""app/services/invite.py — Rep invite service helpers (NUM-563 / NUM-401).

Token format
------------
``base64url(secrets.token_bytes(32)) + "." + hmac8``

Where ``hmac8`` is the first 8 base64url chars of
``HMAC-SHA256(settings.invite_secret, payload)`` and ``payload`` is the
base64url-encoded 32-byte body (the part before the dot).

The HMAC suffix is a *cheap pre-DB signature check*. It exists so a
forged or random token can be rejected without spending a DB round-trip.
The authoritative validation is still the SHA-256 token_hash row lookup.

Stored hash
-----------
``token_hash = sha256(raw_token).hexdigest()`` — i.e. the SHA-256 of the
full raw token (body + "." + hmac8). The raw token is never persisted.

Password rules (activate)
-------------------------
* min 10 characters
* at least one letter and one digit
* must not contain the email's local part (case-insensitive)

These rules match the plan in NUM-401 §invite-activate.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass

from app.core.config import settings

# ---------------------------------------------------------------------------
# Token format
# ---------------------------------------------------------------------------

_HMAC_SUFFIX_LEN = 8  # base64url chars after the "."
_TOKEN_BODY_BYTES = 32  # secrets.token_bytes(32) → 43 b64url chars


def _b64u(data: bytes) -> str:
    """URL-safe base64 without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _hmac8(payload: str, secret: str) -> str:
    """First 8 base64url chars of HMAC-SHA256(secret, payload)."""
    mac = hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256)
    return _b64u(mac.digest())[:_HMAC_SUFFIX_LEN]


def generate_invite_token() -> str:
    """Generate a fresh raw invite token.

    Returns
    -------
    str
        ``base64url(32 bytes).hmac8``. Caller must hash with
        :func:`hash_invite_token` before persisting.
    """
    body = _b64u(secrets.token_bytes(_TOKEN_BODY_BYTES))
    suffix = _hmac8(body, settings.invite_secret)
    return f"{body}.{suffix}"


def hash_invite_token(raw: str) -> str:
    """SHA-256 hex digest of the raw token, used as ``rep_invites.token_hash``."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_invite_signature(raw: str) -> bool:
    """Verify the HMAC suffix of *raw* against ``settings.invite_secret``.

    Uses :func:`hmac.compare_digest` for constant-time comparison. Returns
    False on malformed tokens (no dot, suffix wrong length) without raising.
    """
    if "." not in raw:
        return False
    body, _, suffix = raw.rpartition(".")
    if not body or len(suffix) != _HMAC_SUFFIX_LEN:
        return False
    expected = _hmac8(body, settings.invite_secret)
    return hmac.compare_digest(expected, suffix)


# ---------------------------------------------------------------------------
# resolve_invite — single source of truth for "is this token live?"
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InviteResolution:
    """Result of :func:`resolve_invite`.

    Either ``invite`` is set (token is live and matches a row) or ``reason``
    explains why the token is invalid. Callers map ``reason`` to HTTP status.
    """

    invite: object | None  # RepInvite when ok, None otherwise
    reason: str | None  # None when ok

    @property
    def ok(self) -> bool:
        return self.invite is not None


def resolve_invite(db, raw: str) -> InviteResolution:
    """Resolve a raw invite token to a live :class:`RepInvite` row.

    Steps
    -----
    1. ``verify_invite_signature`` — reject on HMAC mismatch (no DB hit).
    2. SHA-256 the raw token, look up by ``token_hash``.
    3. Reject if revoked, already consumed, or expired.

    Returns
    -------
    InviteResolution
        ``ok=True`` with the row, or ``ok=False`` with a reason string.
    """
    from datetime import datetime, timezone

    from app.models.rep_invite import RepInvite

    if not verify_invite_signature(raw):
        return InviteResolution(invite=None, reason="invalid_signature")

    token_hash = hash_invite_token(raw)
    invite = (
        db.query(RepInvite)
        .filter(RepInvite.token_hash == token_hash)
        .first()
    )
    if invite is None:
        return InviteResolution(invite=None, reason="not_found")
    if invite.revoked_at is not None:
        return InviteResolution(invite=None, reason="revoked")
    if invite.accepted_at is not None:
        return InviteResolution(invite=None, reason="accepted")
    if invite.expires_at <= datetime.now(timezone.utc):
        return InviteResolution(invite=None, reason="expired")

    return InviteResolution(invite=invite, reason=None)


# ---------------------------------------------------------------------------
# Password rules (activate)
# ---------------------------------------------------------------------------


class InvitePasswordError(ValueError):
    """Raised when the chosen activation password fails policy."""


def validate_activation_password(password: str, *, email: str) -> None:
    """Enforce activation password policy. Raises on violation.

    * min 10 characters
    * at least one ASCII letter AND at least one ASCII digit
    * must not contain the email's local part (case-insensitive),
      to stop ``alice@x.com → alice123`` style weak passwords
    """
    if len(password) < 10:
        raise InvitePasswordError("password must be at least 10 characters")
    if not any(c.isalpha() for c in password):
        raise InvitePasswordError("password must contain a letter")
    if not any(c.isdigit() for c in password):
        raise InvitePasswordError("password must contain a digit")

    local_part = email.split("@", 1)[0].strip().lower()
    if local_part and local_part in password.lower():
        raise InvitePasswordError("password must not contain the email's local part")
