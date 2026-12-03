import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import INET, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AVVSignature(Base):
    """Append-only ledger of AVV (Data Processing Agreement) signatures.

    One row per "I agree on behalf of my organization" click. The denormalised
    ``workspaces.avv_signed_at`` / ``avv_signed_version`` columns track the
    latest signature for fast read-side checks; this table is the audit trail.
    """

    __tablename__ = "avv_signatures"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    signed_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    avv_version: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    locale: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    pdf_object_key: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    pdf_sha256: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
