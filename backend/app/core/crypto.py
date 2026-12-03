"""app/core/crypto.py — reversible symmetric encryption for stored secrets (NUM-1248).

Deliberately NOT the pattern of :mod:`app.core.api_token`. That module stores a
one-way SHA-256 digest, which is correct for a bearer token we only ever
*compare* (a DB leak yields nothing usable). A Google OAuth **refresh token** is
different: it must be *replayed* to Google to mint access tokens, so it has to be
recoverable. This module wraps Fernet (AES-128-CBC + HMAC-SHA256, authenticated)
so a refresh token is stored as ciphertext at rest and decrypted only in-process,
at dispatch time.

Key material comes from ``CALENDAR_TOKEN_ENC_KEY`` — a urlsafe-base64-encoded
32-byte Fernet key. ``CALENDAR_TOKEN_ENC_KEY_PREVIOUS`` keeps an old key valid
for *decryption* during rotation (mirrors ``JWT_SECRET`` / ``JWT_SECRET_PREVIOUS``
in :mod:`app.core.config`): new ciphertext is always written with the primary
key; reads accept either. Generate a key with::

    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

If no key is configured the calendar-connect surface refuses to store a token it
cannot protect (503 / clear error) rather than persisting a plaintext secret.
``cryptography`` is already a dependency (Fernet ships with it; also pulled in
transitively by ``python-jose[cryptography]``).
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import settings


class CalendarTokenCryptoUnavailable(RuntimeError):
    """No usable ``CALENDAR_TOKEN_ENC_KEY`` is configured for this environment."""


class CalendarTokenDecryptError(RuntimeError):
    """Stored ciphertext could not be decrypted with any configured key."""


def is_configured() -> bool:
    """True when a primary encryption key is set (the connect surface can run)."""
    return bool(settings.calendar_token_enc_key)


def _build_cipher() -> MultiFernet:
    """Assemble the MultiFernet from the primary (+ optional previous) key.

    Built fresh each call rather than cached so a test/ops key rotation via
    ``settings`` is picked up immediately; Fernet construction is cheap.
    """
    keys = [settings.calendar_token_enc_key, settings.calendar_token_enc_key_previous]
    active = [k for k in keys if k]
    if not active:
        raise CalendarTokenCryptoUnavailable(
            "CALENDAR_TOKEN_ENC_KEY is not set; Google Calendar refresh tokens "
            "cannot be encrypted or decrypted in this environment."
        )
    try:
        return MultiFernet([Fernet(k.encode("utf-8")) for k in active])
    except (ValueError, TypeError) as exc:
        raise CalendarTokenCryptoUnavailable(
            "CALENDAR_TOKEN_ENC_KEY is not a valid Fernet key (expected a "
            "urlsafe-base64-encoded 32-byte key)."
        ) from exc


def encrypt(plaintext: str) -> str:
    """Return the Fernet ciphertext (str) for *plaintext*, using the primary key."""
    return _build_cipher().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    """Return the plaintext for *ciphertext*, trying every configured key.

    Raises :class:`CalendarTokenDecryptError` if no key can authenticate the
    token (key rotated without keeping the previous key, or ciphertext tampered).
    """
    try:
        return _build_cipher().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise CalendarTokenDecryptError(
            "Stored calendar refresh token could not be decrypted (encryption "
            "key rotated without retaining the previous key, or ciphertext "
            "corrupted)."
        ) from exc
