import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class IntegrationRequest(Base):
    """One member-level demand signal on /meet/integrations (NUM-1364).

    Unlike :class:`WorkspaceIntegrationInterest` (onboarding, one row per
    workspace+slug), this is per-user so the catalog can show request counts
    and a "requested by me" toggle. Exactly one of ``tool_key`` /
    ``other_url`` is set (DB CHECK):

    * ``tool_key`` rows are catalog requests, unique per
      (workspace, user, tool_key) so repeat requests can't inflate counts.
    * ``other_url`` rows are free-form "tool we missed" submissions. The URL
      is validated as http(s) at the API layer but stored raw — it is
      untrusted member input and must NEVER be rendered as a link / HTML
      without escaping, nor interpolated into an LLM prompt (NUM-746 rule).
    """

    __tablename__ = "integration_requests"
    __workspace_scoped__ = True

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
    tool_key: Mapped[str | None] = mapped_column(sa.VARCHAR(64), nullable=True)
    other_url: Mapped[str | None] = mapped_column(sa.TEXT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint(
            "workspace_id",
            "user_id",
            "tool_key",
            name="uq_integration_requests_ws_user_tool",
        ),
        sa.CheckConstraint(
            "(tool_key IS NULL) <> (other_url IS NULL)",
            name="ck_integration_requests_exactly_one_kind",
        ),
    )
