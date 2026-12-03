"""Data export ledger (NUM-696, sibling of account_deletion).

GDPR Article 15 right-of-access requests. One row per requested export:
the worker picks up `pending` rows, assembles a ZIP of the user's data,
uploads to MinIO, and flips `status` to `ready` with `object_key` and
`expires_at` set. Rows are user-keyed (`rep_id`), not workspace-keyed —
an Article 15 export spans every workspace the user belongs to.
"""

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

DataExportStatus = sa.Enum(
    "pending", "building", "ready", "expired", "failed",
    name="dataexportstatus",
)


class DataExport(Base):
    __tablename__ = "data_exports"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    rep_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        DataExportStatus, nullable=False, server_default="pending"
    )
    object_key: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    byte_size: Mapped[int | None] = mapped_column(sa.BigInteger(), nullable=True)
    sha256: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    ready_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    error: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
