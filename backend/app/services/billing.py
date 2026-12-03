"""app/services/billing.py — Paddle subscription state + access decision (NUM-1739).

This module owns two things and nothing else:

1. **The access decision.** :func:`check_workspace_billing` is the single
   place that answers "may this workspace use the product?". The hard gate
   middleware, ``GET /billing/subscription`` and ``/auth/v2/me`` all call
   it, so the gate can never disagree with what the UI tells the user.

2. **The webhook projection.** :func:`apply_webhook_event` folds a Paddle
   notification into ``workspace_subscriptions``, with replay and
   out-of-order protection.

Deliberately NOT a paywall over the NUM-670 free-tier quota. That logic
(:mod:`app.services.quota`) counts processed calls on the legacy sales
funnel and unlocks on a booked pilot call; it is a usage meter with a
booking CTA, not a payment gate, and the two are left completely
independent. A workspace can be quota-gated and billing-fine, or the
reverse.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import billing_enforced, settings
from app.models.subscription import (
    STATUS_NONE,
    SUBSCRIPTION_STATUSES,
    PaddleWebhookEvent,
    WorkspaceSubscription,
)
from app.models.workspace import Workspace

log = logging.getLogger(__name__)

DenyReason = Literal[
    "no_subscription",  # never completed checkout
    "trial_expired_unpaid",  # trial ended and conversion did not succeed
    "past_due_grace_elapsed",  # dunning window exhausted
    "paused",
    "canceled",
]

AllowReason = Literal[
    "not_enforced",  # BILLING_ENFORCED=false (kill switch / pre-launch)
    "grandfathered",  # workspace predates the billing cutover
    "trialing",
    "active",
    "past_due_grace",  # delinquent but inside the dunning window
]

# Paddle statuses that mean "the customer is in good standing right now".
_GOOD_STANDING: frozenset[str] = frozenset({"trialing", "active"})


# ---------------------------------------------------------------------------
# Access decision
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BillingState:
    """Resolved billing posture for one workspace."""

    allowed: bool
    # Paddle's status, or 'none' when the workspace has never checked out.
    status: str
    allow_reason: AllowReason | None
    deny_reason: DenyReason | None
    enforced: bool
    trial_ends_at: datetime | None
    next_billed_at: datetime | None
    # Days left in the trial, floor-0. None when not trialing.
    trial_days_remaining: int | None
    # True when a cancellation is scheduled but access continues until
    # `scheduled_change_at`. The UI needs this to say "ends on <date>"
    # rather than claiming the subscription is simply active.
    cancel_scheduled_at: datetime | None
    paddle_customer_id: str | None
    paddle_subscription_id: str | None


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _grandfather_cutoff() -> datetime | None:
    """Parse BILLING_GRANDFATHER_BEFORE, or None when unset/unparseable.

    An unparseable value returns None (no grandfathering) and logs. That is
    the strict direction, but it is also the loud one: a typo means
    pre-cutover workspaces hit the gate and complain immediately, which is
    recoverable, whereas silently treating a typo as "grandfather
    everything" would make the gate quietly inert and we would ship a
    paywall that charges nobody.
    """
    raw = (settings.billing_grandfather_before or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        log.error(
            "BILLING_GRANDFATHER_BEFORE=%r is not ISO-8601; no workspace will "
            "be grandfathered",
            raw,
        )
        return None
    return _ensure_utc(parsed)


def check_workspace_billing(
    workspace: Workspace | None,
    subscription: WorkspaceSubscription | None,
    *,
    now: datetime | None = None,
) -> BillingState:
    """Resolve whether *workspace* may use the product.

    Pure function of the two rows plus config — no DB access — so the gate
    can call it on a cheap two-column read and the tests can enumerate
    every transition without fixtures.

    ``now`` is an injection seam for tests; defaults to current UTC.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    now = _ensure_utc(now)

    status = subscription.status if subscription is not None else STATUS_NONE
    trial_ends_at = _ensure_utc(subscription.trial_ends_at) if subscription else None
    next_billed_at = _ensure_utc(subscription.next_billed_at) if subscription else None
    scheduled_at = (
        _ensure_utc(subscription.scheduled_change_at) if subscription else None
    )
    cancel_scheduled_at = (
        scheduled_at
        if subscription is not None and subscription.scheduled_change_action == "cancel"
        else None
    )
    trial_days_remaining: int | None = None
    if status == "trialing" and trial_ends_at is not None:
        trial_days_remaining = max(0, (trial_ends_at - now).days)

    def _state(
        allowed: bool,
        *,
        allow: AllowReason | None = None,
        deny: DenyReason | None = None,
        enforced: bool = True,
    ) -> BillingState:
        return BillingState(
            allowed=allowed,
            status=status,
            allow_reason=allow,
            deny_reason=deny,
            enforced=enforced,
            trial_ends_at=trial_ends_at,
            next_billed_at=next_billed_at,
            trial_days_remaining=trial_days_remaining,
            cancel_scheduled_at=cancel_scheduled_at,
            paddle_customer_id=(
                subscription.paddle_customer_id if subscription else None
            ),
            paddle_subscription_id=(
                subscription.paddle_subscription_id if subscription else None
            ),
        )

    # 1. Kill switch / pre-launch. Checked FIRST so an incident flip opens
    #    the gate regardless of every other consideration.
    if not billing_enforced():
        return _state(True, allow="not_enforced", enforced=False)

    # 2. Pre-cutover workspaces. Every pilot account and both of Ron's
    #    workspaces predate Paddle entirely and have never seen a checkout;
    #    without this, turning the gate on would lock them out instantly.
    cutoff = _grandfather_cutoff()
    if (
        cutoff is not None
        and workspace is not None
        and _ensure_utc(workspace.created_at) is not None
        and _ensure_utc(workspace.created_at) < cutoff
    ):
        return _state(True, allow="grandfathered")

    # 3. Good standing. Note that a scheduled cancellation leaves Paddle's
    #    status 'active' until the period actually ends, so the paid-for
    #    remainder is honoured here with no special case.
    if status in _GOOD_STANDING:
        # A 'trialing' row whose trial end is well past means OUR projection
        # is stale, not that the customer is delinquent — Paddle would have
        # charged the card and sent subscription.activated (or past_due). We
        # allow access and log, because punishing a customer for our own
        # missed webhook is the worse failure.
        if (
            status == "trialing"
            and trial_ends_at is not None
            and trial_ends_at < now - timedelta(days=1)
        ):
            log.warning(
                "billing: subscription %s still 'trialing' but trial ended %s "
                "— projection is stale, allowing access",
                subscription.paddle_subscription_id if subscription else "?",
                trial_ends_at.isoformat(),
            )
        return _state(
            True, allow="trialing" if status == "trialing" else "active"
        )

    # 4. Delinquent but inside the dunning grace window.
    if status == "past_due":
        since = _ensure_utc(subscription.past_due_since) if subscription else None
        grace = timedelta(days=settings.billing_past_due_grace_days)
        # A missing past_due_since (projection written before this column was
        # populated, or an out-of-order first event) is treated as "just
        # became past_due" so the customer still gets the full window.
        if since is None or (now - since) < grace:
            return _state(True, allow="past_due_grace")
        return _state(False, deny="past_due_grace_elapsed")

    if status == "paused":
        return _state(False, deny="paused")

    if status == "canceled":
        return _state(False, deny="canceled")

    # 5. status == 'none' (or an unrecognised value). Never checked out.
    if status not in SUBSCRIPTION_STATUSES and status != STATUS_NONE:
        # A status Paddle added after we shipped. Deny, but loudly — the
        # alternative (allow unknown) turns any future Paddle status into a
        # silent free pass.
        log.error("billing: unrecognised subscription status %r — denying", status)
    return _state(False, deny="no_subscription")


