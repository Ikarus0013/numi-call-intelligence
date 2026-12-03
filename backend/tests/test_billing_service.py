"""Billing policy, signature verification, and webhook projection (NUM-1739).

Three groups:

1. :func:`check_workspace_billing` — the access decision, exercised as the
   pure function it is so every status and edge can be enumerated cheaply.
2. :func:`verify_webhook_signature` — the HMAC + replay window. This is the
   security boundary of the whole feature: a forged
   ``subscription.activated`` grants free access, so the negative cases
   matter more than the positive one.
3. :func:`apply_webhook_event` — projection against a REAL Postgres
   session, because the behaviours that matter (unique-constraint
   idempotency, out-of-order suppression, the past_due stamp) are database
   behaviours and a fake would just re-assert my own assumptions.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.models.subscription import STATUS_NONE, WorkspaceSubscription
from app.models.workspace import Workspace
from app.services import billing


NOW = datetime(2026, 11, 5, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _enforce_billing(monkeypatch):
    """Turn the gate ON for this module.

    BILLING_ENFORCED defaults to false, which would make every allow-case
    below pass for the wrong reason (``not_enforced``). The kill-switch
    behaviour itself is tested explicitly in ``test_kill_switch_*``, which
    overrides this.
    """
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    monkeypatch.setattr(settings, "billing_grandfather_before", "")
    monkeypatch.setattr(settings, "billing_past_due_grace_days", 7)


def _workspace(created_at: datetime | None = None) -> Workspace:
    return Workspace(
        id=uuid.uuid4(),
        name="WS",
        slug=f"ws-{uuid.uuid4().hex[:8]}",
        created_at=created_at or (NOW - timedelta(days=1)),
    )


def _sub(**kwargs) -> WorkspaceSubscription:
    defaults = dict(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        paddle_customer_id="ctm_1",
        paddle_subscription_id="sub_1",
        status="active",
        quantity=1,
    )
    defaults.update(kwargs)
    return WorkspaceSubscription(**defaults)


# ---------------------------------------------------------------------------
# 1. Access decision
# ---------------------------------------------------------------------------


def test_no_subscription_row_is_denied():
    """A workspace that never completed checkout has no row at all."""
    state = billing.check_workspace_billing(_workspace(), None, now=NOW)
    assert state.allowed is False
    assert state.status == STATUS_NONE
    assert state.deny_reason == "no_subscription"
    assert state.enforced is True


def test_trialing_is_allowed_and_reports_days_remaining():
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="trialing", trial_ends_at=NOW + timedelta(days=5, hours=1)),
        now=NOW,
    )
    assert state.allowed is True
    assert state.allow_reason == "trialing"
    assert state.trial_days_remaining == 5


def test_active_is_allowed():
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="active"), now=NOW
    )
    assert state.allowed is True
    assert state.allow_reason == "active"


def test_canceled_ends_access():
    """Ticket Done-when: "cancellation ends access"."""
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="canceled", canceled_at=NOW), now=NOW
    )
    assert state.allowed is False
    assert state.deny_reason == "canceled"


def test_paused_is_denied():
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="paused"), now=NOW
    )
    assert state.allowed is False
    assert state.deny_reason == "paused"


def test_scheduled_cancel_keeps_access_until_the_period_ends():
    """Paddle keeps a pending-cancel subscription 'active' until the date.

    The customer has paid for the remainder of the period, so access must
    continue; the UI needs cancel_scheduled_at to say "ends on <date>"
    rather than claiming the subscription is simply active.
    """
    ends = NOW + timedelta(days=12)
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(
            status="active",
            scheduled_change_action="cancel",
            scheduled_change_at=ends,
        ),
        now=NOW,
    )
    assert state.allowed is True
    assert state.cancel_scheduled_at == ends


def test_past_due_inside_grace_is_allowed():
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="past_due", past_due_since=NOW - timedelta(days=3)),
        now=NOW,
    )
    assert state.allowed is True
    assert state.allow_reason == "past_due_grace"


def test_past_due_beyond_grace_is_denied():
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="past_due", past_due_since=NOW - timedelta(days=8)),
        now=NOW,
    )
    assert state.allowed is False
    assert state.deny_reason == "past_due_grace_elapsed"


def test_past_due_with_zero_grace_is_denied_immediately(monkeypatch):
    monkeypatch.setattr(settings, "billing_past_due_grace_days", 0)
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="past_due", past_due_since=NOW - timedelta(minutes=1)),
        now=NOW,
    )
    assert state.allowed is False


def test_past_due_without_a_stamp_gets_the_full_grace_window():
    """A missing past_due_since must not deny a customer by accident."""
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="past_due", past_due_since=None), now=NOW
    )
    assert state.allowed is True


def test_stale_trialing_projection_fails_open():
    """A trial that 'ended' days ago but is still 'trialing' means WE lagged.

    Paddle would have charged the card and sent activated/past_due. Denying
    here would punish a paying customer for our own missed webhook.
    """
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="trialing", trial_ends_at=NOW - timedelta(days=4)),
        now=NOW,
    )
    assert state.allowed is True
    assert state.trial_days_remaining == 0


def test_unknown_status_is_denied():
    """A status Paddle adds after we ship must not become a free pass."""
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="some_future_status"), now=NOW
    )
    assert state.allowed is False


# --- kill switch + grandfathering ------------------------------------------


def test_kill_switch_opens_the_gate_for_everyone(monkeypatch):
    """The ops lever: BILLING_ENFORCED=false allows even a canceled account."""
    monkeypatch.setenv("BILLING_ENFORCED", "false")
    state = billing.check_workspace_billing(
        _workspace(), _sub(status="canceled"), now=NOW
    )
    assert state.allowed is True
    assert state.allow_reason == "not_enforced"
    assert state.enforced is False


def test_kill_switch_defaults_to_off_and_fails_open(monkeypatch):
    """A typo must leave the gate OPEN, not lock every customer out."""
    monkeypatch.delenv("BILLING_ENFORCED", raising=False)
    assert billing.check_workspace_billing(_workspace(), None, now=NOW).allowed is True

    monkeypatch.setenv("BILLING_ENFORCED", "ture")  # fat-fingered 'true'
    assert billing.check_workspace_billing(_workspace(), None, now=NOW).allowed is True


def test_pre_cutover_workspaces_are_grandfathered(monkeypatch):
    """Flipping the gate on must not lock out accounts that predate Paddle."""
    monkeypatch.setattr(settings, "billing_grandfather_before", "2026-11-01T00:00:00Z")
    old = _workspace(created_at=datetime(2026, 6, 1, tzinfo=timezone.utc))
    state = billing.check_workspace_billing(old, None, now=NOW)
    assert state.allowed is True
    assert state.allow_reason == "grandfathered"


def test_post_cutover_workspaces_are_not_grandfathered(monkeypatch):
    monkeypatch.setattr(settings, "billing_grandfather_before", "2026-11-01T00:00:00Z")
    new = _workspace(created_at=datetime(2026, 11, 3, tzinfo=timezone.utc))
    assert billing.check_workspace_billing(new, None, now=NOW).allowed is False


def test_unparseable_grandfather_cutoff_grandfathers_nobody(monkeypatch):
    """A typo here must be loud (gate applies), not silently inert."""
    monkeypatch.setattr(settings, "billing_grandfather_before", "last tuesday")
    old = _workspace(created_at=datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert billing.check_workspace_billing(old, None, now=NOW).allowed is False


def test_naive_timestamps_are_treated_as_utc():
    """Postgres hands back naive datetimes in some paths; no crash, no drift."""
    state = billing.check_workspace_billing(
        _workspace(),
        _sub(status="past_due", past_due_since=(NOW - timedelta(days=3)).replace(tzinfo=None)),
        now=NOW,
    )
    assert state.allowed is True


def test_402_body_shape():
    state = billing.check_workspace_billing(_workspace(), None, now=NOW)
    body = billing.billing_402_body(state)
    assert body["error"] == "billing_required"
    assert body["reason"] == "no_subscription"
    assert body["message"]
    assert "—" not in body["message"]  # house style: no em-dashes in copy
    assert body["billing"]["status"] == STATUS_NONE
    assert body["billing"]["price_cents"] == settings.billing_price_cents
    assert body["billing"]["trial_days"] == settings.billing_trial_days


# ---------------------------------------------------------------------------
# 2. Webhook signature verification
# ---------------------------------------------------------------------------

_SECRET = "pdl_ntfset_test_secret"


def _sign(body: bytes, *, ts: int, secret: str = _SECRET) -> str:
    digest = hmac.new(
        secret.encode(), str(ts).encode() + b":" + body, hashlib.sha256
    ).hexdigest()
    return f"ts={ts};h1={digest}"


def test_valid_signature_passes():
    body = b'{"event_id":"evt_1"}'
    ts = int(NOW.timestamp())
    billing.verify_webhook_signature(
        body, _sign(body, ts=ts), secret=_SECRET, tolerance_seconds=300, now=NOW
    )


def test_tampered_body_is_rejected():
    """The whole point: a body edited in flight must not verify."""
    ts = int(NOW.timestamp())
    header = _sign(b'{"status":"trialing"}', ts=ts)
    with pytest.raises(billing.SignatureError, match="HMAC mismatch"):
        billing.verify_webhook_signature(
            b'{"status":"active"}',
            header,
            secret=_SECRET,
            tolerance_seconds=300,
            now=NOW,
        )


def test_wrong_secret_is_rejected():
    body = b'{"event_id":"evt_1"}'
    ts = int(NOW.timestamp())
    with pytest.raises(billing.SignatureError):
        billing.verify_webhook_signature(
            body,
            _sign(body, ts=ts, secret="attacker_secret"),
            secret=_SECRET,
            tolerance_seconds=300,
            now=NOW,
        )


def test_stale_timestamp_is_rejected():
    """Bounds how long a captured delivery stays replayable."""
    body = b'{"event_id":"evt_1"}'
    ts = int((NOW - timedelta(hours=2)).timestamp())
    with pytest.raises(billing.SignatureError, match="timestamp"):
        billing.verify_webhook_signature(
            body, _sign(body, ts=ts), secret=_SECRET, tolerance_seconds=300, now=NOW
        )


def test_future_timestamp_is_rejected():
    body = b'{"event_id":"evt_1"}'
    ts = int((NOW + timedelta(hours=2)).timestamp())
    with pytest.raises(billing.SignatureError, match="timestamp"):
        billing.verify_webhook_signature(
            body, _sign(body, ts=ts), secret=_SECRET, tolerance_seconds=300, now=NOW
        )


def test_signature_is_bound_to_its_timestamp():
    """Re-stamping a captured signature with a fresh ts must not verify.

    Without this, the replay window would be meaningless: an attacker who
    captured one delivery could keep it fresh forever.
    """
    body = b'{"event_id":"evt_1"}'
    old_ts = int((NOW - timedelta(hours=2)).timestamp())
    _, _, digest = _sign(body, ts=old_ts).partition("h1=")
    forged = f"ts={int(NOW.timestamp())};h1={digest}"
    with pytest.raises(billing.SignatureError, match="HMAC mismatch"):
        billing.verify_webhook_signature(
            body, forged, secret=_SECRET, tolerance_seconds=300, now=NOW
        )


@pytest.mark.parametrize(
    "header",
    ["", "ts=123", "h1=abc", "garbage", "ts=notanint;h1=abc", "ts=;h1="],
)
def test_malformed_signature_headers_are_rejected(header):
    with pytest.raises(billing.SignatureError):
        billing.verify_webhook_signature(
            b"{}", header, secret=_SECRET, tolerance_seconds=300, now=NOW
        )


def test_missing_header_is_rejected():
    with pytest.raises(billing.SignatureError, match="missing"):
        billing.verify_webhook_signature(
            b"{}", None, secret=_SECRET, tolerance_seconds=300, now=NOW
        )


def test_empty_secret_refuses_rather_than_trusting():
    """No secret configured must never mean "accept anything"."""
    body = b"{}"
    with pytest.raises(billing.SignatureError, match="not configured"):
        billing.verify_webhook_signature(
            body, _sign(body, ts=int(NOW.timestamp())), secret="", now=NOW
        )


def test_extra_signature_versions_are_tolerated():
    """Paddle may add h2=…; unknown keys must not break verification."""
    body = b'{"event_id":"evt_1"}'
    ts = int(NOW.timestamp())
    header = _sign(body, ts=ts) + ";h2=deadbeef"
    billing.verify_webhook_signature(
        body, header, secret=_SECRET, tolerance_seconds=300, now=NOW
    )


# ---------------------------------------------------------------------------
# 3. Webhook projection (real DB)
# ---------------------------------------------------------------------------


@pytest.fixture()
def ws(db_session):
    """A committed-to-this-transaction workspace to project onto."""
    workspace = Workspace(
        id=uuid.uuid4(),
        name="Billing WS",
        slug=f"bill-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    db_session.add(workspace)
    db_session.flush()
    return workspace


def _envelope(
    workspace_id: uuid.UUID | None,
    *,
    event_id: str,
    event_type: str,
    status: str,
    occurred_at: datetime,
    subscription_id: str = "sub_abc",
    customer_id: str = "ctm_abc",
    next_billed_at: datetime | None = None,
    period_ends_at: datetime | None = None,
    scheduled_change: dict | None = None,
    quantity: int = 1,
) -> dict:
    data: dict = {
        "id": subscription_id,
        "status": status,
        "customer_id": customer_id,
        "items": [{"quantity": quantity, "price": {"id": "pri_test"}}],
        "scheduled_change": scheduled_change,
    }
    if workspace_id is not None:
        data["custom_data"] = {"workspace_id": str(workspace_id)}
    if next_billed_at is not None:
        data["next_billed_at"] = next_billed_at.isoformat().replace("+00:00", "Z")
    if period_ends_at is not None:
        data["current_billing_period"] = {
            "starts_at": (period_ends_at - timedelta(days=7))
            .isoformat()
            .replace("+00:00", "Z"),
            "ends_at": period_ends_at.isoformat().replace("+00:00", "Z"),
        }
    return {
        "event_id": event_id,
        "event_type": event_type,
        "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
        "data": data,
    }


def test_trialing_event_creates_the_projection(db_session, ws):
    trial_end = NOW + timedelta(days=7)
    result = billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_trial",
            event_type="subscription.trialing",
            status="trialing",
            occurred_at=NOW,
            next_billed_at=trial_end,
            period_ends_at=trial_end,
        ),
    )
    assert result.applied is True
    assert result.workspace_id == ws.id

    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "trialing"
    assert row.paddle_subscription_id == "sub_abc"
    assert row.paddle_customer_id == "ctm_abc"
    assert row.paddle_price_id == "pri_test"
    assert row.trial_ends_at == trial_end

    # And the gate lets them in.
    state = billing.check_workspace_billing(ws, row, now=NOW)
    assert state.allowed is True and state.allow_reason == "trialing"


def test_replayed_event_is_a_noop(db_session, ws):
    """Paddle retries any non-2xx; a duplicate must not re-apply."""
    env = _envelope(
        ws.id,
        event_id="evt_dup",
        event_type="subscription.trialing",
        status="trialing",
        occurred_at=NOW,
    )
    assert billing.apply_webhook_event(db_session, env).applied is True
    second = billing.apply_webhook_event(db_session, env)
    assert second.applied is False
    assert second.duplicate is True


def test_day_seven_conversion_moves_trialing_to_active(db_session, ws):
    """The Done-when transition: trial converts and a real charge lands."""
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_1",
            event_type="subscription.trialing",
            status="trialing",
            occurred_at=NOW,
            next_billed_at=NOW + timedelta(days=7),
            period_ends_at=NOW + timedelta(days=7),
        ),
    )
    converted_at = NOW + timedelta(days=7)
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_2",
            event_type="subscription.activated",
            status="active",
            occurred_at=converted_at,
            next_billed_at=converted_at + timedelta(days=30),
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "active"
    assert row.next_billed_at == converted_at + timedelta(days=30)
    # trial_ends_at is history and must not be recomputed from the new
    # next_billed_at.
    assert row.trial_ends_at == NOW + timedelta(days=7)
    assert billing.check_workspace_billing(ws, row, now=converted_at).allowed is True


def test_cancellation_ends_access(db_session, ws):
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_a",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW,
        ),
    )
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_c",
            event_type="subscription.canceled",
            status="canceled",
            occurred_at=NOW + timedelta(days=1),
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "canceled"
    assert row.canceled_at is not None
    state = billing.check_workspace_billing(ws, row, now=NOW + timedelta(days=1))
    assert state.allowed is False
    assert state.deny_reason == "canceled"


def test_past_due_then_recovery_clears_the_stamp(db_session, ws):
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_pd",
            event_type="subscription.past_due",
            status="past_due",
            occurred_at=NOW,
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.past_due_since is not None

    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_rec",
            event_type="subscription.updated",
            status="active",
            occurred_at=NOW + timedelta(days=2),
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "active"
    assert row.past_due_since is None


def test_repeated_past_due_does_not_extend_the_grace_window(db_session, ws):
    """Dunning retries must not keep a delinquent account alive forever."""
    first = NOW
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_pd1",
            event_type="subscription.past_due",
            status="past_due",
            occurred_at=first,
        ),
    )
    # A retry five days later re-reports past_due.
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_pd2",
            event_type="subscription.updated",
            status="past_due",
            occurred_at=first + timedelta(days=5),
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.past_due_since == first  # NOT moved forward

    # Day 8 from the FIRST failure is outside the 7-day window.
    state = billing.check_workspace_billing(
        ws, row, now=first + timedelta(days=8)
    )
    assert state.allowed is False
    assert state.deny_reason == "past_due_grace_elapsed"


def test_out_of_order_delivery_does_not_roll_state_back(db_session, ws):
    """activated-before-trialing must not demote a paying customer."""
    later = NOW + timedelta(days=7)
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_new",
            event_type="subscription.activated",
            status="active",
            occurred_at=later,
        ),
    )
    stale = billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_old",
            event_type="subscription.trialing",
            status="trialing",
            occurred_at=NOW,
        ),
    )
    assert stale.applied is False
    assert stale.stale is True
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "active"


def test_late_cancel_cannot_lock_out_a_restarted_subscription(db_session, ws):
    """The inverse case, and the expensive one if it regresses."""
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_resub",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW + timedelta(days=30),
        ),
    )
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_late_cancel",
            event_type="subscription.canceled",
            status="canceled",
            occurred_at=NOW + timedelta(days=10),
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "active"


def test_scheduled_cancel_is_recorded_then_revoked(db_session, ws):
    ends = NOW + timedelta(days=20)
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_sched",
            event_type="subscription.updated",
            status="active",
            occurred_at=NOW,
            scheduled_change={
                "action": "cancel",
                "effective_at": ends.isoformat().replace("+00:00", "Z"),
            },
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.scheduled_change_action == "cancel"
    assert row.scheduled_change_at == ends

    # Revoking the cancel sends scheduled_change: null — the projection
    # must clear, not keep the stale date.
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_unsched",
            event_type="subscription.updated",
            status="active",
            occurred_at=NOW + timedelta(hours=1),
            scheduled_change=None,
        ),
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.scheduled_change_action is None
    assert row.scheduled_change_at is None


def test_transaction_events_are_logged_but_not_projected(db_session, ws):
    """Payment outcomes are audit trail; subscription.* owns access state."""
    result = billing.apply_webhook_event(
        db_session,
        {
            "event_id": "evt_txn",
            "event_type": "transaction.completed",
            "occurred_at": NOW.isoformat().replace("+00:00", "Z"),
            "data": {
                "id": "txn_1",
                "status": "completed",
                "custom_data": {"workspace_id": str(ws.id)},
            },
        },
    )
    assert result.applied is False
    assert result.ignored_reason == "not_a_subscription_event"

    from app.models.subscription import PaddleWebhookEvent

    logged = (
        db_session.query(PaddleWebhookEvent)
        .filter(PaddleWebhookEvent.event_id == "evt_txn")
        .first()
    )
    assert logged is not None and logged.applied is False


def test_event_for_an_unknown_workspace_is_ignored(db_session):
    """A subscription we do not own must never move anyone's access."""
    result = billing.apply_webhook_event(
        db_session,
        _envelope(
            uuid.uuid4(),  # a workspace id that does not exist
            event_id="evt_orphan",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW,
            subscription_id="sub_unknown",
        ),
    )
    assert result.applied is False
    assert result.ignored_reason == "unmapped_workspace"


