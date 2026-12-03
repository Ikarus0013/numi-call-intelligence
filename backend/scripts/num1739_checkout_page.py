#!/usr/bin/env python3
"""Generate a standalone Paddle sandbox checkout page for the NUM-1739 e2e.

Card capture is the one step of the e2e that cannot be scripted: Paddle.js
owns the card field for PCI reasons and there is no server-side "create a
subscription with this card" call. So it needs a browser and a human once.

The obvious way to get that browser step is the app's own BillingGate, but
that modal only appears when `BILLING_ENFORCED=true`, and this stack has 25
live pilot workspaces on it. Flipping the gate to collect one test card would
hard-gate every one of them for the duration. This page is the way around
that: it opens the same Paddle checkout, against the same price, stamped with
the same `customData.workspace_id` the app uses, without touching the kill
switch or any other account.

    export PADDLE_CLIENT_TOKEN=test_...
    export PADDLE_PRICE_ID=pri_...
    python scripts/num1739_checkout_page.py --workspace-id <uuid> -o checkout.html

Then open the file and pay with a sandbox test card. The subscription that
results is indistinguishable (to our webhook and to Paddle) from one started
through the real gate, because `customData.workspace_id` is the only thing
binding a Paddle subscription to a workspace.

The client token is deliberately baked into the page: it is a *client-side*
token, designed to ship to browsers, and is not a secret. The API key is not
used here and must never be put in a page.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

SANDBOX_TOKEN_PREFIX = "test_"

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>NUM-1739 — Paddle sandbox checkout</title>
<script src="https://cdn.paddle.com/paddle/v2/paddle.js"></script>
<style>
  body {{ font: 16px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: #fafaf8; color: #1b1814; margin: 0; padding: 48px 24px; }}
  main {{ max-width: 620px; margin: 0 auto; }}
  h1 {{ font-size: 22px; margin: 0 0 4px; }}
  .sub {{ color: #6b625a; margin: 0 0 28px; }}
  .card {{ background: #f3f0eb; border-radius: 10px; padding: 20px 22px; margin-bottom: 20px; }}
  dl {{ display: grid; grid-template-columns: auto 1fr; gap: 6px 16px; margin: 0; }}
  dt {{ color: #6b625a; }}
  dd {{ margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; }}
  button {{ background: #b07540; color: #fff; border: 0; border-radius: 8px;
            padding: 13px 22px; font-size: 16px; cursor: pointer; }}
  button:disabled {{ opacity: .5; cursor: default; }}
  code {{ background: #f3f0eb; padding: 1px 5px; border-radius: 4px; }}
  .status {{ margin-top: 18px; min-height: 24px; }}
  .err {{ color: #a3341f; }}
</style>
</head>
<body>
<main>
  <h1>Paddle sandbox checkout</h1>
  <p class="sub">NUM-1739 e2e, <strong>sandbox</strong> — no real money moves.</p>

  <div class="card">
    <dl>
      <dt>workspace</dt><dd>{workspace_id}</dd>
      <dt>price</dt><dd>{price_id}</dd>
      <dt>environment</dt><dd>sandbox</dd>
    </dl>
  </div>

  <div class="card">
    <strong>Test card</strong>
    <dl style="margin-top:8px">
      <dt>number</dt><dd>4242 4242 4242 4242</dd>
      <dt>expiry</dt><dd>any future date</dd>
      <dt>CVC</dt><dd>100</dd>
    </dl>
    <p style="margin:12px 0 0; color:#6b625a; font-size:14px">
      Paddle's current sandbox test cards are listed under
      <em>Build &rarr; Test and go live</em> in their developer docs; use one from
      there if the number above is rejected.
    </p>
  </div>

  <button id="go" disabled>Start 7-day free trial</button>
  <div class="status" id="status">Loading Paddle.js&hellip;</div>

  <p style="color:#6b625a; font-size:14px; margin-top:28px">
    After the overlay closes, Paddle sends <code>subscription.created</code> and
    <code>subscription.trialing</code> to
    <code>https://api.numigtm.com/webhooks/paddle</code>. The subscription is
    bound to the workspace above via <code>customData.workspace_id</code>, which
    is the only thing that binds the two.
  </p>
</main>

<script>
  var statusEl = document.getElementById("status");
  var btn = document.getElementById("go");

  function say(msg, isErr) {{
    statusEl.textContent = msg;
    statusEl.className = isErr ? "status err" : "status";
  }}

  try {{
    Paddle.Environment.set("sandbox");
    Paddle.Initialize({{
      token: "{client_token}",
      eventCallback: function (ev) {{
        if (ev.name === "checkout.completed") {{
          say("Checkout completed. Paddle is sending the webhooks now — "
              + "the e2e can continue from the convert stage.");
        }} else if (ev.name === "checkout.closed") {{
          say("Overlay closed without completing. Click the button to retry.");
        }}
      }}
    }});
    btn.disabled = false;
    say("Ready.");
  }} catch (e) {{
    say("Paddle.js failed to initialise: " + e.message
        + " (a live token against the sandbox host fails exactly like this)", true);
  }}

  btn.addEventListener("click", function () {{
    say("Opening Paddle overlay\\u2026");
    Paddle.Checkout.open({{
      items: [{{ priceId: "{price_id}", quantity: 1 }}],
      customData: {{ workspace_id: "{workspace_id}" }}
    }});
  }});
</script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True, help="Workspace the subscription binds to")
    parser.add_argument("-o", "--out", default="num1739_checkout.html")
    args = parser.parse_args()

    try:
        uuid.UUID(args.workspace_id)
    except ValueError:
        print(f"ERROR: --workspace-id {args.workspace_id!r} is not a UUID", file=sys.stderr)
        return 1

    token = os.environ.get("PADDLE_CLIENT_TOKEN", "").strip()
    price_id = os.environ.get("PADDLE_PRICE_ID", "").strip()
    if not token or not price_id:
        print(
            "ERROR: PADDLE_CLIENT_TOKEN and PADDLE_PRICE_ID must both be set "
            "(run scripts/num1739_paddle_bootstrap.py to get them).",
            file=sys.stderr,
        )
        return 1

    # A live token against the sandbox host fails opaquely in the browser, so
    # catch it here where the message can say why.
    if not token.startswith(SANDBOX_TOKEN_PREFIX):
        print(
            f"ERROR: PADDLE_CLIENT_TOKEN does not start with {SANDBOX_TOKEN_PREFIX!r}. "
            "This page pins Paddle.Environment to 'sandbox'; a live token here "
            "fails silently in the overlay.",
            file=sys.stderr,
        )
        return 1

    html = PAGE.format(
        workspace_id=args.workspace_id,
        price_id=price_id,
        client_token=token,
    )
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(html)

    print(f"wrote {args.out}")
    print(f"  workspace : {args.workspace_id}")
    print(f"  price     : {price_id}")
    print("  token     : sandbox client-side token (browser-public, not a secret)")
    print("\nOpen it, pay with 4242 4242 4242 4242 / CVC 100, then run:")
    print("  gh workflow run num1739-paddle-wire.yml -f stage=e2e -f e2e_stage=convert \\")
    print(f"     -f workspace_id={args.workspace_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
