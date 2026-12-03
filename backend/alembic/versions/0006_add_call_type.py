"""add call_type column to calls

Revision ID: 0006
Revises: 0005
Create Date: 2026-05-15
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            CREATE TYPE calltype AS ENUM (
                'cold_call', 'discovery', 'demo', 'follow_up', 'closing', 'other'
            );
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
    """)
    op.add_column(
        "calls",
        sa.Column(
            "call_type",
            postgresql.ENUM(name="calltype", create_type=False),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("calls", "call_type")
    bind = op.get_bind()
    postgresql.ENUM(name="calltype", create_type=False).drop(bind, checkfirst=True)
