import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    slug: Mapped[str | None] = mapped_column(sa.VARCHAR, unique=True, nullable=True)
    default_rubric_template_id: Mapped[str] = mapped_column(
        sa.VARCHAR,
        nullable=False,
        server_default="generic_discovery",
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    consent_attested: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    consent_attested_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    consent_attested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    consent_copy_version: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    paywall_enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true(), default=True
    )
    calls_processed: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.text("0"), default=0
    )
    first_call_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    onboarded_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    pending_call_source: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True
    )
    plan: Mapped[str] = mapped_column(
        sa.Enum("free", "pilot", name="workspaceplan"),
        nullable=False,
        server_default="free",
        default="free",
    )
    # NUM-1100 (SProj3 §11-A): which product this workspace runs — the
    # sales-coaching app ('sales') or the dedicated meeting assistant
    # ('meeting', the default since NUM-1520). The frontend keys the (meet)
    # shell off this. Migration 0065 flipped the server_default and
    # backfilled every existing workspace to 'meeting'; a single workspace
    # flips back via scripts/set_product_mode.py --mode sales.
    product_mode: Mapped[str] = mapped_column(
        sa.VARCHAR,
        nullable=False,
        server_default="meeting",
        default="meeting",
    )
    paywall_unlocked_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    avv_signed_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    avv_signed_version: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    avv_signed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # NUM-711: activation funnel timestamps (NUM-693 / NUM-423 §2).
    activated_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    first_coaching_viewed_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # NUM-712: idempotency stamp for the `paywall_triggered` event.
    paywall_triggered_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # NUM-712: last computed gating state ('allowed' / 'gated'). The
    # quota_checked event fires only when this flips.
    last_quota_state: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-712: LOI signing stamps the admin CLI writes; drives loi_signed.
    loi_signed_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    loi_doc_url: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-1545: free-month promo credit, stamped once on the workspace's first
    # desktop sign-in. Billing consumes it when paid plans launch.
    desktop_promo_free_month: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    desktop_promo_free_month_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # NUM-1740: lifecycle-loop idempotency stamps. Gate the
    # first_meeting_recorded / first_meeting_summarized PostHog events and
    # drive the behavior-triggered email sequences.
    first_meeting_recorded_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    first_meeting_summarized_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    role: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
