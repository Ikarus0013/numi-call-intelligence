"use client";

/**
 * useQuota — shared hook for the trial quota state (NUM-813).
 * Extracted from the old dashboard QuotaGauge so the sidebar UsageCard
 * reuses the same GET /quota fetch and the quota_warning_shown PostHog
 * event (NUM-693: fires once per mount when entering the amber zone).
 * Shows a real error state on failure — no mock fallback
 * (feedback_no_mock_fallbacks).
 */

import { useEffect, useRef, useState } from "react";

import { apiFetch, type QuotaBlock } from "@/app/lib/api";
import { useAuth } from "@/app/context/AuthContext";
import { capture } from "@/app/lib/posthog";

export type QuotaState =
  | { kind: "loading" }
  | { kind: "ready"; quota: QuotaBlock }
  | { kind: "error" };

export function daysLeft(trialEndsAt: string | null): number | null {
  if (!trialEndsAt) return null;
  const ends = new Date(trialEndsAt).getTime();
  if (Number.isNaN(ends)) return null;
  const diffMs = ends - Date.now();
  return Math.max(0, Math.ceil(diffMs / (24 * 60 * 60 * 1000)));
}

export function useQuota(): QuotaState {
  const { token } = useAuth();
  const [state, setState] = useState<QuotaState>({ kind: "loading" });
  // Ref-not-state so re-renders don't double-fire the warning event.
  const warnedRef = useRef(false);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    (async () => {
      try {
        const res = await apiFetch("/quota", { token });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const body = (await res.json()) as QuotaBlock;
        if (!cancelled) setState({ kind: "ready", quota: body });
      } catch {
        if (!cancelled) setState({ kind: "error" });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [token]);

  useEffect(() => {
    if (state.kind !== "ready" || warnedRef.current) return;
    const { quota } = state;
    const exceeded = quota.calls_limit > 0 && quota.calls_processed >= quota.calls_limit;
    const warning =
      !exceeded && quota.calls_limit > 0 && quota.calls_processed >= quota.calls_limit - 1;
    if (exceeded || warning) {
      warnedRef.current = true;
      capture("quota_warning_shown", {
        severity: exceeded ? "exceeded" : "warning",
        calls_processed: quota.calls_processed,
        calls_limit: quota.calls_limit,
        trial_ends_at: quota.trial_ends_at,
      });
    }
  }, [state]);

  return state;
}
