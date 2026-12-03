#!/usr/bin/env python3
"""Create the Paddle sandbox catalog + credentials from a single API key.

Everything NUM-1739 needs from the Paddle dashboard can be created over the
API, so the human step collapses from "click through onboarding" to "mint one
sandbox API key and paste it". This script does the rest and prints the four
`PADDLE_*` values the app expects.

    export PADDLE_API_KEY=pdl_sdbx_apikey_...
    python scripts/num1739_paddle_bootstrap.py

It is idempotent: a product, price, client token or notification destination
this script already created is reused rather than duplicated, so a re-run after
a partial failure finishes the job instead of leaving a second half-built
catalog behind. `--recreate-token` is the one exception (Paddle never re-reveals
a token value, so recovering a lost one means minting a new one).

Sandbox only, by construction: a key that is not `pdl_sdbx_` is refused. The
live catalog is built the same way later, deliberately as a separate decision.

The price is the part worth reading carefully. The 7-day trial and the card
requirement are properties of the PRICE, not of our checkout call: a price with
no `trial_period` charges immediately, and `requires_payment_method=false` is a
cardless trial, which is the opposite of what the board decided. Both are set
explicitly below and re-asserted after creation against what Paddle echoes back,
because this is the one thing that fails silently and looks fine in the UI.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://sandbox-api.paddle.com"

PRODUCT_NAME = "Numi"
PRODUCT_TAX_CATEGORY = "saas"
PRICE_DESCRIPTION = "Numi — per user, monthly"
PRICE_CENTS = 2900  # EUR 29.00 in minor units; keep in sync with BILLING_PRICE_CENTS
PRICE_CURRENCY = "EUR"
TRIAL_DAYS = 7  # keep in sync with BILLING_TRIAL_DAYS
CLIENT_TOKEN_NAME = "Numi web checkout"
WEBHOOK_DESTINATION = "https://api.numigtm.com/webhooks/paddle"
WEBHOOK_DESCRIPTION = "Numi staging backend"
# Account-level default payment link. Unset on a fresh account, and without
# it EVERY checkout 400s with transaction_default_checkout_url_not_set.
DEFAULT_CHECKOUT_URL = "https://app.numigtm.com/billing/checkout"

# Subscription events drive account state; transaction events are recorded for
# the audit trail but deliberately not projected (docs/operations/paddle-billing.md).
SUBSCRIBED_EVENTS = [
    "subscription.created",
    "subscription.trialing",
    "subscription.activated",
    "subscription.updated",
    "subscription.paused",
    "subscription.resumed",
    "subscription.past_due",
    "subscription.canceled",
    "transaction.completed",
    "transaction.payment_failed",
]


class BootstrapError(RuntimeError):
    """A step failed, or Paddle returned something we refuse to build on."""


def _ok(msg: str) -> None:
    print(f"  ok    {msg}")


def _info(msg: str) -> None:
    print(f"  ..    {msg}")


def _reused(msg: str) -> None:
    print(f"  reuse {msg}")


def _step(name: str) -> None:
    print(f"\n=== {name} ===")


def _money(minor: object, currency: str = PRICE_CURRENCY) -> str:
    """Render a Paddle amount so it cannot be misread as major units.

    Paddle money is minor units, so EUR 29 is `"2900"`. Printing that beside
    the currency code yields "2900 EUR", which reads as two thousand nine
    hundred euros. Lead with the major-unit value, keep the raw integer for
    cross-referencing against the API.
    """
    try:
        minor_int = int(str(minor))
    except (TypeError, ValueError):
        return f"{minor!r} {currency} (unreadable amount)"
    return f"{currency} {minor_int / 100:.2f} ({minor_int} minor units)"


def _request(method: str, path: str, api_key: str, body: dict | None = None) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{API_BASE}{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:600]
        raise BootstrapError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise BootstrapError(f"{method} {path} -> {exc.reason}") from exc
    return payload.get("data")


def _guard_key(api_key: str) -> None:
    if not api_key:
        raise BootstrapError(
            "PADDLE_API_KEY is unset. Mint one in the Paddle SANDBOX dashboard "
            "under Developer tools > Authentication > API keys."
        )
    if not api_key.startswith("pdl_sdbx_"):
        raise BootstrapError(
            "PADDLE_API_KEY does not start with 'pdl_sdbx_'. That looks like a "
            "LIVE key, and this script creates catalog objects — refusing."
        )


def ensure_product(api_key: str) -> str:
    _step("product")
    existing = _request("GET", "/products?status=active&per_page=200", api_key) or []
    for product in existing:
        if product.get("name") == PRODUCT_NAME:
            _reused(f"product {product['id']} ({PRODUCT_NAME})")
            return product["id"]

    product = _request(
        "POST",
        "/products",
        api_key,
        {
            "name": PRODUCT_NAME,
            "tax_category": PRODUCT_TAX_CATEGORY,
            "description": "Conversation intelligence for revenue teams.",
        },
    )
    _ok(f"created product {product['id']} ({PRODUCT_NAME})")
    return product["id"]


def _requires_payment_method(price: dict) -> bool | None:
    """Read the card-required flag from where Paddle actually reports it.

    It lives INSIDE `trial_period`, not at the top level of the price — a
    top-level read is always None, which silently turns the card-required
    assertion into a no-op. Falls back to the top level in case Paddle moves
    it, so a future shape change degrades to "checked" rather than "skipped".
    """
    trial = price.get("trial_period") or {}
    if "requires_payment_method" in trial:
        return trial.get("requires_payment_method")
    return price.get("requires_payment_method")


def _assert_price_shape(price: dict) -> None:
    """Re-assert the trial/card/amount contract against what Paddle echoed back.

    Creating the price is not proof it was created as asked: these are exactly
    the fields that come back subtly different and bill the wrong thing.
    """
    unit = price.get("unit_price") or {}
    if str(unit.get("currency_code")) != PRICE_CURRENCY:
        raise BootstrapError(f"price currency is {unit.get('currency_code')}, want {PRICE_CURRENCY}")
    if int(unit.get("amount") or 0) != PRICE_CENTS:
        raise BootstrapError(
            f"price amount is {_money(unit.get('amount'))}, want {_money(PRICE_CENTS)}"
        )

    cycle = price.get("billing_cycle") or {}
    if cycle.get("interval") != "month" or int(cycle.get("frequency") or 0) != 1:
        raise BootstrapError(f"billing cycle is {cycle}, want every 1 month")

    trial = price.get("trial_period")
    if not trial:
        raise BootstrapError(
            "price has NO trial_period — checkout would charge immediately "
            f"instead of starting a {TRIAL_DAYS}-day free trial"
        )
    if trial.get("interval") != "day" or int(trial.get("frequency") or 0) != TRIAL_DAYS:
        raise BootstrapError(f"trial_period is {trial}, want {TRIAL_DAYS} days")

    if _requires_payment_method(price) is not True:
        raise BootstrapError(
            f"price trial_period.requires_payment_method is "
            f"{_requires_payment_method(price)!r}, not true (a cardless trial). "
            "The NUM-1731 decision is card REQUIRED at signup."
        )


def ensure_price(api_key: str, product_id: str) -> str:
    _step("price")
    existing = _request("GET", "/prices?status=active&per_page=200", api_key) or []
    for price in existing:
        if price.get("product_id") == product_id and price.get("description") == PRICE_DESCRIPTION:
            _assert_price_shape(price)
            _reused(f"price {price['id']} ({_money(PRICE_CENTS)}, {TRIAL_DAYS}d trial)")
            return price["id"]

    price = _request(
        "POST",
        "/prices",
        api_key,
        {
            "product_id": product_id,
            "description": PRICE_DESCRIPTION,
            "unit_price": {"amount": str(PRICE_CENTS), "currency_code": PRICE_CURRENCY},
            "billing_cycle": {"interval": "month", "frequency": 1},
            # requires_payment_method must be set INSIDE trial_period. Paddle
            # defaults it to true, but relying on a vendor default for the one
            # setting the board explicitly decided is not worth the saved line.
            "trial_period": {
                "interval": "day",
                "frequency": TRIAL_DAYS,
                "requires_payment_method": True,
            },
        },
    )
    _assert_price_shape(price)
    _ok(f"created price {price['id']} — {_money(PRICE_CENTS)}/mo, {TRIAL_DAYS}-day trial")
    _ok("price requires a payment method at trial start (card required)")
    return price["id"]


def ensure_client_token(api_key: str, *, recreate: bool) -> str | None:
    _step("client-side token")
    existing = _request("GET", "/client-tokens?status=active&per_page=200", api_key) or []
    match = next((t for t in existing if t.get("name") == CLIENT_TOKEN_NAME), None)

    if match and not recreate:
        # Paddle returns the token value only on creation. An existing token we
        # cannot read is useless to the caller, so say so rather than printing
        # a redacted string that looks like a value.
        token = match.get("token")
        if token:
            _reused(f"client token {match['id']}")
            return token
        _info(
            f"a client token named {CLIENT_TOKEN_NAME!r} already exists ({match['id']}) "
            "but Paddle does not re-reveal token values."
        )
        _info("re-run with --recreate-token to mint a fresh one, or copy it from the dashboard")
        return None

    created = _request("POST", "/client-tokens", api_key, {"name": CLIENT_TOKEN_NAME})
    token = created.get("token")
    if not token:
        raise BootstrapError(f"client token {created.get('id')} created but no token returned")
    _ok(f"created client token {created['id']}")
    return token


def ensure_notification_setting(api_key: str) -> str | None:
    _step("webhook destination")
    existing = _request("GET", "/notification-settings?per_page=200", api_key) or []
    match = next((n for n in existing if n.get("destination") == WEBHOOK_DESTINATION), None)

    if match:
        subscribed = {
            e.get("name") if isinstance(e, dict) else e for e in (match.get("subscribed_events") or [])
        }
        missing = [e for e in SUBSCRIBED_EVENTS if e not in subscribed]
        if missing:
            _info(f"existing destination is missing events: {', '.join(missing)}")
            _info("subscribe them in the dashboard, or delete the destination and re-run")
        secret = match.get("endpoint_secret_key")
        if secret:
            _reused(f"destination {match['id']} -> {WEBHOOK_DESTINATION}")
            return secret
        _info(
            f"a destination for {WEBHOOK_DESTINATION} already exists ({match['id']}) "
            "but Paddle does not re-reveal its signing secret."
        )
        _info("copy it from Developer tools > Notifications, or delete the destination and re-run")
        return None

    created = _request(
        "POST",
        "/notification-settings",
        api_key,
        {
            "description": WEBHOOK_DESCRIPTION,
            "type": "url",
            "destination": WEBHOOK_DESTINATION,
            "subscribed_events": SUBSCRIBED_EVENTS,
            "api_version": 1,
        },
    )
    _ok(f"created destination {created['id']} -> {WEBHOOK_DESTINATION}")
    _ok(f"subscribed to {len(SUBSCRIBED_EVENTS)} events")
    secret = created.get("endpoint_secret_key")
    if not secret:
        raise BootstrapError("destination created but Paddle returned no endpoint_secret_key")
    return secret


def ensure_checkout_url(api_key: str) -> None:
    """Set the account's default payment link.

    Without one, EVERY checkout fails with
    `transaction_default_checkout_url_not_set` — not just a scripted one,
    the app's own BillingGate too. It is account-level config with no
    default, so a fresh account has it unset and the failure only shows up
    the first time someone tries to pay.
    """
    _step("default payment link")
    current = _request("GET", "/settings/checkout-url", api_key) or {}
    if current.get("default_url"):
        _reused(f"default payment link {current['default_url']}")
        return

    updated = _request(
        "PATCH",
        "/settings/checkout-url",
        api_key,
        {"default_url": DEFAULT_CHECKOUT_URL},
    )
    if not (updated or {}).get("default_url"):
        raise BootstrapError("PATCH /settings/checkout-url returned no default_url")
    _ok(f"set default payment link to {updated['default_url']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--recreate-token",
        action="store_true",
        help="Mint a fresh client-side token even if one already exists (Paddle "
        "never re-reveals a token value, so this is how a lost one is recovered).",
    )
    args = parser.parse_args()

    api_key = os.environ.get("PADDLE_API_KEY", "").strip()
    try:
        _guard_key(api_key)
        product_id = ensure_product(api_key)
        price_id = ensure_price(api_key, product_id)
        ensure_checkout_url(api_key)
        client_token = ensure_client_token(api_key, recreate=args.recreate_token)
        webhook_secret = ensure_notification_setting(api_key)
    except BootstrapError as exc:
        print(f"\nFAILED: {exc}", file=sys.stderr)
        return 1

    _step("result")
    print("Set these on the box (deploy/staging/.env), then `docker compose up -d api`:\n")
    print("PADDLE_ENVIRONMENT=sandbox")
    print("PADDLE_API_KEY=<the sandbox key you used to run this>")
    print(f"PADDLE_CLIENT_TOKEN={client_token or '<copy from the dashboard — see above>'}")
    print(f"PADDLE_WEBHOOK_SECRET={webhook_secret or '<copy from the dashboard — see above>'}")
    print(f"PADDLE_PRICE_ID={price_id}")

    incomplete = client_token is None or webhook_secret is None
    print(
        "\nThen verify against Paddle rather than trusting this output:\n"
        "  python scripts/num1739_paddle_sandbox_e2e.py preflight"
    )
    if incomplete:
        print("\nNOTE: at least one value above could not be read back — see the notes.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
