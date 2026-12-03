import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

UserRole = sa.Enum("manager", "rep", name="reprole")


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(sa.VARCHAR, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    role: Mapped[str] = mapped_column(UserRole, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    hubspot_owner_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    token_version: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.text("1")
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    google_subject: Mapped[str | None] = mapped_column(
        sa.VARCHAR, unique=True, nullable=True
    )
    active_workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
        nullable=True,
    )
    first_session_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    locale: Mapped[str | None] = mapped_column(
        sa.VARCHAR(length=2), nullable=True
    )
    # NUM-1545: first successful desktop exchange; gates the one-shot
    # desktop_app_first_opened event (idempotent across re-auths).
    desktop_first_opened_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # NUM-1740: one-click unsubscribe from the lifecycle sequences. The
    # engine excludes stamped users at evaluation time; transactional mail
    # (verify/reset/export) is unaffected.
    lifecycle_emails_opt_out_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
