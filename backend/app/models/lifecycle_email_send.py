"""Lifecycle email send log (NUM-1740).

One row per (user, sequence) dispatch. The UNIQUE constraint is the
engine's idempotency guarantee: each of the four lifecycle sequences can
reach a user at most once, ever — concurrent ticks and flag flips race on
the INSERT and the loser skips the send. Rows are kept (not deleted) so
the win-back / silence triggers can reason about what was already said.
"""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LifecycleEmailSend(Base):
    __tablename__ = "lifecycle_email_sends"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    sequence_key: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    # False when the Loops dispatch failed after the row was reserved; the
    # engine does not retry (a lifecycle nudge is not worth a dupe risk),
    # but the honest state is queryable.
    delivered: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true(), default=True
    )
    sent_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint(
            "user_id", "sequence_key", name="uq_lifecycle_send_user_sequence"
        ),
    )
