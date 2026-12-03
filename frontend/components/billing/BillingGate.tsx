"use client";

/**
 * components/billing/BillingGate.tsx — card-required checkout gate (NUM-1739).
 *
 * Blocking modal shown while the workspace has no usable Paddle
 * subscription. It is the UI half of the hard gate: the backend already
 * 402s every workspace-scoped route (app/core/billing_gate.py), so this
 * exists to give the user a way OUT of that state, not to be the
 * enforcement itself. Hiding it would not grant access.
 *
 * Deliberately has no dismiss affordance. The only exits are completing
 * checkout or signing out, which is what "card required at signup" means.
 * Per the NUM-1731 board decision the signup-drop trade-off is accepted
 * and not to be redesigned here.
 *
 * Access is granted by the Paddle WEBHOOK, never by this component.
 * `checkout.completed` only tells us the overlay closed; the
 * subscription.trialing event is what actually flips account state, so
 * after checkout we poll /billing/subscription until it lands rather than
 * optimistically letting the user in.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { useAuth } from "@/app/context/AuthContext";
import {
  BillingConfig,
  BillingGatePayload,
  PaddleEvent,
  formatPrice,
  openCheckout,
} from "@/app/lib/billing";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

/**
 * How long to wait for `subscription.trialing` after the overlay closes.
 * Paddle normally delivers within a second or two; 30s of polling covers
 * a slow delivery without stranding the user on a spinner forever.
 */
const WEBHOOK_POLL_TIMEOUT_MS = 30_000;
const WEBHOOK_POLL_INTERVAL_MS = 1_500;

type Phase = "idle" | "loading" | "checkout" | "confirming" | "error";

