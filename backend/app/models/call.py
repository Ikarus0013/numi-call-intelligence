import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

CallSource = sa.Enum("hubspot", "manual_upload", "numi_capture", "fathom", name="callsource")
CallStatus = sa.Enum("pending", "transcribing", "analyzing", "done", "error", name="callstatus")
CallType = sa.Enum("cold_call", "discovery", "demo", "follow_up", "closing", "other", name="calltype")


class Call(Base):
    __tablename__ = "calls"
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
    rep_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True
    )
    source: Mapped[str] = mapped_column(CallSource, nullable=False)
    recording_url: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    call_date: Mapped[sa.DateTime | None] = mapped_column(sa.TIMESTAMP, nullable=True)
    prospect_type: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    call_type: Mapped[str | None] = mapped_column(CallType, nullable=True)
    status: Mapped[str] = mapped_column(CallStatus, nullable=False, server_default="pending")
    is_training_call: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.false())
    training_category: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    training_title: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    uploaded_by_rep_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=True
    )
    crm_engagement_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-857: optional membership in a deal (L6 cross-call memory). SET
    # NULL on deal deletion — the call and its coaching survive the deal.
    deal_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("deals.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Per-call override; NULL means fall back to the workspace's
    # default_rubric_template_id at coaching time.
    rubric_template_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-844: V3 L0 trust-gate outputs. `classified_call_type` is the
    # engine's own classification (discovery/demo/negotiation/internal/
    # no_show/voicemail/other) — plain VARCHAR, distinct from the
    # user-supplied `call_type` enum above. `scorability_verdict` is
    # "scorable" or "cannot_assess"; unscorable calls never get a score.
    # All NULL on rows processed before L0 existed.
    classified_call_type: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    call_type_confidence: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    scorability_verdict: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    scorability_reason: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-862 (D6): the L0 gate-input dict as the gate actually saw it
    # (incl. fail-open substitutions, named in `gates_skipped`). NULL on
    # rows processed before this column existed.
    trust_gate_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
    # NUM-670: stamped exactly once when the call transitions to ``done``
    # so the quota counter increment is idempotent across coaching retries.
    processed_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
