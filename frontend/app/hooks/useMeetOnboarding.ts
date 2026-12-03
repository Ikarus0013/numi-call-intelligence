"use client";

// NUM-1101 (SProj3 §11-B, THE HERO): first-run state for the meeting-assistant
// onboarding. Deliberately client-local (localStorage, keyed by user id): the
// milestones are lightweight UI progress, not workspace data, so they don't
// warrant a backend flag + migration. "Uploaded a real meeting" is NOT stored
// here — it is derived from the live meetings list so it can never drift out of
// sync with reality.

import { useCallback, useEffect, useState } from "react";

export interface MeetOnboardingState {
  // The 3-step welcome has been seen/dismissed at least once.
  welcomeSeen: boolean;
  // The user opened a meeting and saw its grounded summary.
  viewedSummary: boolean;
  // The user did something with the output (copied the summary).
  triedAction: boolean;
  // The user dismissed the progress checklist once every step was complete.
  checklistDismissed: boolean;
}

const DEFAULT_STATE: MeetOnboardingState = {
  welcomeSeen: false,
  viewedSummary: false,
  triedAction: false,
  checklistDismissed: false,
};

const KEY_PREFIX = "numi_meet_onboarding_v1";

function storageKey(userId: string | null | undefined): string {
  return `${KEY_PREFIX}:${userId ?? "anon"}`;
}

function read(userId: string | null | undefined): MeetOnboardingState {
  if (typeof window === "undefined") return DEFAULT_STATE;
  try {
    const raw = window.localStorage.getItem(storageKey(userId));
    if (!raw) return DEFAULT_STATE;
    return { ...DEFAULT_STATE, ...(JSON.parse(raw) as Partial<MeetOnboardingState>) };
  } catch {
    return DEFAULT_STATE;
  }
}

export function useMeetOnboarding(userId: string | null | undefined) {
  const [state, setState] = useState<MeetOnboardingState>(DEFAULT_STATE);
  // Tracks whether we have loaded from storage yet, so the welcome modal does
  // not flash on the very first client render before hydration.
  const [ready, setReady] = useState(false);

  useEffect(() => {
    setState(read(userId));
    setReady(true);
  }, [userId]);

  const patch = useCallback(
    (next: Partial<MeetOnboardingState>) => {
      setState((prev) => {
        const merged = { ...prev, ...next };
        try {
          window.localStorage.setItem(storageKey(userId), JSON.stringify(merged));
        } catch {
          // storage disabled/full — onboarding just re-shows, no crash.
        }
        return merged;
      });
    },
    [userId],
  );

  return {
    ready,
    state,
    markWelcomeSeen: useCallback(() => patch({ welcomeSeen: true }), [patch]),
    markViewedSummary: useCallback(() => patch({ viewedSummary: true }), [patch]),
    markTriedAction: useCallback(() => patch({ triedAction: true }), [patch]),
    dismissChecklist: useCallback(() => patch({ checklistDismissed: true }), [patch]),
  };
}