export function BillingGate({ payload }: { payload: BillingGatePayload }) {
  const { currentUser, authFetch, refetchMe } = useAuth();
  const [config, setConfig] = useState<BillingConfig | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState<string | null>(null);
  const cancelled = useRef(false);

  useEffect(() => {
    cancelled.current = false;
    return () => {
      cancelled.current = true;
    };
  }, []);

  // Fetch the Paddle bootstrap config once. /billing/* is exempt from the
  // gate, so this call succeeds even though everything else is 402ing.
  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const res = await authFetch(`${API}/billing/config`);
        if (!res.ok) throw new Error(`config ${res.status}`);
        const body: BillingConfig = await res.json();
        if (active) setConfig(body);
      } catch {
        if (active) {
          setError(
            "We could not reach the billing service. Reload the page or contact support.",
          );
          setPhase("error");
        }
      }
    })();
    return () => {
      active = false;
    };
  }, [authFetch]);

  /**
   * Poll until the webhook has flipped account state.
   *
   * Returns true once the backend reports access allowed. Resolving false
   * means the webhook has not arrived yet, which is a real possibility
   * (deploy mid-delivery, Paddle retry backoff) and must NOT be presented
   * as success.
   */
  const awaitWebhook = useCallback(async (): Promise<boolean> => {
    const deadline = Date.now() + WEBHOOK_POLL_TIMEOUT_MS;
    while (Date.now() < deadline && !cancelled.current) {
      try {
        const res = await authFetch(`${API}/billing/subscription`);
        if (res.ok) {
          const body = await res.json();
          if (body?.billing?.allowed) return true;
        }
      } catch {
        // Transient network error mid-poll; keep trying until the deadline.
      }
      await new Promise((r) => setTimeout(r, WEBHOOK_POLL_INTERVAL_MS));
    }
    return false;
  }, [authFetch]);

  const onPaddleEvent = useCallback(
    async (event: PaddleEvent) => {
      if (event.name === "checkout.closed") {
        // The user dismissed Paddle's overlay without paying. Return to
        // idle so the Start button is usable again instead of leaving a
        // dead spinner behind.
        setPhase((p) => (p === "checkout" ? "idle" : p));
        return;
      }
      if (event.name !== "checkout.completed") return;

      setPhase("confirming");

      // Hand the ids over so the portal link and subscription id are
      // available before the webhook lands. This never grants access.
      try {
        await authFetch(`${API}/billing/checkout-complete`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            paddle_customer_id: event.data?.customer?.id ?? null,
            paddle_subscription_id: event.data?.subscription_id ?? null,
            transaction_id: event.data?.transaction_id ?? null,
          }),
        });
      } catch {
        // Best-effort only — the webhook is the source of truth.
      }

      const ok = await awaitWebhook();
      if (cancelled.current) return;
      if (ok) {
        // refetchMe re-reads /auth/v2/me, whose `billing` block the shell
        // syncs into the gate store, so the modal unmounts itself.
        await refetchMe();
        return;
      }
      setError(
        "Your payment went through, but we have not received confirmation from Paddle yet. This usually clears within a minute. Reload the page, and contact support if it persists.",
      );
      setPhase("error");
    },
    [authFetch, awaitWebhook, refetchMe],
  );

  const start = useCallback(async () => {
    if (!config || !currentUser) return;
    setError(null);
    setPhase("loading");
    try {
      await openCheckout(config, {
        workspaceId: currentUser.workspace_id,
        email: currentUser.email,
        onEvent: onPaddleEvent,
      });
      setPhase("checkout");
    } catch (err) {
      setError(
        err instanceof Error && err.message.includes("not configured")
          ? "Billing is not set up on this environment yet."
          : "We could not open the checkout. Check your connection and try again.",
      );
      setPhase("error");
    }
  }, [config, currentUser, onPaddleEvent]);

  const block = payload.billing;
  const price = formatPrice(block.price_cents, block.price_currency);
  const busy = phase === "loading" || phase === "checkout" || phase === "confirming";

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="billing-gate-title"
    >
      <div className="w-full max-w-md rounded-2xl border border-line bg-white p-6 shadow-lg">
        <h2
          id="billing-gate-title"
          className="text-lg font-semibold text-ink"
        >
          {block.status === "none"
            ? `Start your ${block.trial_days}-day free trial`
            : "Subscription required"}
        </h2>

        <p className="mt-2 text-sm text-ink/70">{payload.message}</p>

        {block.status === "none" && (
          <dl className="mt-4 space-y-1 rounded-xl bg-surface p-4 text-sm">
            <div className="flex justify-between">
              <dt className="text-ink/70">Free for</dt>
              <dd className="font-medium text-ink">{block.trial_days} days</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-ink/70">Then</dt>
              <dd className="font-medium text-ink">
                {price} per user per month
              </dd>
            </div>
          </dl>
        )}

        {/* Stating this plainly up front is the honest framing of a
            card-required trial, and it is also what reduces the dispute
            rate on the first real charge. */}
        {block.status === "none" && (
          <p className="mt-3 text-xs text-ink/60">
            We collect your payment details now and charge {price} per user
            when the trial ends. Cancel any time before then and you pay
            nothing. Billing is handled by Paddle, our payment provider and
            merchant of record.
          </p>
        )}

        {error && (
          <p
            className="mt-4 rounded-lg bg-red-50 p-3 text-sm text-red-800"
            role="alert"
          >
            {error}
          </p>
        )}

        <button
          type="button"
          onClick={start}
          disabled={busy || !config || config.configured === false}
          className="mt-5 w-full rounded-xl bg-accent px-4 py-2.5 text-sm font-medium text-white transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {phase === "confirming"
            ? "Confirming your subscription..."
            : busy
              ? "Opening checkout..."
              : block.status === "none"
                ? "Start free trial"
                : "Update payment method"}
        </button>

        {config?.configured === false && (
          <p className="mt-3 text-xs text-ink/60">
            Billing is not configured on this environment.
          </p>
        )}

        {/* The only other way out. Without it a gated user with no card is
            stuck on this screen with no route back to /login. */}
        <SignOutLink />
      </div>
    </div>
  );
}

function SignOutLink() {
  const { logout } = useAuth();
  return (
    <button
      type="button"
      onClick={() => void logout()}
      className="mt-3 w-full text-center text-xs text-ink/50 underline hover:text-ink/70"
    >
      Sign out
    </button>
  );
}

export default BillingGate;
