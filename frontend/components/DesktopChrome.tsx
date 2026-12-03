"use client";

import { useEffect } from "react";

/**
 * NUM-1476 — desktop-shell chrome adaptation.
 *
 * When the web app is rendered inside the Numi desktop shell (the Electron
 * workmat uses titleBarStyle: "hiddenInset"), the macOS traffic-lights float
 * over the top-left of the content and collide with the top-left logo of each
 * shell (AuthShell wordmark, MeetSidebar / sales Sidebar header mark).
 *
 * desktop/main.js tags the workmat's user-agent with "NumiDesktop/<version>".
 * We detect that marker on mount and add a `numi-desktop` class to <html> so
 * globals.css can inset those headers clear of the lights. In a normal browser
 * the marker is absent, the class is never added, and layout is unchanged.
 */
export default function DesktopChrome() {
  useEffect(() => {
    if (typeof navigator === "undefined") return;
    if (navigator.userAgent.includes("NumiDesktop")) {
      document.documentElement.classList.add("numi-desktop");
    }
  }, []);

  return null;
}
