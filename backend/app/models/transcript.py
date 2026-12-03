import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Transcript(Base):
    __tablename__ = "transcripts"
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
    language: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False, server_default="de")
    # NUM-845: faster-whisper language-detection probability [0, 1]. NULL on
    # rows created before this migration (language was hardcoded "de").
    language_confidence: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    full_text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    segments: Mapped[list] = mapped_column(JSONB, nullable=False)
    # NUM-845: aggregated ASR confidence derived from exp(avg_logprob) per
    # segment. NULL on pre-migration rows. Used by the V3 L0 trust gate.
    asr_mean_confidence: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    asr_min_confidence: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
