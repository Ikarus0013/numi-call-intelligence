"""app/models/meeting_api_token.py — read-only API token (NUM-1066).

A long-lived, workspace-scoped, **read-only** bearer credential for the
sovereign meeting read surface (`/mcp/v1/...` + the MCP server). Minted by
``scripts/mint_meeting_api_token.py`` (or an admin), presented by external
tools (Claude via MCP, curl) that cannot do the interactive JWT/refresh dance.

Only the SHA-256 hash of the token is stored (``token_hash``) — the plaintext
is shown once at mint time and never persisted. See :mod:`app.core.api_token`.

NOT ``__workspace_scoped__``: this table *is* the auth boundary. The verifier
looks a token up by its hash with no workspace context (that is exactly how it
*discovers* which workspace the caller belongs to), so opting into the workspace
scope guard would be circular. Every read the token then authorizes IS
workspace-scoped, filtered by the ``workspace_id`` resolved from this row.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class MeetingApiToken(Base):
    __tablename__ = "meeting_api_tokens"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Human label so a workspace can tell its tokens apart ("Ruben's Claude").
    name: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # Non-secret leading slice (e.g. "numi_ro_1a2b3c4d") for display only.
    token_prefix: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # Capability scope: "read" (numi_ro_, MCP read surface) or "write"
    # (numi_rw_, capture-bot upload). Source of truth for the auth decision;
    # the prefix mirrors it. Defaults to "read" so every legacy row stays
    # read-only after the additive migration (NUM-1123).
    scope: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="read"
    )
    # NUM-1617: for write tokens, how an upload made with this token resolves
    # its workspace — "invite_nonce" (the shared capture-bot token, workspace
    # comes from the per-invite secret) or "token_workspace" (a per-install
    # desktop token, workspace is this row's). Ignored for read tokens.
    # Defaults to the fail-closed nonce rule so every legacy row keeps NUM-1335
    # behaviour after the additive migration.
    upload_binding: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default="invite_nonce"
    )
    # SHA-256 hex digest of the full token — the only copy we keep.
    token_hash: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, unique=True, index=True
    )
    # Who minted it. SET NULL on user deletion — the token keeps working.
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Bumped on every successful auth so an operator can spot stale/unused
    # tokens. Best-effort (not part of the auth decision).
    last_used_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # Revocation: a non-null value means the token is dead. No hard delete, so
    # an audit trail of "this token existed and was killed" survives.
    revoked_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
