"""app/models/desktop_auth_code.py — desktop OAuth one-time code (NUM-1466).

The return leg of the desktop Google-OAuth flow (RFC 8252, Authorization Code
+ PKCE for native apps). After Google's callback the backend has resolved the
user but MUST NOT put a session token on the ``numi://auth/callback`` deep-link
(any app on the machine can receive that URL). Instead it mints a single-use,
short-TTL (<=60s) **one-time code**, bound to the desktop's PKCE
``code_challenge``, and stores its SHA-256 hash here. The desktop then swaps
``{code, code_verifier}`` for a real session at ``/api/auth/desktop/exchange``
over TLS — that endpoint is the only place a session is ever issued.

Only the hash of the one-time code is persisted; the plaintext lives only in
the deep-link URL for the seconds between the browser redirect and the
exchange. Single-use is enforced by stamping ``used_at`` under a
``SELECT ... FOR UPDATE`` row lock at exchange time.

NOT ``__workspace_scoped__``: like ``meeting_api_tokens`` this table sits
*before* a workspace context exists (the exchange request is unauthenticated —
the row is exactly how we discover which user/workspace the caller is). Opting
into the workspace scope guard would be circular.
"""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# Result the exchange must produce for this code. Decided at callback time (we
# have already resolved membership there) so the exchange just executes it.
RESULT_SESSION = "session"
RESULT_ONBOARDING = "onboarding"


class DesktopAuthCode(Base):
    __tablename__ = "desktop_auth_codes"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # SHA-256 hex of the one-time code carried on numi://auth/callback?code=...
    # The exchange looks the row up by this hash; the plaintext is never stored.
    code_hash: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False, unique=True, index=True)
    # PKCE S256 challenge the desktop sent at /start (base64url, no padding).
    # The exchange requires SHA256(code_verifier) == this, so only the desktop
    # that began the flow (and holds the verifier) can redeem the code.
    code_challenge: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # RESULT_SESSION or RESULT_ONBOARDING (see constants above).
    result_kind: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # Set only when result_kind == RESULT_SESSION: the workspace the resolved
    # session should be scoped to (mirrors the web callback's membership pick).
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # now + <=60s. The exchange rejects a code past this instant.
    expires_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=False
    )
    # Stamped once, under a row lock, when the code is redeemed. A second
    # exchange with the same code finds used_at set and is rejected (replay).
    used_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
