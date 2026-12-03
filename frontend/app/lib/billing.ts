"use client";

/**
 * lib/billing.ts — Paddle checkout gate store + Paddle.js loader (NUM-1739).
 *
 * Three concerns, deliberately kept in one module because they share the
 * same single-instance assumption (there is only ever one checkout gate
 * onscreen, and Paddle.js is a singleton on `window`):
 *
 * 1. A gate store mirroring `lib/api.ts`'s quota store, fed either by an
 *    intercepted 402 `billing_required` or by the `billing` block that
 *    `/auth/v2/me` inlines.
 * 2. A loader that injects Paddle.js once and initialises it against the
 *    environment + client token the BACKEND reports. Nothing here reads
 *    `NEXT_PUBLIC_PADDLE_*`: a sandbox token against the production host
 *    fails with an opaque Paddle.js error, so the pair must travel
 *    together from one source.
 * 3. `openCheckout`, which stamps `customData.workspace_id`. That field is
 *    how the webhook maps a Paddle subscription back to a workspace on the
 *    FIRST event, before any local row exists. Paddle copies it from
 *    checkout to transaction to subscription, so it reaches every later
 *    `subscription.*` payload too. Dropping it would orphan the
 *    subscription and leave the customer gated after paying.
 */

import { useSyncExternalStore } from "react";

export type BillingStatus =
  | "none"
  | "trialing"
  | "active"
  | "past_due"
  | "paused"
  | "canceled";

export type BillingDenyReason =
  | "no_subscription"
  | "trial_expired_unpaid"
  | "past_due_grace_elapsed"
  | "paused"
  | "canceled";

/** Mirror of `app.services.billing.billing_block`. */
export interface BillingBlock {
  status: BillingStatus;
  allowed: boolean;
  /** False when BILLING_ENFORCED=false (pre-launch or the ops kill switch). */
  enforced: boolean;
  allow_reason: string | null;
  deny_reason: BillingDenyReason | null;
  trial_ends_at: string | null;
  next_billed_at: string | null;
  trial_days_remaining: number | null;
  /** Set when a cancel is scheduled; access continues until this instant. */
  cancel_scheduled_at: string | null;
  trial_days: number;
  price_cents: number;
  price_currency: string;
}

/** Mirror of `app.services.billing.billing_402_body`. */
export interface BillingGatePayload {
  reason: BillingDenyReason | null;
  message: string;
  billing: BillingBlock;
}

/** Mirror of `GET /billing/config`. */
export interface BillingConfig {
  environment: "sandbox" | "production";
  client_token: string;
  price_id: string;
  price_cents: number;
  price_currency: string;
  trial_days: number;
  configured: boolean;
  enforced: boolean;
}

// ---------------------------------------------------------------------------
// Gate store
// ---------------------------------------------------------------------------

type Listener = () => void;

let gateState: BillingGatePayload | null = null;
const listeners = new Set<Listener>();

function emit() {
  listeners.forEach((l) => l());
}

function subscribe(l: Listener) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}

function getSnapshot(): BillingGatePayload | null {
  return gateState;
}

function getServerSnapshot(): BillingGatePayload | null {
  return null;
}

export function setBillingGate(payload: BillingGatePayload | null) {
  gateState = payload;
  emit();
}

export function clearBillingGate() {
  setBillingGate(null);
}

export function useBillingGate(): BillingGatePayload | null {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}

/**
 * True when `body` is a 402 billing envelope rather than a quota one.
 *
 * The discriminator is the presence of `billing`. The NUM-672 quota gate
 * uses the same status code with `quota` + `paywall` keys, so both
 * predicates must stay mutually exclusive or one gate will swallow the
 * other's responses.
 */
export function isBillingGatePayload(
  body: unknown,
): body is BillingGatePayload {
  if (!body || typeof body !== "object") return false;
  const b = body as Record<string, unknown>;
  return (
    b.error === "billing_required" &&
    typeof b.message === "string" &&
    typeof b.billing === "object" &&
    b.billing !== null
  );
}

/**
 * Publish a `BillingBlock` (e.g. the one inlined on `/auth/v2/me`) to the
 * gate store, clearing the gate when access is allowed.
 *
 * Centralised so the shell cannot drift from the 402 path: both routes
 * end up setting the exact same store from the exact same shape.
 */
export function syncBillingFromBlock(block: BillingBlock | null | undefined) {
  if (!block) {
    clearBillingGate();
    return;
  }
  if (block.allowed) {
    clearBillingGate();
    return;
  }
  setBillingGate({
    reason: block.deny_reason,
    message: denyMessage(block.deny_reason),
    billing: block,
  });
}

/**
 * Fallback copy for a block-sourced gate. The 402 path carries the
 * server's own `message`; this covers the `/auth/v2/me` path, which sends
 * only the block. No em-dashes (house style).
 */