# ---------------------------------------------------------------------------
# Repository helpers
# ---------------------------------------------------------------------------


def get_subscription_row(
    db: Session, workspace_id: uuid.UUID
) -> WorkspaceSubscription | None:
    return (
        db.query(WorkspaceSubscription)
        .filter(WorkspaceSubscription.workspace_id == workspace_id)
        .first()
    )


def resolve_billing_state(
    db: Session, workspace_id: uuid.UUID, *, now: datetime | None = None
) -> BillingState:
    """Load both rows and resolve. The convenience path for API handlers."""
    workspace = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    return check_workspace_billing(
        workspace, get_subscription_row(db, workspace_id), now=now
    )


def upsert_subscription_row(
    db: Session, workspace_id: uuid.UUID
) -> WorkspaceSubscription:
    """Return the workspace's subscription row, creating an empty one if absent.

    Races on the unique constraint are resolved by re-reading rather than
    failing: two concurrent webhook deliveries for the same new
    subscription must not 500 one of themselves, because Paddle would then
    retry forever against an endpoint that works fine on its own.
    """
    row = get_subscription_row(db, workspace_id)
    if row is not None:
        return row
    # SAVEPOINT, not a bare flush: a plain db.rollback() on the unique-
    # constraint violation would discard the CALLER's whole transaction,
    # not just this INSERT.
    try:
        with db.begin_nested():
            row = WorkspaceSubscription(
                id=uuid.uuid4(), workspace_id=workspace_id, status=STATUS_NONE
            )
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = get_subscription_row(db, workspace_id)
        if existing is None:  # pragma: no cover — only on a vanished workspace
            raise
        return existing
    return row


