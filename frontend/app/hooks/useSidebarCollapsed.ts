"use client";

// NUM-1409: shared collapse state for the product-shell sidebars (meet + app).
// The workmat refactor turns the content area into a floating rounded card; the
// sidebar gets a reversible collapse toggle. State persists in localStorage so
// it survives reload, and first-visit narrow viewports default to the icon rail
// so the workmat inset still has room to breathe on mobile.

import { useEffect, useState } from "react";

export function useSidebarCollapsed(storageKey: string) {
  // Server renders expanded; we reconcile to the stored/mobile default after
  // mount (a post-mount setState, not a hydration mismatch).
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    let initial: boolean | null = null;
    try {
      const stored = localStorage.getItem(storageKey);
      if (stored !== null) initial = stored === "1";
    } catch {
      // storage disabled — fall through to the viewport default.
    }
    if (initial === null) {
      initial = window.matchMedia("(max-width: 767px)").matches;
    }
    setCollapsed(initial);
  }, [storageKey]);

  const toggle = () =>
    setCollapsed((c) => {
      const next = !c;
      try {
        localStorage.setItem(storageKey, next ? "1" : "0");
      } catch {
        // storage disabled — the in-memory toggle still works for this session.
      }
      return next;
    });

  return { collapsed, toggle };
}