export function denyMessage(reason: BillingDenyReason | null): string {
  switch (reason) {
    case "trial_expired_unpaid":
      return "Your free trial has ended and we could not complete the payment. Update your payment method to restore access.";
    case "past_due_grace_elapsed":
      return "We could not collect your latest payment. Update your payment method to restore access.";
    case "paused":
      return "Your subscription is paused. Resume it to restore access.";
    case "canceled":
      return "Your subscription has ended. Subscribe again to restore access.";
    case "no_subscription":
    default:
      return "Start your free trial to continue. A payment method is required; you will not be charged until the trial ends.";
  }
}

// ---------------------------------------------------------------------------
// Paddle.js
// ---------------------------------------------------------------------------

const PADDLE_JS_SRC = "https://cdn.paddle.com/paddle/v2/paddle.js";

interface PaddleCheckoutOpenArgs {
  items: Array<{ priceId: string; quantity: number }>;
  customer?: { email?: string };
  customData?: Record<string, string>;
  settings?: Record<string, unknown>;
}

interface PaddleGlobal {
  Environment: { set: (env: string) => void };
  Initialize: (opts: {
    token: string;
    eventCallback?: (event: PaddleEvent) => void;
  }) => void;
  Checkout: {
    open: (args: PaddleCheckoutOpenArgs) => void;
    close?: () => void;
  };
}

export interface PaddleEvent {
  name: string;
  data?: {
    transaction_id?: string;
    customer?: { id?: string };
    subscription_id?: string;
    [key: string]: unknown;
  };
}

declare global {
  interface Window {
    Paddle?: PaddleGlobal;
  }
}

/**
 * Cached loader promise. Paddle.js must be injected and initialised at most
 * once per page: a second `Initialize` re-registers the event callback and
 * the completion handler then fires twice, double-POSTing
 * /billing/checkout-complete.
 */
let paddlePromise: Promise<PaddleGlobal> | null = null;
let registeredCallback: ((event: PaddleEvent) => void) | null = null;

function injectScript(): Promise<void> {
  return new Promise((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(
      `script[src="${PADDLE_JS_SRC}"]`,
    );
    if (existing) {
      if (window.Paddle) {
        resolve();
        return;
      }
      existing.addEventListener("load", () => resolve(), { once: true });
      existing.addEventListener(
        "error",
        () => reject(new Error("Paddle.js failed to load")),
        { once: true },
      );
      return;
    }
    const script = document.createElement("script");
    script.src = PADDLE_JS_SRC;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error("Paddle.js failed to load"));
    document.head.appendChild(script);
  });
}

/**
 * Load + initialise Paddle.js against the backend-reported config.
 *
 * `onEvent` is stored in a module-level box that the single registered
 * callback reads, so later calls can swap the handler without a second
 * `Initialize`.
 */
export async function loadPaddle(
  config: BillingConfig,
  onEvent?: (event: PaddleEvent) => void,
): Promise<PaddleGlobal> {
  if (!config.configured) {
    throw new Error(
      "Paddle is not configured on this environment (missing client token or price id).",
    );
  }
  registeredCallback = onEvent ?? registeredCallback;

  if (paddlePromise) return paddlePromise;

  paddlePromise = (async () => {
    await injectScript();
    const paddle = window.Paddle;
    if (!paddle) throw new Error("Paddle.js loaded but window.Paddle is absent");
    paddle.Environment.set(config.environment);
    paddle.Initialize({
      token: config.client_token,
      eventCallback: (event) => registeredCallback?.(event),
    });
    return paddle;
  })();

  try {
    return await paddlePromise;
  } catch (err) {
    // Clear the cache so a transient network failure can be retried
    // instead of permanently poisoning the gate.
    paddlePromise = null;
    throw err;
  }
}

/**
 * Open the overlay checkout for the trial subscription.
 *
 * `workspaceId` lands in `customData` and is the ONLY way the webhook can
 * map the resulting subscription to this workspace on its first event.
 */
export async function openCheckout(
  config: BillingConfig,
  args: {
    workspaceId: string;
    email?: string;
    quantity?: number;
    onEvent?: (event: PaddleEvent) => void;
  },
): Promise<void> {
  const paddle = await loadPaddle(config, args.onEvent);
  paddle.Checkout.open({
    items: [{ priceId: config.price_id, quantity: args.quantity ?? 1 }],
    customer: args.email ? { email: args.email } : undefined,
    customData: { workspace_id: args.workspaceId },
    settings: { displayMode: "overlay" },
  });
}

/** Format minor units for display, e.g. 2900 + "EUR" -> "€29". */
export function formatPrice(cents: number, currency: string): string {
  const major = cents / 100;
  try {
    return new Intl.NumberFormat(undefined, {
      style: "currency",
      currency,
      // Prices are whole euros today; showing "€29" beats "€29.00" and
      // still renders "€29.50" correctly if a price ever gains cents.
      minimumFractionDigits: cents % 100 === 0 ? 0 : 2,
    }).format(major);
  } catch {
    // Unknown currency code — never crash the gate over formatting.
    return `${major} ${currency}`;
  }
}