def _iso(dt: datetime | None) -> str | None:
    dt = _ensure_utc(dt)
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def billing_block(state: BillingState) -> dict:
    """Serialised billing posture — shared by the API, /me and the 402 body.

    One shape everywhere so the checkout gate renders identically whether
    it learned the state from a poll or from an intercepted 402.
    """
    return {
        "status": state.status,
        "allowed": state.allowed,
        "enforced": state.enforced,
        "allow_reason": state.allow_reason,
        "deny_reason": state.deny_reason,
        "trial_ends_at": _iso(state.trial_ends_at),
        "next_billed_at": _iso(state.next_billed_at),
        "trial_days_remaining": state.trial_days_remaining,
        "cancel_scheduled_at": _iso(state.cancel_scheduled_at),
        "trial_days": settings.billing_trial_days,
        "price_cents": settings.billing_price_cents,
        "price_currency": settings.billing_price_currency,
    }


def billing_402_body(state: BillingState) -> dict:
    """402 Payment Required envelope emitted by the hard gate."""
    return {
        "error": "billing_required",
        "reason": state.deny_reason,
        "message": _DENY_MESSAGES.get(
            state.deny_reason or "", "A subscription is required to continue."
        ),
        "billing": billing_block(state),
    }


# User-facing copy per deny reason. No em-dashes (house style).
_DENY_MESSAGES: dict[str, str] = {
    "no_subscription": (
        "Start your free trial to continue. A payment method is required; "
        "you will not be charged until the trial ends."
    ),
    "trial_expired_unpaid": (
        "Your free trial has ended and we could not complete the payment. "
        "Update your payment method to restore access."
    ),
    "past_due_grace_elapsed": (
        "We could not collect your latest payment. Update your payment "
        "method to restore access."
    ),
    "paused": "Your subscription is paused. Resume it to restore access.",
    "canceled": (
        "Your subscription has ended. Subscribe again to restore access."
    ),
}


# ---------------------------------------------------------------------------
# Webhook signature verification
# ---------------------------------------------------------------------------


class SignatureError(ValueError):
    """The Paddle-Signature header is missing, malformed, stale, or wrong."""


