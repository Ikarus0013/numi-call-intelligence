"use client";

/**
 * lib/posthog.ts — client-side PostHog wrapper (NUM-693).
 *
 * Single entry point for browser product analytics. Initialises the JS
 * SDK once on first use with the public key from
 * `NEXT_PUBLIC_POSTHOG_KEY` (host: `NEXT_PUBLIC_POSTHOG_HOST`, defaults
 * to PostHog Cloud EU). Empty key → no-op mode so dev and CI builds
 * never emit outbound events.
 *
 * `capture` always tags the event with the active workspace as a group
 * so the workspace properties pushed from the backend
 * (`services/analytics.sync_workspace_props`) match up cleanly.
 */

import posthog from "posthog-js";

const PUBLIC_KEY = process.env.NEXT_PUBLIC_POSTHOG_KEY ?? "";
const HOST = process.env.NEXT_PUBLIC_POSTHOG_HOST ?? "https://eu.i.posthog.com";

let initialized = false;
let activeWorkspaceId: string | null = null;
let activeRepId: string | null = null;

function isBrowser(): boolean {
  return typeof window !== "undefined";
}

function isEnabled(): boolean {
  return Boolean(PUBLIC_KEY) && isBrowser();
}

function ensureInit() {
  if (initialized || !isEnabled()) return;
  posthog.init(PUBLIC_KEY, {
    api_host: HOST,
    capture_pageview: false,
    capture_pageleave: true,
    persistence: "localStorage+cookie",
    autocapture: false,
    opt_out_capturing_by_default: true,
  });
  initialized = true;
}

/**
 * Apply the workspace's `consent_attested` flag to PostHog (NUM-619).
 * Called from AuthContext after `/auth/v2/me` resolves and from the
 * consent modal accept/revoke actions. The SDK init defaults to
 * opt-out, so events stay suppressed until consent is true.
 */
export function setConsent(consentAttested: boolean) {
  if (!isEnabled()) return;
  ensureInit();
  if (consentAttested) {
    posthog.opt_in_capturing();
  } else {
    posthog.opt_out_capturing();
  }
}

/**
 * Identify the current rep + workspace. Safe to call repeatedly; only
 * re-identifies when the distinct ID changes.
 */
export function identifyRep(repId: string, workspaceId: string, traits?: Record<string, unknown>) {
  if (!isEnabled()) return;
  ensureInit();
  if (activeRepId !== repId) {
    posthog.identify(repId, traits);
    activeRepId = repId;
  }
  if (activeWorkspaceId !== workspaceId) {
    posthog.group("workspace", workspaceId);
    activeWorkspaceId = workspaceId;
  }
}

/**
 * Reset PostHog identity. Called on logout so the next login doesn't
 * inherit the previous distinct ID.
 */
export function resetIdentity() {
  if (!isEnabled() || !initialized) return;
  posthog.reset();
  activeRepId = null;
  activeWorkspaceId = null;
}

/**
 * Fire an event. No-op when PostHog isn't configured (NEXT_PUBLIC_POSTHOG_KEY
 * unset) or when running server-side. Always safe to call.
 */
export function capture(event: string, properties?: Record<string, unknown>) {
  if (!isEnabled()) return;
  ensureInit();
  posthog.capture(event, properties);
}
