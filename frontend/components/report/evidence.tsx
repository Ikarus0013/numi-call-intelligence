"use client";

// EvidenceChip + shared evidence state (NUM-853 §3.6). The chip is the
// universal citation atom: every judgment on the report resolves to its
// transcript quote through this component. A verdict without a working
// chip must not render as a verdict.

import {
  createContext,
  useContext,
  useId,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslations } from "next-intl";
import { type FlatEvent, formatClock } from "./types";

export interface EvidenceApi {
  resolve: (eventId: string) => FlatEvent | undefined;
  select: (eventId: string) => void;
  clear: () => void;
  activeEventId: string | null;
  // events whose timestamp falls in a segment with asr_confidence < 0.60
  cautionEventIds: ReadonlySet<string>;
}

const EvidenceContext = createContext<EvidenceApi | null>(null);

export function EvidenceProvider({
  value,
  children,
}: {
  value: EvidenceApi;
  children: ReactNode;
}) {
  return (
    <EvidenceContext.Provider value={value}>
      {children}
    </EvidenceContext.Provider>
  );
}

export function useEvidence(): EvidenceApi {
  const ctx = useContext(EvidenceContext);
  if (!ctx) throw new Error("useEvidence outside EvidenceProvider");
  return ctx;
}

export function EvidenceChip({
  eventId,
  className = "",
}: {
  eventId: string;
  className?: string;
}) {
  const { resolve, select, activeEventId, cautionEventIds } = useEvidence();
  const t = useTranslations("report");
  const popId = useId();
  const [popoverOpen, setPopoverOpen] = useState(false);
  const hoverTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const event = resolve(eventId);
  // A chip that cannot resolve its event is a dead citation — render
  // nothing rather than a link to nowhere (spec principle 1).
  if (!event) return null;

  const active = activeEventId === eventId;
  const caution = cautionEventIds.has(eventId);
  const clock = formatClock(event.timestamp_seconds);

  function openSoon() {
    hoverTimer.current = setTimeout(() => setPopoverOpen(true), 250);
  }
  function closeNow() {
    if (hoverTimer.current) clearTimeout(hoverTimer.current);
    setPopoverOpen(false);
  }

  return (
    <span className="relative inline-block">
      <button
        type="button"
        data-evidence-chip={eventId}
        aria-label={t("jumpToQuote", { time: clock })}
        aria-describedby={popoverOpen ? popId : undefined}
        onClick={() => select(eventId)}
        onMouseEnter={openSoon}
        onMouseLeave={closeNow}
        onFocus={openSoon}
        onBlur={closeNow}
        className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-xs transition-colors ${
          active
            ? "border-bronze bg-bronze text-white"
            : "border-line bg-surface text-ink-soft hover:border-bronze hover:bg-bronze-wash"
        } ${className}`}
      >
        <span aria-hidden="true">❝</span>
        {clock}
        {caution && (
          <sup title={t("lowAsrChip")} className="-ml-0.5">
            ~
          </sup>
        )}
      </button>
      {popoverOpen && (
        <span
          id={popId}
          role="tooltip"
          className="absolute bottom-full left-0 z-30 mb-1.5 block w-max max-w-[360px] rounded-lg border border-line bg-white p-3 shadow-sm"
        >
          <span className="mb-1 block font-mono text-xs font-semibold uppercase text-ink-faint">
            {event.speaker ?? "—"} · {clock}
          </span>
          <span className="block font-mono text-xs leading-relaxed text-ink">
            {event.verbatim_quote}
          </span>
        </span>
      )}
    </span>
  );
}