def _parse_signature_header(header: str) -> tuple[int, str]:
    """Parse ``ts=<unix>;h1=<hex>`` into its two parts.

    Paddle may add further ``hN=`` versions later, so unknown keys are
    skipped rather than treated as an error.
    """
    ts_raw: str | None = None
    h1: str | None = None
    for part in header.split(";"):
        key, _, value = part.partition("=")
        key = key.strip()
        if key == "ts":
            ts_raw = value.strip()
        elif key == "h1":
            h1 = value.strip()
    if not ts_raw or not h1:
        raise SignatureError("Paddle-Signature header is missing ts or h1")
    try:
        return int(ts_raw), h1
    except ValueError as exc:
        raise SignatureError("Paddle-Signature ts is not an integer") from exc


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    *,
    secret: str | None = None,
    tolerance_seconds: int | None = None,
    now: datetime | None = None,
) -> None:
    """Verify a Paddle webhook, raising :class:`SignatureError` on any failure.

    The signed payload is ``f"{ts}:{raw_body}"`` hashed with HMAC-SHA256
    under the endpoint secret. *raw_body* must be the untouched bytes
    FastAPI received: re-serialising the parsed JSON changes key order and
    whitespace and the signature will never match.

    Both checks matter independently. The HMAC proves Paddle sent it; the
    timestamp tolerance bounds how long a captured-and-replayed delivery
    stays usable. See ``PADDLE_WEBHOOK_TOLERANCE_SECONDS`` for why the
    window is wider than Paddle's documented 5 seconds.
    """
    key = settings.paddle_webhook_secret if secret is None else secret
    if not key:
        # Refusing is the only safe option: a forged `subscription.activated`
        # would hand a stranger unlimited free access.
        raise SignatureError("PADDLE_WEBHOOK_SECRET is not configured")
    if not signature_header:
        raise SignatureError("Paddle-Signature header is missing")

    ts, provided = _parse_signature_header(signature_header)

    tolerance = (
        settings.paddle_webhook_tolerance_seconds
        if tolerance_seconds is None
        else tolerance_seconds
    )
    now_dt = _ensure_utc(now) or datetime.now(timezone.utc)
    skew = abs(int(now_dt.timestamp()) - ts)
    if tolerance > 0 and skew > tolerance:
        raise SignatureError(
            f"Paddle-Signature timestamp is {skew}s away from now "
            f"(tolerance {tolerance}s)"
        )

    signed_payload = str(ts).encode() + b":" + raw_body
    expected = hmac.new(key.encode(), signed_payload, hashlib.sha256).hexdigest()
    # compare_digest on the hex strings; both are fixed-length so there is
    # no length-leak concern, and it keeps the comparison constant-time.
    if not hmac.compare_digest(expected, provided):
        raise SignatureError("Paddle-Signature HMAC mismatch")


# ---------------------------------------------------------------------------
# Webhook projection
# ---------------------------------------------------------------------------

# Events that carry a subscription entity and should move our projection.
# transaction.* events are intentionally NOT projected: a payment outcome
# always produces a matching subscription.* event, and acting on both
# invites two sources of truth disagreeing. They are still logged in the
# ledger for audit (notably transaction.completed, which is the actual
# proof that day-7 conversion took money).
_SUBSCRIPTION_EVENTS: frozenset[str] = frozenset(
    {
        "subscription.created",
        "subscription.trialing",
        "subscription.activated",
        "subscription.updated",
        "subscription.paused",
        "subscription.resumed",
        "subscription.past_due",
        "subscription.canceled",
        "subscription.imported",
    }
)


@dataclass(frozen=True)
class WebhookResult:
    """Outcome of one delivery. ``duplicate`` and ``stale`` are both 200s."""

    applied: bool
    duplicate: bool = False
    stale: bool = False
    ignored_reason: str | None = None
    workspace_id: uuid.UUID | None = None
    status: str | None = None


def _parse_paddle_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return _ensure_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        log.warning("billing: unparseable Paddle timestamp %r", value)
        return None


