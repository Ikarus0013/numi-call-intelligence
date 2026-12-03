"""Chat conversation + message tables (NUM-1369, flagship Chat surface).

The Chat surface (NUM-1366) is a grounded Q&A over the caller's OWN meetings.
This module holds the persistence layer only; retrieval + EU-box answer
generation land on NUM-1366 once bge-m3 (NUM-1326) is live. Until then the
answer path streams an honest ``grounded:false`` refusal (see
``app.services.chat_retrieval``), so these tables store real user turns and
real (refusal) assistant turns — never mock data.

Both tables are workspace-scoped (``__workspace_scoped__ = True``) so the
NUM-457 scope guard forces a ``workspace_id`` predicate on every read/write.
Conversations additionally carry ``user_id``: a conversation is private to the
member who created it (own-conversations-only per the NUM-1369 contract), not
shared across the workspace.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# Assistant vs user turn. Kept as a small enum so a future "system" turn (e.g.
# a grounding preamble) is an additive value, not a free-text column.
ChatMessageRole = sa.Enum("user", "assistant", name="chatmessagerole")


class ChatConversation(Base):
    __tablename__ = "chat_conversations"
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
    # The member who owns this conversation. A conversation is private to its
    # creator (own-conversations-only): another member of the same workspace
    # must not be able to read it, so every conversation read filters on both
    # workspace_id AND user_id. CASCADE: the conversation dies with the user.
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Human-facing label; optional at creation, may be auto-derived later.
    title: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Bumped when a new message is appended so the index can sort by recency.
    updated_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Denormalized onto the message so message reads satisfy the scope guard
    # without a join back to the conversation.
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(ChatMessageRole, nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # Citations backing an assistant turn: list of {meeting_id, title, snippet}.
    # Empty until NUM-1366 retrieval lands; the honest refusal carries [].
    sources: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # True only when the answer is backed by retrieved own-meeting chunks.
    # The pre-retrieval refusal turn is always grounded=False.
    grounded: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false()
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
