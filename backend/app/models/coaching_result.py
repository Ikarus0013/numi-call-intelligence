import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class CoachingResult(Base):
    __tablename__ = "coaching_results"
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
    call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("calls.id"), nullable=False, unique=True
    )
    overall_score: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    summary: Mapped[str] = mapped_column(sa.Text, nullable=False)
    strengths: Mapped[list] = mapped_column(JSONB, nullable=False)
    improvements: Mapped[list] = mapped_column(JSONB, nullable=False)
    objection_handling_score: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    discovery_score: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    issue_tags: Mapped[list] = mapped_column(JSONB, nullable=False)
    follow_up_email_subject: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    follow_up_email_body: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    bant_coverage_score: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    demo_engagement_score: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    deal_intelligence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_claude_response: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # NUM-336: v2 pipeline columns. All nullable so v1 rows remain valid.
    event_timeline: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    rubrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    critic_deltas: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    confidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # NUM-848: derived-detection findings (deterministic, Phase 1.5).
    derived_findings: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # NUM-850: per-call score audit ledger — every criterion's decision
    # chain (evidence, rubric line, rater, sanitizer, critic, final
    # points). Source of the UI audit-trail expander.
    score_audit_ledger: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # NUM-854: L5 synthesis — ONE priority coaching point with
    # should-have-said replay, ranked remaining findings, praise budget,
    # own-best/team-median baselines (aggregates only, BetrVG).
    synthesis: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    review_required: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    priority_coaching: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    pipeline_version: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # NUM-858: CRM-vs-reality (C9). crm_snapshot is the HubSpot deal dict
    # as fetched at coaching time. happy_ears_delta is the discrepancy list.
    # grounded_follow_up_email is the ledger-citation-only email draft.
    crm_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    happy_ears_delta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    grounded_follow_up_email: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