def _resolve_workspace_id(
    db: Session, data: dict[str, Any], subscription_id: str | None
) -> uuid.UUID | None:
    """Map a Paddle subscription to one of our workspaces.

    Two routes, in order of trust:

    1. ``custom_data.workspace_id`` — stamped by our own checkout call, so
       it is authoritative for the FIRST event of a new subscription (the
       only moment at which no local row exists yet).
    2. An existing row keyed by ``paddle_subscription_id`` — covers every
       later event, and covers subscriptions whose custom_data was lost or
       was never set (e.g. created from the Paddle dashboard).

    Returns None when neither resolves, which is a recorded-but-ignored
    event rather than an error: a subscription we do not own must never
    move a workspace's access state.
    """
    custom = data.get("custom_data") or {}
    raw = custom.get("workspace_id") if isinstance(custom, dict) else None
    if raw:
        try:
            candidate = uuid.UUID(str(raw))
        except (ValueError, TypeError):
            log.warning("billing: custom_data.workspace_id %r is not a UUID", raw)
        else:
            exists = (
                db.query(Workspace.id).filter(Workspace.id == candidate).scalar()
            )
            if exists is not None:
                return candidate
            log.warning(
                "billing: custom_data.workspace_id %s does not exist", candidate
            )

    if subscription_id:
        row = (
            db.query(WorkspaceSubscription)
            .filter(
                WorkspaceSubscription.paddle_subscription_id == subscription_id
            )
            .first()
        )
        if row is not None:
            return row.workspace_id
    return None


def _first_price_id(data: dict[str, Any]) -> str | None:
    items = data.get("items") or []
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        price = item.get("price") or {}
        price_id = price.get("id") if isinstance(price, dict) else None
        if price_id:
            return str(price_id)
    return None


def _total_quantity(data: dict[str, Any]) -> int:
    """Sum of item quantities, floored at 1.

    The price is per-user per-month, so quantity is the seat count and is
    what an invoice total should be reconciled against.
    """
    items = data.get("items") or []
    if not isinstance(items, list):
        return 1
    total = 0
    for item in items:
        if isinstance(item, dict):
            try:
                total += int(item.get("quantity") or 0)
            except (TypeError, ValueError):
                continue
    return max(1, total)


