"""chat conversations + messages (NUM-1369, flagship Chat surface)

Additive only: two new tables behind the CHAT_ENABLED router (NUM-1369).
``chat_conversations`` is a private-to-its-owner thread (workspace_id +
user_id); ``chat_messages`` are the user/assistant turns, workspace_id
denormalized on so message reads satisfy the NUM-457 scope guard without a
join. Retrieval + grounded answers land on NUM-1366; until then the assistant
turn is an honest grounded=false refusal, so ``sources`` is nullable and
``grounded`` defaults false.

Revision ID: 0057
Revises: 0056
Create Date: 2026-08-05

Note on numbering: several in-flight PRs branch off 0056; whichever lands
first takes 0057 on main and the rest rebase-renumber. If this collides at
merge, bump the revision id + down_revision to the new head — the table DDL
is unaffected.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL has no CREATE TYPE IF NOT EXISTS; guard idempotently.
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE chatmessagerole AS ENUM ('user', 'assistant');
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)

    op.create_table(
        "chat_conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.VARCHAR(), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_chat_conversations_workspace_id", "chat_conversations", ["workspace_id"]
    )
    op.create_index(
        "ix_chat_conversations_user_id", "chat_conversations", ["user_id"]
    )

    op.create_table(
        "chat_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role",
            postgresql.ENUM(name="chatmessagerole", create_type=False),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sources", JSONB, nullable=True),
        sa.Column(
            "grounded", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_chat_messages_workspace_id", "chat_messages", ["workspace_id"]
    )
    op.create_index(
        "ix_chat_messages_conversation_id", "chat_messages", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_chat_messages_conversation_id", table_name="chat_messages")
    op.drop_index("ix_chat_messages_workspace_id", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("ix_chat_conversations_user_id", table_name="chat_conversations")
    op.drop_index(
        "ix_chat_conversations_workspace_id", table_name="chat_conversations"
    )
    op.drop_table("chat_conversations")
    op.execute("DROP TYPE IF EXISTS chatmessagerole")
