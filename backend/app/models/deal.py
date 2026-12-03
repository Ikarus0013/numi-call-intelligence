import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Deal(Base):
    """A deal groups the calls that belong to one opportunity (NUM-857).

    Grouping is explicit (calls.deal_id) rather than inferred from
    crm_engagement_id so manually uploaded calls without CRM linkage can
    still form a deal. crm_deal_id is the optional HubSpot deal pointer
    for workspaces where the CRM integration exists.
    """

    __tablename__ = "deals"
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
    name: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    crm_deal_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )


class DealMemory(Base):
    """The persisted L6 cross-call memory for one deal (NUM-857).

    One row per deal, rebuilt deterministically from the per-call event
    timelines whenever a member call finishes analysis (see
    app/services/coaching_v2/deal_memory.py). Artifacts are stored in
    separate JSONB columns, mirroring how coaching_results stores its
    per-call artifacts. The prep brief is NOT stored: it is a pure render
    of these columns and is built at read time so the ledger stays the
    single source of truth.
    """

    __tablename__ = "deal_memories"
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
    deal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("deals.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    built_from_call_ids: Mapped[list] = mapped_column(JSONB, nullable=False)
    claim_ledger: Mapped[dict] = mapped_column(JSONB, nullable=False)
    contradictions: Mapped[list] = mapped_column(JSONB, nullable=False)
    what_changed: Mapped[list] = mapped_column(JSONB, nullable=False)
    promise_ledger: Mapped[list] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), onupdate=sa.func.now(), nullable=False
    )