def apply_webhook_event(db: Session, envelope: dict[str, Any]) -> WebhookResult:
    """Record and project one Paddle notification.

    Caller owns the commit. The function is safe to call repeatedly with
    the same envelope: the first call inserts the ledger row and projects,
    every later call loses the ``event_id`` unique-constraint race and
    returns ``duplicate=True`` without touching the projection.
    """
    event_id = str(envelope.get("event_id") or "").strip()
    event_type = str(envelope.get("event_type") or "").strip()
    if not event_id or not event_type:
        raise ValueError("Paddle envelope is missing event_id or event_type")

    occurred_at = _parse_paddle_dt(envelope.get("occurred_at")) or datetime.now(
        timezone.utc
    )
    data = envelope.get("data") or {}
    if not isinstance(data, dict):
        data = {}

    subscription_id = str(data.get("id") or "") or None
    workspace_id = _resolve_workspace_id(db, data, subscription_id)

    # Claim the event_id first. Losing this race means another delivery of
    # the same event already projected, so there is nothing left to do.
    #
    # Wrapped in a SAVEPOINT so a duplicate rolls back only this INSERT. A
    # bare db.rollback() here would throw away the caller's entire
    # transaction, which in a batched or nested-transaction caller silently
    # discards unrelated work.
    ledger = PaddleWebhookEvent(
        id=uuid.uuid4(),
        event_id=event_id,
        event_type=event_type,
        occurred_at=occurred_at,
        workspace_id=workspace_id,
        paddle_subscription_id=subscription_id,
        applied=False,
        payload=envelope,
    )
    try:
        with db.begin_nested():
            db.add(ledger)
            db.flush()
    except IntegrityError:
        return WebhookResult(
            applied=False, duplicate=True, workspace_id=workspace_id
        )

    if event_type not in _SUBSCRIPTION_EVENTS:
        # Recorded for audit, not projected. transaction.* lands here.
        return WebhookResult(
            applied=False,
            ignored_reason="not_a_subscription_event",
            workspace_id=workspace_id,
        )

    if workspace_id is None:
        return WebhookResult(
            applied=False,
            ignored_reason="unmapped_workspace",
            workspace_id=None,
        )

    status = str(data.get("status") or "").strip().lower()
    if status not in SUBSCRIPTION_STATUSES:
        # Do NOT write an unknown status into the projection — the gate
        # would then deny on a value it cannot reason about. Keep the last
        # known-good status and surface the gap in logs.
        log.error(
            "billing: event %s (%s) carries unknown status %r — not projected",
            event_id,
            event_type,
            status,
        )
        return WebhookResult(
            applied=False,
            ignored_reason="unknown_status",
            workspace_id=workspace_id,
        )

    row = upsert_subscription_row(db, workspace_id)

    # Out-of-order suppression. Paddle can deliver `activated` before
    # `trialing`; applying the older event second would roll a paying
    # customer back into a trial, and a late `canceled` for a subscription
    # the customer has since restarted would lock them out.
    prior = _ensure_utc(row.last_event_occurred_at)
    if prior is not None and occurred_at < prior:
        log.info(
            "billing: event %s (%s, occurred %s) is older than the projection's "
            "high-water mark %s — recorded, not applied",
            event_id,
            event_type,
            occurred_at.isoformat(),
            prior.isoformat(),
        )
        return WebhookResult(
            applied=False, stale=True, workspace_id=workspace_id, status=row.status
        )

    customer_id = str(data.get("customer_id") or "") or None
    scheduled = data.get("scheduled_change") or {}
    scheduled_action = (
        str(scheduled.get("action") or "") or None
        if isinstance(scheduled, dict)
        else None
    )
    scheduled_at = (
        _parse_paddle_dt(scheduled.get("effective_at"))
        if isinstance(scheduled, dict)
        else None
    )

    previous_status = row.status

    if subscription_id:
        row.paddle_subscription_id = subscription_id
    if customer_id:
        row.paddle_customer_id = customer_id
    price_id = _first_price_id(data)
    if price_id:
        row.paddle_price_id = price_id
    row.quantity = _total_quantity(data)
    row.status = status
    if status == "trialing":
        # During a trial, Paddle's current_billing_period.ends_at IS the
        # conversion date, and next_billed_at agrees. Prefer the explicit
        # period end and fall back to next_billed_at. Once the trial
        # converts, trial_ends_at is history, so it is left untouched for
        # every other status rather than being recomputed from a now-moving
        # next_billed_at.
        period = data.get("current_billing_period")
        period_end = (
            _parse_paddle_dt(period.get("ends_at"))
            if isinstance(period, dict)
            else None
        )
        row.trial_ends_at = (
            period_end
            or _parse_paddle_dt(data.get("next_billed_at"))
            or row.trial_ends_at
        )
    row.next_billed_at = _parse_paddle_dt(data.get("next_billed_at"))
    # scheduled_change is absent (null) once a scheduled cancel is revoked,
    # so these are assigned unconditionally rather than only-when-present.
    row.scheduled_change_action = scheduled_action
    row.scheduled_change_at = scheduled_at

    if status == "past_due":
        # Stamp only on ENTRY to past_due so the grace window is measured
        # from the first failure, not from the latest dunning retry.
        if previous_status != "past_due" or row.past_due_since is None:
            row.past_due_since = occurred_at
    else:
        row.past_due_since = None

    if status == "canceled":
        row.canceled_at = _parse_paddle_dt(data.get("canceled_at")) or occurred_at
    else:
        row.canceled_at = None

    row.last_event_occurred_at = occurred_at
    ledger.applied = True
    db.flush()

    if previous_status != status:
        log.info(
            "billing: workspace %s subscription %s %s -> %s (event %s)",
            workspace_id,
            subscription_id,
            previous_status,
            status,
            event_type,
        )
        _capture_transition(workspace_id, previous_status, status, event_type)

    return WebhookResult(applied=True, workspace_id=workspace_id, status=status)


