"""app/core/api_token.py — read-only API token minting + verification (NUM-1066).

The sovereign meeting-assistant read surface (`/mcp/v1/...`, MCP server) is
consumed by an *external* tool — Claude, via an MCP server, or a plain curl —
that has no interactive login and cannot juggle a 15-minute JWT + refresh
dance. It needs a long-lived, workspace-scoped, **read-only** credential.

This module mints such tokens. The plaintext token is shown exactly once at
mint time; only its SHA-256 hash is persisted (``meeting_api_tokens.token_hash``),
so a database leak never yields a usable credential. The token carries a
recognizable ``numi_ro_`` prefix ("read-only") so it is obvious in logs/configs
that it is *not* a full-access JWT, and so the auth layer can route it to the
token verifier instead of the JWT verifier.

Design notes
------------
- **No expiry column (yet).** Tokens are revoked explicitly by stamping
  ``revoked_at``; there is no built-in TTL. A token is a bearer credential —
  treat it like a password. Rotation = mint new, revoke old.
- **Constant-time compare via the DB.** We look the token up *by its hash*
  (an indexed equality on a 64-char hex digest), so there is no plaintext
  compare in Python and no timing side channel on the secret itself.
- **Prefix is not a secret.** ``token_prefix`` (the first 16 chars, e.g.
  ``numi_ro_1a2b3c4d``) is stored in the clear purely to let a human tell two
  tokens apart in the mint output / admin views. It is far too short to brute.
"""

from __future__ import annotations

import hashlib
import secrets

# All read-only meeting API tokens start with this. The auth layer keys off it
# to decide "verify as API token" vs "verify as JWT", and it makes an
# accidentally-committed token grep-able.
TOKEN_PREFIX = "numi_ro_"

# Write-capable tokens (NUM-1123) carry a DISTINCT prefix so a read-only token
# can never be silently accepted on a write path, and vice versa. The capture
# bot (NUM-1118) holds one of these to POST audio to /meetings/upload. A write
# token is a superset credential — treat it with more care than a read token.
WRITE_TOKEN_PREFIX = "numi_rw_"

# Token scopes; also persisted on ``meeting_api_tokens.scope`` as the source of
# truth. The prefix mirrors the scope so it is obvious in logs/configs.
SCOPE_READ = "read"
SCOPE_WRITE = "write"

# How an upload made with a WRITE token binds to a workspace (NUM-1617).
# Persisted on ``meeting_api_tokens.upload_binding``; the auth layer reads it,
# never the request body, so a caller cannot pick its own binding rule.
#
# * ``invite_nonce`` (default) — the Vexa capture bot. ONE static token is
#   shared across every workspace, so the token's own workspace says nothing
#   about where a capture belongs; it must be resolved from the per-invite
#   secret the capture echoes back (NUM-1335). No nonce -> refuse.
# * ``token_workspace`` — a per-install desktop capture token, minted by a
#   signed-in member for their own workspace. Here the token's workspace IS
#   authoritative, exactly as a session JWT's is, and there is no invite to
#   bind to. Requiring a nonce made every desktop capture unuploadable.
BINDING_INVITE_NONCE = "invite_nonce"
BINDING_TOKEN_WORKSPACE = "token_workspace"

_PREFIX_BY_SCOPE = {SCOPE_READ: TOKEN_PREFIX, SCOPE_WRITE: WRITE_TOKEN_PREFIX}

# Length (bytes) of the random secret appended after the prefix. 32 bytes ->
# 43 url-safe base64 chars -> ~256 bits of entropy.
_SECRET_BYTES = 32

# How much of the full token we persist in the clear for display/identification.
_DISPLAY_PREFIX_LEN = 16


def generate_token(scope: str = SCOPE_READ) -> str:
    """Return a fresh plaintext token, shown once.

    ``scope`` picks the prefix: ``numi_ro_...`` (read) or ``numi_rw_...`` (write).
    """
    try:
        prefix = _PREFIX_BY_SCOPE[scope]
    except KeyError:
        raise ValueError(f"unknown token scope {scope!r}; expected 'read' or 'write'")
    return prefix + secrets.token_urlsafe(_SECRET_BYTES)


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest persisted in ``token_hash``.

    SHA-256 (not bcrypt) is deliberate: the token is high-entropy random, so a
    fast hash is fine — there is nothing to brute-force — and an *equality*
    lookup on the digest is what makes the DB the constant-time comparator.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def display_prefix(token: str) -> str:
    """Return the non-secret leading slice stored for human identification."""
    return token[:_DISPLAY_PREFIX_LEN]


def looks_like_api_token(credential: str) -> bool:
    """True if *credential* is a meeting API token (read OR write), not a JWT."""
    return credential.startswith((TOKEN_PREFIX, WRITE_TOKEN_PREFIX))


def looks_like_write_token(credential: str) -> bool:
    """True if *credential* is a write-capable API token (``numi_rw_``)."""
    return credential.startswith(WRITE_TOKEN_PREFIX)


def token_scope(credential: str) -> str | None:
    """Return the scope encoded in *credential*'s prefix, or None if not a token."""
    if credential.startswith(WRITE_TOKEN_PREFIX):
        return SCOPE_WRITE
    if credential.startswith(TOKEN_PREFIX):
        return SCOPE_READ
    return None
