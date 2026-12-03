"""calendar connection failure backoff + nullable refresh token (NUM-1340)

From the NUM-1328 calendar-surface security sweep. Two resilience columns on
``google_calendar_connections`` plus a widening of the refresh-token column:

  * ``consecutive_failure_count`` / ``next_retry_at`` — the dispatcher counts
    consecutive NON-terminal refresh failures (403 Calendar-API-disabled, 429,
    5xx, transport errors — everything that is not ``invalid_grant``), backs off
    exponentially, and flips the connection to ``status = "error"`` once the
    count crosses its threshold. Before this, such a connection stayed
    ``connected`` and the 30s poller retried it forever (~2,880 refresh POSTs/day
    against one shared GOOGLE_CLIENT_ID), so one tenant's misconfigured Workspace
    degraded every tenant's quota.
  * ``refresh_token_ciphertext`` becomes NULLABLE — a connection flipped to
    ``revoked`` (Google rejected the token, or the encryption key rotated without
    retaining the previous one) nulls the dead secret rather than retaining a
    token that can never be replayed.

Revision ID: 0062
Revises: 0060
Create Date: 2026-07-31

Renumbered from 0056 -> 0062 (2026-08-06): the original 0056 slot was taken on
main by 0056_reembed_transcripts_bge_m3_1024 (bge-m3 reembed). Chained after the
current main head 0060_meeting_chunks. 0061 is reserved for NUM-1359 (ACL model).
"""

import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "google_calendar_connections",
        sa.Column(
            "consecutive_failure_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "google_calendar_connections",
        sa.Column("next_retry_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )
    op.alter_column(
        "google_calendar_connections",
        "refresh_token_ciphertext",
        existing_type=sa.VARCHAR(),
        nullable=True,
    )


def downgrade() -> None:
    # Reads any live NULL ciphertext back to empty string so the NOT NULL can be
    # restored without a failure (a revoked/nulled connection is unusable anyway).
    op.execute(
        "UPDATE google_calendar_connections "
        "SET refresh_token_ciphertext = '' "
        "WHERE refresh_token_ciphertext IS NULL"
    )
    op.alter_column(
        "google_calendar_connections",
        "refresh_token_ciphertext",
        existing_type=sa.VARCHAR(),
        nullable=False,
    )
    op.drop_column("google_calendar_connections", "next_retry_at")
    op.drop_column("google_calendar_connections", "consecutive_failure_count")
