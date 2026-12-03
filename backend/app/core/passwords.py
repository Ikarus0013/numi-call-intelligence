"""app/core/passwords.py — argon2id password hashing with bcrypt legacy support.

Public API
----------
hash_password(plaintext)            -> str
    Hash a new password. Returns a PHC-format string.

verify_password(plaintext, stored)  -> tuple[bool, bool]
    Returns (ok, needs_rehash). needs_rehash is True when the caller should
    store a new hash: bcrypt upgrade, param drift, or pepper rotation.

dummy_verify()                      -> None
    Constant-time no-op for the user-not-found branch. Burn CPU so timing
    cannot distinguish "wrong password" from "unknown user".

Pepper (optional)
-----------------
Set PASSWORD_PEPPER (UTF-8 string) to HMAC-SHA256-preprocess every plaintext
before hashing. Set PASSWORD_PEPPER_PREVIOUS for rotation: verify tries both
and signals needs_rehash=True when the previous pepper matched so callers
re-hash with the current pepper on the next write-back.

Legacy bcrypt
-------------
Hashes starting with "$2b$" / "$2a$" / "$2y$" are treated as bcrypt.
Successful bcrypt verify always returns needs_rehash=True so callers upgrade
to argon2id on the next write-back. bcrypt is never used for new writes.
"""

from __future__ import annotations

import hashlib
import hmac
import os

import argon2
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

try:
    import bcrypt as _bcrypt

    _BCRYPT_AVAILABLE = True
except ImportError:  # pragma: no cover
    _BCRYPT_AVAILABLE = False

# ---------------------------------------------------------------------------
# Argon2id hasher — OWASP recommended minimums (as of 2024)
# ---------------------------------------------------------------------------
_HASHER = PasswordHasher(
    time_cost=2,
    memory_cost=19_456,  # KiB (~19 MiB)
    parallelism=1,
    hash_len=32,
    salt_len=16,
    type=argon2.Type.ID,
)

# Pre-computed dummy hash used exclusively in dummy_verify().
# Having it pre-computed means dummy_verify() only runs the *verify* half of
# argon2id — same as verify_password() — keeping timing aligned.
_DUMMY_HASH: str = _HASHER.hash("__numi_dummy_placeholder__")


# ---------------------------------------------------------------------------
# Pepper helpers
# ---------------------------------------------------------------------------


def _hmac_pepper(plaintext: str, pepper: str) -> str:
    """Return HMAC-SHA256(plaintext, pepper) as a lowercase hex digest."""
    return hmac.new(
        pepper.encode("utf-8"),
        plaintext.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _pepper_candidates(plaintext: str) -> list[tuple[str, bool]]:
    """Return [(candidate, pepper_was_rotated)] to try in verify order.

    pepper_was_rotated=True signals that the match was against the *previous*
    pepper, so the caller should re-hash using the current pepper.

    With no pepper env-vars configured the list is just [(plaintext, False)].
    """
    current = os.getenv("PASSWORD_PEPPER")
    previous = os.getenv("PASSWORD_PEPPER_PREVIOUS")
    result: list[tuple[str, bool]] = []
    if current:
        result.append((_hmac_pepper(plaintext, current), False))
    if previous:
        result.append((_hmac_pepper(plaintext, previous), True))
    if not current:
        result.append((plaintext, False))
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def hash_password(plaintext: str) -> str:
    """Hash *plaintext* with argon2id (+ optional current pepper).

    Returns a PHC-format string ready for database storage.
    Never uses bcrypt; bcrypt is legacy-read-only.

    Raises
    ------
    ValueError
        If *plaintext* is empty.
    """
    if not plaintext:
        raise ValueError("plaintext must not be empty")
    # _pepper_candidates[0] is always the current-pepper candidate
    peppered, _ = _pepper_candidates(plaintext)[0]
    return _HASHER.hash(peppered)


def verify_password(plaintext: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify *plaintext* against *stored_hash*.

    Parameters
    ----------
    plaintext
        The password the user submitted.
    stored_hash
        The hash stored in the database (argon2id PHC string or bcrypt hash).

    Returns
    -------
    (ok, needs_rehash)
        ok           — True if the password matches.
        needs_rehash — True when the caller should re-hash and persist the new
                       value on the next write-back:
                       * stored_hash is bcrypt — upgrade to argon2id
                       * argon2id params drifted from current _HASHER config
                       * pepper rotation — matched the *previous* pepper
    """
    if stored_hash.startswith(("$2b$", "$2a$", "$2y$")):
        return _verify_bcrypt(plaintext, stored_hash)
    return _verify_argon2id(plaintext, stored_hash)


def dummy_verify() -> None:
    """Burn argon2id CPU time to neutralise user-enumeration timing attacks.

    Call this in the *user-not-found* branch before returning 401, so that
    measuring response time cannot distinguish "wrong password" from "unknown
    user".
    """
    try:
        _HASHER.verify(_DUMMY_HASH, "__numi_dummy_placeholder__")
    except Exception:  # pragma: no cover — should always match
        pass


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _verify_argon2id(plaintext: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify an argon2id PHC hash against all pepper candidates."""
    for candidate, pepper_rotated in _pepper_candidates(plaintext):
        try:
            _HASHER.verify(stored_hash, candidate)
        except VerifyMismatchError:
            continue  # try next pepper candidate
        except (VerificationError, InvalidHashError):
            return False, False
        # Verify passed — check for param drift or pepper rotation
        needs_rehash = pepper_rotated or _HASHER.check_needs_rehash(stored_hash)
        return True, needs_rehash
    return False, False


def _verify_bcrypt(plaintext: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify a legacy bcrypt hash.

    Always returns needs_rehash=True on success — bcrypt hashes must be
    upgraded to argon2id on the next successful write-back.

    Tries all pepper candidates **plus** raw plaintext (no pepper) because
    bcrypt hashes may have been created before pepper was introduced.
    """
    if not _BCRYPT_AVAILABLE:  # pragma: no cover
        return False, False

    candidates = [c for c, _ in _pepper_candidates(plaintext)]
    if plaintext not in candidates:
        # Legacy hashes stored without any pepper — always try raw plaintext
        candidates.append(plaintext)

    stored_bytes = stored_hash.encode("utf-8")
    for candidate in candidates:
        try:
            if _bcrypt.checkpw(candidate.encode("utf-8"), stored_bytes):
                return True, True  # always needs_rehash for bcrypt
        except Exception:
            continue
    return False, False
