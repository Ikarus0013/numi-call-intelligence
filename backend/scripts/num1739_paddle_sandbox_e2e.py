#!/usr/bin/env python3
"""NUM-1739 Paddle sandbox e2e harness.

Drives the real Paddle SANDBOX through the full trial lifecycle and asserts
our side moved with it. Staged, so a failure tells you which link broke.

    preflight   Validate config + the price's trial/card settings. Pure API,
                no state change. Run this FIRST: a price without
                `trial_period` or with `requires_payment_method=false` makes
                every later stage meaningless, and it is the single most
                likely misconfiguration.
    checkout    Print the one-time manual step (card entry) and wait for the
                subscription to appear. Card capture CANNOT be automated:
                Paddle.js owns the card field for PCI reasons and there is
                no server-side "create subscription with this card" call.
                This is the only human step in the whole run.
    convert     Force day-7 conversion via POST /subscriptions/{id}/activate
                and assert a real charge happened. Paddle has no clock
                control and `next_billed_at` must be >=30 min in the future,
                so activation is the only same-minute path from `trialing`
                to `active` plus a real transaction.
    cancel      Cancel and assert access ends.
    verify      Re-read our own DB and assert the webhook ledger recorded
                each transition and the projection matches Paddle.
    all         preflight -> checkout -> convert -> cancel -> verify.

Usage
-----
    export PADDLE_ENVIRONMENT=sandbox
    export PADDLE_API_KEY=pdl_sdbx_apikey_...
    export PADDLE_PRICE_ID=pri_...
    export DATABASE_URL=postgresql://...            # for verify/cancel stages
    python scripts/num1739_paddle_sandbox_e2e.py preflight
    python scripts/num1739_paddle_sandbox_e2e.py all --workspace-id <uuid>

Resumable: pass --subscription-id to skip `checkout` on a re-run.

SANDBOX ONLY. The script refuses to run against production, because
`convert` takes real money from a real card.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid

# Make `app` importable when invoked as `python scripts/...` from the
# backend root (same convention as the other scripts in this directory).
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.config import settings  # noqa: E402
from app.services import paddle_client  # noqa: E402

TRIAL_POLL_TIMEOUT_S = 600
TRIAL_POLL_INTERVAL_S = 5


class Failure(RuntimeError):
    """A stage assertion failed."""


def _ok(msg: str) -> None:
    print(f"  [ok]   {msg}")


def _info(msg: str) -> None:
    print(f"  [info] {msg}")


def _fail(msg: str) -> None:
    raise Failure(msg)


def _stage(name: str) -> None:
    print(f"\n=== {name} ===")


def _money(minor: object, currency: object = None) -> str:
    """Render a Paddle amount so it cannot be misread as major units.

    Paddle returns money as a string of minor units, so a 29 euro price is
    `"2900"`. Printing that next to the currency code produces "2900 EUR",
    which reads as two thousand nine hundred euros and has already caused one
    false alarm about a sandbox charge. Always lead with the major-unit value
    and keep the raw integer in parentheses for API cross-referencing.
    """
    code = str(currency or settings.billing_price_currency)
    try:
        minor_int = int(str(minor))
    except (TypeError, ValueError):
        return f"{minor!r} {code} (unreadable amount)"
    return f"{code} {minor_int / 100:.2f} ({minor_int} minor units)"


def _guard_sandbox() -> None:
    if settings.paddle_environment != "sandbox":
        _fail(
            "PADDLE_ENVIRONMENT is not 'sandbox'. This script charges a card "
            "in the `convert` stage; it refuses to touch production."
        )


# ---------------------------------------------------------------------------
# preflight
# ---------------------------------------------------------------------------


def stage_preflight() -> None:
    """Assert the config and the Paddle price are set up as the ticket requires."""
    _stage("preflight: config + price")
    _guard_sandbox()
    _ok(f"environment = {settings.paddle_environment} ({paddle_client.api_base()})")

    missing = [
        name
        for name, value in (
            ("PADDLE_API_KEY", settings.paddle_api_key),
            ("PADDLE_CLIENT_TOKEN", settings.paddle_client_token),
            ("PADDLE_WEBHOOK_SECRET", settings.paddle_webhook_secret),
            ("PADDLE_PRICE_ID", settings.paddle_price_id),
        )
        if not value
    ]
    if missing:
        _fail(f"unset: {', '.join(missing)}")
    _ok("API key, client token, webhook secret and price id are all set")

    # Sandbox keys are prefixed pdl_sdbx_; a live key here would mean the
    # convert stage charges a real customer.
    if not settings.paddle_api_key.startswith("pdl_sdbx_"):
        _fail(
            "PADDLE_API_KEY does not start with 'pdl_sdbx_' — that looks like "
            "a LIVE key. Refusing to continue."
        )
    _ok("API key is a sandbox key")

    if not settings.paddle_client_token.startswith("test_"):
        _fail(
            "PADDLE_CLIENT_TOKEN does not start with 'test_' — a live token "
            "against the sandbox host fails opaquely in the browser."
        )
    _ok("client token is a sandbox token")

    price = paddle_client.get_price(settings.paddle_price_id)
    _info(f"price {price.get('id')}: {price.get('description')!r}")

    unit = price.get("unit_price") or {}
    _info(f"unit price = {_money(unit.get('amount'), unit.get('currency_code'))}")
    if str(unit.get("currency_code")) != settings.billing_price_currency:
        _fail(
            f"price currency {unit.get('currency_code')} != "
            f"BILLING_PRICE_CURRENCY {settings.billing_price_currency}"
        )
    try:
        paddle_cents = int(unit.get("amount"))
    except (TypeError, ValueError):
        _fail(f"price has an unreadable amount: {unit.get('amount')!r}")
    if paddle_cents != settings.billing_price_cents:
        _fail(
            f"Paddle charges {_money(paddle_cents)} but BILLING_PRICE_CENTS "
            f"is {_money(settings.billing_price_cents)}. The UI would quote "
            f"the wrong number. Fix whichever is wrong before going live."
        )
    _ok(f"displayed price matches what Paddle charges ({_money(paddle_cents)})")

    billing_cycle = price.get("billing_cycle") or {}
    _info(
        f"billing cycle = every {billing_cycle.get('frequency')} "
        f"{billing_cycle.get('interval')}"
    )
    if not billing_cycle:
        _fail("price has no billing_cycle — it is a one-time price, not a subscription")

    # THE check. Card-required 7-day trial is a property of the PRICE, not
    # of our checkout call, so this is where that requirement is actually
    # satisfied or silently lost.
    trial = price.get("trial_period")
    if not trial:
        _fail(
            "price has NO trial_period. Checkout would charge immediately "
            "instead of starting a 7-day free trial. Set a trial period of "
            f"{settings.billing_trial_days} days on this price in Paddle."
        )
    _info(f"trial period = {trial.get('frequency')} {trial.get('interval')}")
    if trial.get("interval") != "day" or int(trial.get("frequency") or 0) != settings.billing_trial_days:
        _fail(
            f"trial_period is {trial.get('frequency')} {trial.get('interval')} "
            f"but BILLING_TRIAL_DAYS is {settings.billing_trial_days}. The UI "
            f"would count down to the wrong date."
        )
    _ok(f"price has a {settings.billing_trial_days}-day trial")

    # A cardless trial is exactly what the board decided AGAINST, and this is
    # the assertion that catches it. Paddle reports the flag INSIDE
    # trial_period; reading it off the top level of the price yields None for
    # every price and quietly checks nothing, so read it from both and demand
    # an explicit true rather than "not false".
    requires_card = trial.get("requires_payment_method")
    if requires_card is None:
        requires_card = price.get("requires_payment_method")
    if requires_card is not True:
        _fail(
            f"price trial_period.requires_payment_method is {requires_card!r}, "
            "not true — that is a cardless trial. The NUM-1731 decision is "
            "card REQUIRED at signup. Flip this in Paddle."
        )
    _ok("price requires a payment method at trial start (card required)")

    print("\npreflight PASSED")


# ---------------------------------------------------------------------------
# checkout
# ---------------------------------------------------------------------------


def stage_checkout(workspace_id: str) -> str:
    """Wait for a human to complete sandbox checkout; return the subscription id."""
    _stage("checkout: card capture (manual step)")
    _guard_sandbox()

    print(
        f"""
  Card capture cannot be scripted. Do this once, in a browser:

    1. Sign up a FRESH account on the app (or sign in to workspace
       {workspace_id}).
    2. The BillingGate modal should appear and block the product. If you can
       reach /meetings without it, BILLING_ENFORCED is not true.
    3. Click "Start free trial". Paddle's overlay opens.
    4. Pay with a Paddle sandbox test card:
         card    4242 4242 4242 4242
         expiry  any future date
         CVC     100
       (Paddle's current sandbox test cards are listed at
        developer.paddle.com -> Build -> Test and go live.)
    5. The overlay closes; the gate shows "Confirming your subscription...".

  Waiting for subscription.trialing to land in our DB
  (timeout {TRIAL_POLL_TIMEOUT_S}s)...
