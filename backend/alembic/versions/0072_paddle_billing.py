"""Paddle billing: subscription projection + webhook event ledger (NUM-1739)

Two tables backing the card-required 7-day-trial paywall.

``workspace_subscriptions`` is a one-row-per-workspace projection of the
workspace's current Paddle subscription. The hard gate reads it on every
request, so it is deliberately denormalised and overwritten in place
rather than derived from the event log at request time.

``paddle_webhook_events`` is the append-only ledger. The unique index on
``event_id`` is the idempotency key: Paddle retries any non-2xx delivery
and does not promise once-only semantics, so a duplicate must lose an
INSERT race instead of re-applying a status transition. The raw payload
is kept so a mis-projected row can be rebuilt without asking Paddle to
resend events it may no longer hold.

No backfill. Every pre-existing workspace is left with NO row, which the
service layer reads as ``status='none'``. That is the correct state: none
of them has ever been through Paddle checkout. Whether a row-less
workspace is allowed through is a policy decision owned by
``BILLING_ENFORCED`` + ``BILLING_LEGACY_WORKSPACE_GRANDFATHER``, not by
this migration — so this is a pure additive, zero-downtime change and
flipping the gate on is a separate, reversible act.

Revision ID: 0072
Revises: 0071
Create Date: 2026-11-05

NOTE: originally drafted against 0069 (origin/main's head at branch time).
NUM-1740 landed 0070/0071 first, so this re-points to 0071 to keep alembic
on a single head.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspace_subscriptions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("paddle_customer_id", sa.VARCHAR(), nullable=True),
        sa.Column("paddle_subscription_id", sa.VARCHAR(), nullable=True),
        sa.Column("paddle_price_id", sa.VARCHAR(), nullable=True),
        sa.Column("status", sa.VARCHAR(), nullable=False, server_default="none"),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("trial_ends_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("next_billed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("past_due_since", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("scheduled_change_action", sa.VARCHAR(), nullable=True),
        sa.Column("scheduled_change_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("canceled_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_event_occurred_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # One subscription row per workspace — the gate does a single lookup by
    # workspace_id on every request, and a second row would make "which one
    # is authoritative?" ambiguous at exactly the wrong moment.
    op.create_unique_constraint(
        "uq_workspace_subscriptions_workspace_id",
        "workspace_subscriptions",
        ["workspace_id"],
    )
    # Webhooks arrive keyed by Paddle subscription id, not workspace id, so
    # this is the lookup path for every inbound event. Unique because a
    # Paddle subscription belongs to exactly one workspace; a collision
    # means we mis-mapped custom_data and must fail loudly, not silently
    # move someone else's billing state.
    op.create_unique_constraint(
        "uq_workspace_subscriptions_paddle_subscription_id",
        "workspace_subscriptions",
        ["paddle_subscription_id"],
    )
    # Portal sessions and re-subscribe flows look up by customer id.
    op.create_index(
        "ix_workspace_subscriptions_paddle_customer_id",
        "workspace_subscriptions",
        ["paddle_customer_id"],
    )

    op.create_table(
        "paddle_webhook_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("event_id", sa.VARCHAR(), nullable=False),
        sa.Column("event_type", sa.VARCHAR(), nullable=False),
        sa.Column("occurred_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("paddle_subscription_id", sa.VARCHAR(), nullable=True),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "received_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    # THE idempotency key. Without this a Paddle retry storm replays
    # transitions and can resurrect a canceled workspace.
    op.create_unique_constraint(
        "uq_paddle_webhook_events_event_id", "paddle_webhook_events", ["event_id"]
    )
    op.create_index(
        "ix_paddle_webhook_events_event_type", "paddle_webhook_events", ["event_type"]
    )
    op.create_index(
        "ix_paddle_webhook_events_workspace_id", "paddle_webhook_events", ["workspace_id"]
    )
    op.create_index(
        "ix_paddle_webhook_events_paddle_subscription_id",
        "paddle_webhook_events",
        ["paddle_subscription_id"],
    )


def downgrade() -> None:
    op.drop_table("paddle_webhook_events")
    op.drop_table("workspace_subscriptions")
