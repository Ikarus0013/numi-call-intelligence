"use client";

// NUM-1451 (child of NUM-1449, revised 2026-08-12 ruling): optional disclosure
// aid for local capture.
//
// The revised ruling withdrew the per-meeting blocking attestation. Responsibility
// for informing participants is accepted ONCE at onboarding, not on every join.
// What survives on the capture surface is this helper: announcing the recording
// stays the operator's easy path, but it is OPTIONAL and OFF BY DEFAULT (Ruling 3)
// and never blocks starting a recording.
//
// Reusable: the browser tab-recorder mounts it in the record modal today; the
// future on-device desktop engine (NUM-1448) reuses the same primitive.

import { useState } from "react";
import { Megaphone, Copy, Check } from "iconoir-react";

import { DISCLOSURE_SNIPPET } from "@/components/consent/captureConsent";

export function DisclosureHelper({ className = "" }: { className?: string }) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);

  async function copySnippet() {
    try {
      await navigator.clipboard.writeText(DISCLOSURE_SNIPPET);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard can be blocked (permissions / insecure context). The snippet
      // is visible on screen regardless, so the operator can still copy by hand.
      setCopied(false);
    }
  }

  return (
    <div className={className}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="inline-flex items-center gap-1.5 text-xs font-medium text-gray-500 hover:text-gray-700"
      >
        <Megaphone width={13} height={13} aria-hidden="true" />
        Announce the recording first
      </button>

      {open && (
        <div className="mt-2 rounded-xl border border-gray-200 bg-surface/50 p-3">
          <p className="rounded-lg border border-gray-200 bg-white px-3 py-2 text-xs leading-relaxed text-gray-600">
            {DISCLOSURE_SNIPPET}
          </p>
          <button
            type="button"
            onClick={copySnippet}
            className="mt-2 inline-flex items-center gap-1.5 text-xs font-medium text-bronze-deep hover:opacity-80"
          >
            {copied ? (
              <Check width={13} height={13} aria-hidden="true" />
            ) : (
              <Copy width={13} height={13} aria-hidden="true" />
            )}
            {copied ? "Copied" : "Copy for the invite or to say out loud"}
          </button>
        </div>
      )}
    </div>
  );
}