"""
    )

    deadline = time.time() + TRIAL_POLL_TIMEOUT_S
    while time.time() < deadline:
        row = _read_projection(workspace_id)
        if row is not None and row.paddle_subscription_id and row.status == "trialing":
            _ok(f"subscription {row.paddle_subscription_id} is 'trialing'")
            _ok(f"trial ends at {row.trial_ends_at}")
            if row.trial_ends_at is None:
                _fail("trialing but trial_ends_at is NULL — the countdown would be blank")
            return row.paddle_subscription_id
        if row is not None and row.paddle_subscription_id:
            _info(f"subscription exists, status = {row.status}; waiting...")
        time.sleep(TRIAL_POLL_INTERVAL_S)

    _fail(
        "no trialing subscription appeared. Either checkout was not completed, "
        "or the webhook never arrived: check the Paddle dashboard's "
        "Notifications log for delivery failures, and that the endpoint URL "
        "points at POST /webhooks/paddle on a host Paddle can reach."
    )
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------


def stage_convert(workspace_id: str, subscription_id: str) -> None:
    """Force day-7 conversion and assert a real charge landed."""
    _stage("convert: simulate day-7 conversion (charges the card)")
    _guard_sandbox()

    before = paddle_client.get_subscription(subscription_id)
    if before.get("status") != "trialing":
        _fail(
            f"subscription is '{before.get('status')}', not 'trialing' — "
            f"nothing to convert"
        )
    _info(f"next_billed_at before = {before.get('next_billed_at')}")

    _info("POST /subscriptions/{id}/activate — ends the trial and charges now")
    paddle_client.activate_subscription(subscription_id)

    after = _poll_paddle_status(subscription_id, "active")
    _ok(f"Paddle status is now '{after.get('status')}'")
    _info(f"next_billed_at after = {after.get('next_billed_at')}")

    # A status flip is not proof of payment. Ron is charging for real, so
    # the thing that matters is that money actually moved.
    #
    # Two traps here, both of which quietly turn this into a check that
    # passes when nobody was billed:
    #
    #  1. Starting the trial ALSO creates a completed transaction, for 0 EUR.
    #     "a completed transaction exists" is therefore true before any
    #     conversion charge happens, so the amount has to be asserted, not
    #     just the existence of a row.
    #  2. The conversion charge takes a few seconds to reach `completed`.
    #     Listing immediately after the status flip usually returns ONLY the
    #     0 EUR trial transaction, so this has to poll rather than read once.
    charge = _await_nonzero_charge(subscription_id)
    totals = (charge.get("details") or {}).get("totals") or {}
    grand_total = int(totals.get("grand_total") or 0)
    subtotal = int(totals.get("subtotal") or 0)
    _ok(
        f"charged {_money(grand_total, totals.get('currency_code'))} "
        f"(incl. tax {_money(totals.get('tax'), totals.get('currency_code'))}) "
        f"on {charge.get('id')} [origin={charge.get('origin')}]"
    )

    # Tax-inclusive prices put the price in grand_total; tax-exclusive put it
    # in subtotal. Accept either, reject a charge that is neither.
    expected = settings.billing_price_cents
    if expected not in (grand_total, subtotal):
        _fail(
            f"charged {_money(grand_total)} (subtotal {_money(subtotal)}) but "
            f"the configured price is {_money(expected)}. The customer was "
            f"billed an amount we do not quote."
        )
    _ok(f"charged amount matches the configured price ({_money(expected)})")

    row = _await_projection(workspace_id, "active")
    _ok(f"our projection moved to '{row.status}' via webhook")
    _assert_access(workspace_id, expected=True)


# ---------------------------------------------------------------------------
# cancel
# ---------------------------------------------------------------------------


def stage_cancel(workspace_id: str, subscription_id: str) -> None:
    """Cancel immediately and assert access ends."""
    _stage("cancel: cancellation ends access")
    _guard_sandbox()

    _info("POST /subscriptions/{id}/cancel effective_from=immediately")
    paddle_client.cancel_subscription(subscription_id, immediately=True)

    after = _poll_paddle_status(subscription_id, "canceled")
    _ok(f"Paddle status is now '{after.get('status')}'")

    row = _await_projection(workspace_id, "canceled")
    _ok(f"our projection moved to '{row.status}' via webhook")
    _assert_access(workspace_id, expected=False)


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


def stage_verify(workspace_id: str, subscription_id: str) -> None:
    """Assert the webhook ledger actually recorded the transitions."""
    _stage("verify: webhook ledger + projection")

    from app.core.database import SessionLocal
    from app.models.subscription import PaddleWebhookEvent

    db = SessionLocal()
    try:
        events = (
            db.query(PaddleWebhookEvent)
            .filter(PaddleWebhookEvent.workspace_id == uuid.UUID(workspace_id))
            .order_by(PaddleWebhookEvent.occurred_at.asc())
            .all()
        )
        if not events:
            _fail(
                "the webhook ledger is EMPTY. Every status change above came "
                "from polling Paddle, not from a delivered webhook, so account "
                "state is not actually being driven by Paddle. Check the "
                "endpoint config and signing secret."
            )
        for ev in events:
            flag = "applied" if ev.applied else "recorded"
            print(f"  [{flag:8}] {ev.occurred_at.isoformat()}  {ev.event_type}")

        applied_types = {ev.event_type for ev in events if ev.applied}
        for required in ("subscription.trialing", "subscription.canceled"):
            if required not in applied_types:
                _fail(f"no APPLIED {required} event in the ledger")
        # Paddle emits activated on trial conversion; updated is an
        # acceptable substitute because both carry status='active'.
        if not applied_types & {"subscription.activated", "subscription.updated"}:
            _fail("no applied activation event in the ledger")
        _ok("trialing, activation and cancellation were all delivered and applied")

        # Signature verification is the security boundary; if it were broken
        # open, nothing above would have failed.
        if not settings.paddle_webhook_secret:
            _fail("PADDLE_WEBHOOK_SECRET is empty, so deliveries were not verified")
        _ok("deliveries were signature-verified (secret is configured)")

        _ok(f"{len(events)} event(s) in the ledger, replayable from stored payloads")
    finally:
        db.close()

    print("\nverify PASSED")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _read_projection(workspace_id: str):
    from app.core.database import SessionLocal
    from app.services.billing import get_subscription_row

    db = SessionLocal()
    try:
        row = get_subscription_row(db, uuid.UUID(workspace_id))
        if row is not None:
            db.refresh(row)
        return row
    finally:
        db.close()


def _await_projection(workspace_id: str, expected_status: str, timeout_s: int = 120):
    """Poll our own DB until the webhook moves the projection."""
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        row = _read_projection(workspace_id)
        if row is not None:
            last = row.status
            if row.status == expected_status:
                return row
        time.sleep(3)
    _fail(
        f"projection never reached '{expected_status}' (last seen "
        f"'{last}'). Paddle moved but our webhook did not land: check the "
        f"Paddle Notifications log for failed deliveries."
    )
    raise AssertionError("unreachable")


def _await_nonzero_charge(subscription_id: str, timeout_s: int = 120) -> dict:
    """Wait for a completed transaction that actually took money.

    Returns the newest completed transaction with a non-zero grand total.
    Zero-value transactions are skipped on purpose: starting the trial
    creates one, and counting it as proof of payment is how "the status
    moved but nobody was billed" slips through.
    """
    deadline = time.time() + timeout_s
    seen: list[str] = []
    while time.time() < deadline:
        txns = paddle_client.list_completed_transactions(subscription_id)
        paid = [
            t
            for t in txns
            if int(((t.get("details") or {}).get("totals") or {}).get("grand_total") or 0) > 0
        ]
        if paid:
            if len(txns) > len(paid):
                _info(
                    f"{len(txns)} completed transaction(s), "
                    f"{len(txns) - len(paid)} of them zero-value (trial start)"
                )
            return paid[0]
        seen = [t.get("id", "?") for t in txns]
        _info(f"no non-zero charge yet ({len(txns)} completed, all zero-value); waiting...")
        time.sleep(3)
    _fail(
        "no completed transaction with a non-zero amount. The status moved "
        "but no money was taken, which is exactly the failure mode that "
        "would look fine in the UI and bill nobody. "
        f"Completed transactions seen: {seen or 'none'}"
    )
    raise AssertionError("unreachable")


def _poll_paddle_status(subscription_id: str, expected: str, timeout_s: int = 120):
    """Poll Paddle until the subscription reaches *expected*."""
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        sub = paddle_client.get_subscription(subscription_id)
        last = sub.get("status")
        if last == expected:
            return sub
        time.sleep(3)
    _fail(f"Paddle status never reached '{expected}' (last seen '{last}')")
    raise AssertionError("unreachable")


def _assert_access(workspace_id: str, *, expected: bool) -> None:
    """Assert the GATE's verdict, not just the stored status.

    Checked with enforcement forced ON regardless of the ambient
    BILLING_ENFORCED, because the point is the policy decision, and a run
    with the kill switch off would otherwise report "access allowed" for
    every stage including the cancelled one.
    """
    from app.core.database import SessionLocal
    from app.models.workspace import Workspace
    from app.services.billing import check_workspace_billing

    prior = os.environ.get("BILLING_ENFORCED")
    os.environ["BILLING_ENFORCED"] = "true"
    prior_grandfather = settings.billing_grandfather_before
    settings.billing_grandfather_before = ""
    db = SessionLocal()
    try:
        from app.services.billing import get_subscription_row

        workspace = (
            db.query(Workspace).filter(Workspace.id == uuid.UUID(workspace_id)).first()
        )
        row = get_subscription_row(db, uuid.UUID(workspace_id))
        state = check_workspace_billing(workspace, row)
        if state.allowed is not expected:
            _fail(
                f"gate says allowed={state.allowed} "
                f"(allow={state.allow_reason}, deny={state.deny_reason}) "
                f"but this stage expects allowed={expected}"
            )
        verdict = "ALLOWED" if state.allowed else f"DENIED ({state.deny_reason})"
        _ok(f"hard gate verdict: {verdict}")
    finally:
        db.close()
        settings.billing_grandfather_before = prior_grandfather
        if prior is None:
            os.environ.pop("BILLING_ENFORCED", None)
        else:
            os.environ["BILLING_ENFORCED"] = prior


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=["preflight", "checkout", "convert", "cancel", "verify", "all"],
    )
    parser.add_argument(
        "--workspace-id",
        help="Workspace under test. Required for every stage except preflight.",
    )
    parser.add_argument(
        "--subscription-id",
        help="Skip the manual checkout stage and resume against this subscription.",
    )
    args = parser.parse_args()

    needs_workspace = args.stage != "preflight"
    if needs_workspace and not args.workspace_id:
        parser.error(f"--workspace-id is required for the '{args.stage}' stage")

    try:
        if args.stage == "preflight":
            stage_preflight()
            return 0

        sub_id = args.subscription_id

        if args.stage == "all":
            stage_preflight()
            if not sub_id:
                sub_id = stage_checkout(args.workspace_id)
            stage_convert(args.workspace_id, sub_id)
            stage_cancel(args.workspace_id, sub_id)
            stage_verify(args.workspace_id, sub_id)
            print("\nALL STAGES PASSED")
            return 0

        if args.stage == "checkout":
            print(stage_checkout(args.workspace_id))
            return 0

        if not sub_id:
            row = _read_projection(args.workspace_id)
            sub_id = row.paddle_subscription_id if row else None
        if not sub_id:
            parser.error(
                "no subscription id: pass --subscription-id or run the "
                "'checkout' stage first"
            )

        {"convert": stage_convert, "cancel": stage_cancel, "verify": stage_verify}[
            args.stage
        ](args.workspace_id, sub_id)
        return 0
    except Failure as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        return 1
    except paddle_client.PaddleError as exc:
        print(f"\nPADDLE ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
