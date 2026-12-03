import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class WorkspaceIntegrationInterest(Base):
    """One row per (workspace, tool slug) interest signal from onboarding (NUM-816).

    Demand ranking reads distinct workspaces per ``tool_slug``. ``other_text``
    is only populated for the ``other`` slug and is stored verbatim, capped at
    100 chars. It is operator-facing analytics data only and must NEVER be
    interpolated into an LLM prompt (NUM-746 prompt-injection rule).
    """

    __tablename__ = "workspace_integration_interest"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tool_slug: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    other_text: Mapped[str | None] = mapped_column(sa.VARCHAR(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