def test_later_events_map_by_subscription_id_without_custom_data(db_session, ws):
    """Only the FIRST event is guaranteed to carry custom_data."""
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_first",
            event_type="subscription.trialing",
            status="trialing",
            occurred_at=NOW,
            subscription_id="sub_map",
        ),
    )
    result = billing.apply_webhook_event(
        db_session,
        _envelope(
            None,  # no custom_data this time
            event_id="evt_second",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW + timedelta(days=7),
            subscription_id="sub_map",
        ),
    )
    assert result.applied is True
    assert result.workspace_id == ws.id


def test_unknown_status_keeps_the_last_known_good_state(db_session, ws):
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_ok",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW,
        ),
    )
    result = billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_weird",
            event_type="subscription.updated",
            status="quantum_superposition",
            occurred_at=NOW + timedelta(days=1),
        ),
    )
    assert result.applied is False
    assert result.ignored_reason == "unknown_status"
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.status == "active"


def test_seat_quantity_is_summed(db_session, ws):
    """Price is per-user/month, so quantity is the seat count."""
    billing.apply_webhook_event(
        db_session,
        _envelope(
            ws.id,
            event_id="evt_seats",
            event_type="subscription.activated",
            status="active",
            occurred_at=NOW,
            quantity=5,
        ),
    )
    assert billing.get_subscription_row(db_session, ws.id).quantity == 5


