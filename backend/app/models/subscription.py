"""app/models/subscription.py — Paddle billing state (NUM-1739).

Two tables, one job each:

``workspace_subscriptions``
    The *current* Paddle subscription for a workspace — one row per
    workspace. This is the authoritative account state the hard gate
    (:mod:`app.core.billing_gate`) reads on every request, so it is a
    denormalised projection of Paddle rather than an event log: the
    webhook handler overwrites ``status`` / ``trial_ends_at`` /
    ``next_billed_at`` in place.

``paddle_webhook_events``
    An append-only ledger of every Paddle ``event_id`` we have applied.
    Paddle retries on any non-2xx and does not guarantee once-only
    delivery, so the unique index on ``event_id`` is what makes the
    handler idempotent. Keeping the raw payload also means a bad
    projection can be replayed without asking Paddle to resend.

Out-of-order delivery is handled separately from replay: Paddle can
deliver ``subscription.activated`` before ``subscription.trialing``.
``last_event_occurred_at`` on the subscription row is the high-water
mark — an event whose ``occurred_at`` predates it is recorded in the
ledger but does NOT move ``status``.

Neither table sets ``__workspace_scoped__`` (NUM-457 guard), and that is
deliberate rather than an oversight. The primary read path is the webhook
handler looking a subscription up by ``paddle_subscription_id`` in order
to DISCOVER which workspace it belongs to: the workspace is the output of
that query, not an input, so a scoped query could never run — the same
justification the guard's allowlist already records for
``app/api/meetings.py`` (NUM-1176). Opting in would mean wrapping the
webhook path in the guard's bypass context manager and adding an
allowlist entry, i.e. trading a real guard for a rubber-stamped bypass.
(Spelled out rather than named, because ``tests/test_scope_guard.py``
greps for the bypass symbol and would otherwise flag this docstring as an
unlisted call site.)

Tenant isolation on these tables is instead enforced structurally:
``workspace_id`` is unique (one subscription per workspace),
``paddle_subscription_id`` is unique (one workspace per subscription), and
:func:`app.services.billing.mark_checkout_completed` refuses to re-map a
subscription id that another workspace already claims. Every read on
behalf of a user goes through ``workspace_id`` taken from the Principal,
never from request input.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# Paddle's five subscription statuses, verbatim. Stored as VARCHAR rather
# than a PG enum so a new Paddle status can never 500 the webhook handler
# on an INSERT — unknown values are rejected in the service layer, where
# the failure is a logged 422 instead of a transaction abort.
SUBSCRIPTION_STATUSES: frozenset[str] = frozenset(
    {"active", "trialing", "paused", "past_due", "canceled"}
)

# Our own pre-checkout state. A workspace that has signed up but never
# completed Paddle checkout has no Paddle subscription at all, and the
# gate must distinguish "never paid" from "canceled" to pick the right
# copy ("Start your trial" vs "Your subscription ended").
STATUS_NONE = "none"


class WorkspaceSubscription(Base):
    __tablename__ = "workspace_subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # Paddle identifiers. customer_id is set the moment checkout completes
    # and is what the customer-portal session is minted against, so it
    # outlives any single subscription (a re-subscribe reuses it).
    paddle_customer_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    paddle_subscription_id: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True, unique=True
    )
    # The price the workspace actually subscribed on. Recorded per-row
    # rather than read from config at display time so a config change
    # (PADDLE_PRICE_ID rotation, a price increase) cannot retroactively
    # misreport what an existing customer is paying.
    paddle_price_id: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    status: Mapped[str] = mapped_column(
        sa.VARCHAR, nullable=False, server_default=STATUS_NONE, default=STATUS_NONE
    )
    quantity: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.text("1"), default=1
    )
    trial_ends_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # Paddle's next_billed_at. During a trial this IS the conversion date,
    # which is what the UI counts down to.
    next_billed_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # When the subscription first entered past_due. The grace window
    # (BILLING_PAST_DUE_GRACE_DAYS) is measured from here, not from the
    # latest past_due webhook, so repeated dunning retries cannot keep
    # extending a delinquent account's access indefinitely.
    past_due_since: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # Set when the customer schedules a cancellation. Paddle keeps the
    # subscription 'active' until the period ends, so access must survive
    # until `scheduled_change_at` even though a cancel is pending.
    scheduled_change_action: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True
    )
    scheduled_change_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    canceled_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    # High-water mark for out-of-order webhook suppression (see module docstring).
    last_event_occurred_at: Mapped[datetime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )


class PaddleWebhookEvent(Base):
    __tablename__ = "paddle_webhook_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Paddle's event_id. The unique constraint is the idempotency key —
    # a duplicate delivery loses the INSERT race and is acked 200 without
    # re-applying the projection.
    event_id: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(sa.VARCHAR, nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=False
    )
    # Nullable: events for a subscription we cannot map to a workspace
    # (a Paddle-dashboard-created subscription, a test event) are still
    # recorded so the ledger is a complete audit trail.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    paddle_subscription_id: Mapped[str | None] = mapped_column(
        sa.VARCHAR, nullable=True, index=True
    )
    # True when this event moved workspace_subscriptions; False when it was
    # recorded but suppressed (stale occurred_at, unmappable workspace).
    applied: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false(), default=False
    )
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
