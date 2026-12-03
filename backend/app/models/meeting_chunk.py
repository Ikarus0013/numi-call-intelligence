"""Meeting retrieval chunks (NUM-1378), the vector corpus behind Chat (NUM-1366).

Chat answers grounded questions over the caller's OWN meetings. That needs a
per-passage vector store the flagship can run bge-m3 top-k against — and it did
not exist: the only pgvector column in the schema lives on ``transcripts``,
which is FK'd to ``calls`` (the sales-call insights RAG), never to ``meetings``.
So a meeting is chunked into short passages, each embedded on the in-EU bge-m3
server (NUM-1049/NUM-1326) and stored here with the timestamps + speaker needed
to cite the exact moment back to the user.

Mirrors the ``transcripts`` pattern deliberately: the ``embedding vector(1024)``
column is added by the migration (0059) and queried via raw SQL, NOT declared
on this ORM model — so importing the model never requires the pgvector type to
be installed, and a pgvector-less DB image degrades to "no rows searchable"
(retrieval filters ``embedding IS NOT NULL``) instead of failing to boot. Same
resilience `transcripts` relies on.

Workspace-scoped (``__workspace_scoped__ = True``) so the NUM-457 scope guard
forces a ``workspace_id`` predicate on every ORM read/write; retrieval
additionally filters ``meeting_id = ANY(allowed_meeting_ids)`` so a caller only
ever grounds answers on meetings they may see (own meetings today; NUM-1361
group ACL widens that set at the call site, not here).
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class MeetingChunk(Base):
    __tablename__ = "meeting_chunks"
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
    # The meeting this passage came from. CASCADE: chunks die with the meeting,
    # so a delete/re-run never leaves orphaned vectors retrievable.
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Position of this passage within the meeting (0-based). Unique per meeting
    # so re-chunking is a clean delete-then-insert (idempotent), and history
    # reads back in transcript order.
    ordinal: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    # Span of the passage in seconds from meeting start (first segment's start,
    # last segment's end). Same unit as ``meetings.segments[].start/end`` and the
    # FE deep-link contract (NUM-1366 sources.ts_start/ts_end). Nullable because
    # a segment may lack timing.
    ts_start: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    ts_end: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    # Dominant speaker label for the passage, or NULL when it spans speakers.
    # Neutral "Speaker N" (or the user's name overlay), never rep/prospect.
    speaker: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # The passage text that is embedded AND surfaced verbatim as the citation
    # ``quote``. Attribution-prefixed lines (``[speaker] utterance``) so the
    # answer model can attribute and the user sees who said it.
    text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )

    __table_args__ = (
        sa.UniqueConstraint("meeting_id", "ordinal", name="uq_meeting_chunks_meeting_ordinal"),
    )