def test_envelope_without_event_id_is_rejected(db_session):
    with pytest.raises(ValueError):
        billing.apply_webhook_event(
            db_session, {"event_type": "subscription.activated", "data": {}}
        )


def test_mark_checkout_completed_never_grants_access(db_session, ws):
    """The latency hint must not be a way to self-serve access."""
    billing.mark_checkout_completed(
        db_session,
        ws.id,
        paddle_customer_id="ctm_x",
        paddle_subscription_id="sub_x",
    )
    row = billing.get_subscription_row(db_session, ws.id)
    assert row.paddle_customer_id == "ctm_x"
    assert row.status == STATUS_NONE
    assert billing.check_workspace_billing(ws, row, now=NOW).allowed is False


def test_mark_checkout_completed_refuses_to_steal_another_workspaces_sub(
    db_session, ws
):
    """Guards the unique constraint AND cross-tenant billing confusion."""
    other = Workspace(
        id=uuid.uuid4(),
        name="Other",
        slug=f"other-{uuid.uuid4().hex[:8]}",
        consent_attested=True,
    )
    db_session.add(other)
    db_session.flush()

    billing.mark_checkout_completed(
        db_session, other.id, paddle_customer_id="ctm_o", paddle_subscription_id="sub_shared"
    )
    billing.mark_checkout_completed(
        db_session, ws.id, paddle_customer_id="ctm_w", paddle_subscription_id="sub_shared"
    )
    assert billing.get_subscription_row(db_session, ws.id).paddle_subscription_id is None
    assert (
        billing.get_subscription_row(db_session, other.id).paddle_subscription_id
        == "sub_shared"
    )


def test_json_roundtrip_of_the_stored_payload(db_session, ws):
    """The ledger must hold a replayable copy of what Paddle sent."""
    env = _envelope(
        ws.id,
        event_id="evt_payload",
        event_type="subscription.trialing",
        status="trialing",
        occurred_at=NOW,
    )
    billing.apply_webhook_event(db_session, env)

    from app.models.subscription import PaddleWebhookEvent

    row = (
        db_session.query(PaddleWebhookEvent)
        .filter(PaddleWebhookEvent.event_id == "evt_payload")
        .first()
    )
    assert json.loads(json.dumps(row.payload)) == env