def _capture_transition(
    workspace_id: uuid.UUID, previous: str, new: str, event_type: str
) -> None:
    """Emit a PostHog event on a real status change.

    Uses ``capture_guardrail``, not ``capture``: a Paddle webhook has no
    rep identity (there is no user in the request at all), and ``capture``
    requires a ``rep_id`` to use as the PostHog distinct_id.

    Imported lazily and wrapped: analytics must never be able to fail a
    webhook, because a non-2xx makes Paddle retry a delivery we have
    already applied.
    """
    try:
        from app.services import analytics

        analytics.capture_guardrail(
            "billing_subscription_status_changed",
            workspace_id=str(workspace_id),
            distinct_id=f"workspace:{workspace_id}",
            previous_status=previous,
            status=new,
            paddle_event_type=event_type,
        )
    except Exception:  # pragma: no cover — analytics is strictly best-effort
        log.exception("billing: analytics capture failed for %s", workspace_id)


def mark_checkout_completed(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    paddle_customer_id: str | None,
    paddle_subscription_id: str | None,
) -> WorkspaceSubscription:
    """Record the ids Paddle.js hands back the instant checkout closes.

    Purely a latency optimisation, and it never sets ``status``. The
    webhook is the only writer of access state; this just means the
    customer-portal link and the subscription id are available in the
    second or two before ``subscription.trialing`` lands, instead of the UI
    showing "no subscription" to someone who just typed their card in.
    """
    row = upsert_subscription_row(db, workspace_id)
    if paddle_customer_id and not row.paddle_customer_id:
        row.paddle_customer_id = paddle_customer_id
    if paddle_subscription_id and not row.paddle_subscription_id:
        # Guard the unique constraint: if another workspace already claims
        # this subscription id, our custom_data mapping is wrong and
        # silently stealing it would move someone else's billing.
        clash = (
            db.query(WorkspaceSubscription.workspace_id)
            .filter(
                WorkspaceSubscription.paddle_subscription_id
                == paddle_subscription_id,
                WorkspaceSubscription.workspace_id != workspace_id,
            )
            .scalar()
        )
        if clash is not None:
            log.error(
                "billing: subscription %s is already mapped to workspace %s; "
                "refusing to re-map to %s",
                paddle_subscription_id,
                clash,
                workspace_id,
            )
        else:
            row.paddle_subscription_id = paddle_subscription_id
    db.flush()
    return row


def reconcile_from_paddle(
    db: Session, workspace_id: uuid.UUID
) -> WorkspaceSubscription | None:
    """Re-read a subscription from Paddle and overwrite the projection.

    The repair path for a missed or mis-applied webhook. Builds a synthetic
    envelope so the projection logic above stays the single writer, with a
    fresh ``event_id`` (``reconcile:<sub>:<updated_at>``) that makes the
    operation idempotent per Paddle-side revision.
    """
    from app.services import paddle_client

    row = get_subscription_row(db, workspace_id)
    if row is None or not row.paddle_subscription_id:
        return None

    data = paddle_client.get_subscription(row.paddle_subscription_id)
    stamp = str(data.get("updated_at") or datetime.now(timezone.utc).isoformat())
    envelope = {
        "event_id": f"reconcile:{row.paddle_subscription_id}:{stamp}",
        "event_type": "subscription.updated",
        # Use Paddle's own updated_at as occurred_at so reconciliation
        # cannot jump the high-water mark ahead of real events.
        "occurred_at": stamp,
        "data": data,
    }
    apply_webhook_event(db, envelope)
    return get_subscription_row(db, workspace_id)
