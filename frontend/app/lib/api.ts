"use client";

/**
 * lib/api.ts — global 402 interceptor + quota gate store (NUM-672).
 *
 * The backend (NUM-670) returns HTTP 402 with the shape documented in
 * plans/NUM-405-free-tier-paywall.md §3 once a free-tier workspace hits
 * the cap. Any call path that goes through `apiFetch` (or AuthContext's
 * `authFetch`) parses that body, publishes it to the in-memory gate
 * store, and the (app)/layout paywall overlay reacts.
 *
 * The store is intentionally module-global — there is only ever one
 * paywall onscreen at a time and it is keyed off the workspace's quota
 * state, not the calling component.
 */

import { useSyncExternalStore } from "react";

import { isBillingGatePayload, setBillingGate } from "@/app/lib/billing";

export type QuotaReason = "calls_exceeded" | "trial_expired";

export interface QuotaBlock {
  calls_processed: number;
  calls_limit: number;
  first_call_at: string | null;
  trial_ends_at: string | null;
}

export interface PaywallBlock {
  cal_link: string;
  embed_url: string;
}

export interface QuotaGatePayload {
  reason: QuotaReason;
  message: string;
  quota: QuotaBlock;
  paywall: PaywallBlock;
}

// ---------------------------------------------------------------------------
// Gate store — single source of truth for "are we currently paywalled?"
// ---------------------------------------------------------------------------

type Listener = () => void;

let gateState: QuotaGatePayload | null = null;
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

function getSnapshot(): QuotaGatePayload | null {
  return gateState;
}

function getServerSnapshot(): QuotaGatePayload | null {
  return null;
}

export function setQuotaGate(payload: QuotaGatePayload | null) {
  gateState = payload;
  emit();
}

export function clearQuotaGate() {
  setQuotaGate(null);
}

export function useQuotaGate(): QuotaGatePayload | null {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}

// ---------------------------------------------------------------------------
// Interceptor — parse a 402 response and publish it, then return it untouched
// ---------------------------------------------------------------------------

function isQuotaGatePayload(body: unknown): body is QuotaGatePayload {
  if (!body || typeof body !== "object") return false;
  const b = body as Record<string, unknown>;
  return (
    typeof b.reason === "string" &&
    typeof b.message === "string" &&
    typeof b.quota === "object" &&
    typeof b.paywall === "object"
  );
}

/**
 * If `res` is a 402, clone it, parse the body, publish to whichever gate
 * store it belongs to, and return the response untouched. Callers can
 * still inspect `res.status` or read the body themselves.
 *
 * TWO gates share this status code and they are not the same thing:
 *
 * * NUM-672 quota (`{reason, message, quota, paywall}`) — the free-tier
 *   usage meter on the legacy sales funnel, cleared by booking a call.
 * * NUM-1739 billing (`{error: "billing_required", message, billing}`) —
 *   the hard Paddle subscription gate, cleared by paying.
 *
 * The two predicates are mutually exclusive (`quota` vs `billing` keys),
 * which is what stops one gate from swallowing the other's responses and
 * rendering the wrong modal.
 */
export async function intercept402(res: Response): Promise<Response> {
  if (res.status !== 402) return res;
  try {
    const body = await res.clone().json();
    if (isBillingGatePayload(body)) {
      setBillingGate(body);
    } else if (isQuotaGatePayload(body)) {
      setQuotaGate(body);
    }
  } catch {
    // 402 without a parseable body is a server bug — surface the raw
    // response to the caller and skip the gate; an unparseable body
    // would leave us paywalled with no Cal embed URL.
  }
  return res;
}

// ---------------------------------------------------------------------------
// apiFetch — Bearer + 402 interception in one call
// ---------------------------------------------------------------------------

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "";

export interface ApiFetchOptions extends RequestInit {
  /** Bearer token; pass null/undefined to skip the Authorization header. */
  token?: string | null;
}

export async function apiFetch(
  path: string,
  opts: ApiFetchOptions = {},
): Promise<Response> {
  const { token, headers, ...rest } = opts;
  const finalHeaders: Record<string, string> = {
    ...(headers as Record<string, string> | undefined),
  };
  if (token) finalHeaders["Authorization"] = `Bearer ${token}`;
  const url = path.startsWith("http") ? path : `${API_BASE}${path}`;
  const res = await fetch(url, { ...rest, headers: finalHeaders });
  return intercept402(res);
}
