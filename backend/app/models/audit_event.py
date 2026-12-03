"""Audit log models (NUM-404).

`audit_events` is the append-only, workspace-scoped security audit trail.
Rows are chained per workspace with a SHA-256 hash (`prev_hash` -> `row_hash`)
so any retroactive edit breaks the chain from that row forward and the
verifier (see :func:`app.services.audit.verify_chain`) can detect it.

Append-only is enforced three ways (defense in depth, plan §"Tamper
resistance"): the per-workspace hash chain, a DB ``BEFORE UPDATE OR DELETE``
trigger that raises (migration 0016), and (ops) a DB role that holds only
``INSERT, SELECT`` on the table.

`audit_retention_log` records purge/retention operations and is itself never
purged. It is deliberately *not* workspace-scope-guarded: the purge job is a
system actor that may sweep across workspaces.
"""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    # null = system/webhook actor (no user behind the action)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True
    )
    actor_type: Mapped[str] = mapped_column(sa.Text, nullable=False)  # user|system|api_key|webhook
    action_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    target_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # nullable for cross-cutting actions (e.g. account.delete)
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    audit_metadata: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
    )
    prev_hash: Mapped[bytes | None] = mapped_column(sa.LargeBinary, nullable=True)
    row_hash: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)
    # Set when GDPR PII redaction has nulled this row's actor PII. The hashes
    # are left untouched so chain linkage stays valid; the verifier skips the
    # content recompute for redacted rows (a documented transition).
    redacted_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )


class AuditRetentionLog(Base):
    __tablename__ = "audit_retention_log"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    operation: Mapped[str] = mapped_column(sa.Text, nullable=False)  # purge_expired|purge_pii
    rows_affected: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default=sa.text("0"))
    detail: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
