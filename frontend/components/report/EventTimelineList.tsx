"use client";

// EventTimelineList (NUM-853 §3.7): every grounded event, inspectable,
// intentionally last and visually quiet. Collapsed by default.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { NavArrowDown } from "iconoir-react";
import { useEvidence } from "./evidence";
import { formatClock, type EventTimeline } from "./types";

export function EventTimelineList({ timeline }: { timeline: EventTimeline }) {
  const t = useTranslations("report");
  const { select, activeEventId } = useEvidence();
  const [open, setOpen] = useState(false);
  const [typeFilter, setTypeFilter] = useState<string | null>(null);

  const flat = [...(timeline.flat ?? [])].sort(
    (a, b) => a.timestamp_seconds - b.timestamp_seconds
  );
  const counts = new Map<string, number>();
  for (const e of flat) counts.set(e.type, (counts.get(e.type) ?? 0) + 1);
  const visible = typeFilter ? flat.filter((e) => e.type === typeFilter) : flat;

  return (
    <section
      data-testid="event-timeline"
      className="rounded-lg border border-line bg-white p-5"
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between text-left"
      >
        <span className="text-xs font-semibold uppercase tracking-wider text-ink-faint">
          {t("eventsLabel", { count: flat.length })}
        </span>
        <NavArrowDown
          width={14}
          height={14}
          className={`text-ink-faint transition-transform ${open ? "rotate-180" : ""}`}
          aria-hidden="true"
        />
      </button>
      {open && (
        <div className="mt-3">
          <div className="mb-3 flex flex-wrap gap-1.5">
            {Array.from(counts.entries()).map(([type, count]) => (
              <button
                key={type}
                type="button"
                onClick={() =>
                  setTypeFilter((cur) => (cur === type ? null : type))
                }
                className={`rounded border px-2 py-0.5 font-mono text-xs transition-colors ${
                  typeFilter === type
                    ? "border-bronze bg-bronze-wash text-bronze-deep"
                    : "border-line bg-surface text-ink-soft hover:border-bronze"
                }`}
              >
                {type.replace(/_/g, " ")} {count}
              </button>
            ))}
          </div>
          <div className="divide-y divide-line">
            {visible.map((e) => (
              <button
                key={e.event_id}
                type="button"
                data-testid="event-row"
                aria-label={t("jumpToQuote", {
                  time: formatClock(e.timestamp_seconds),
                })}
                onClick={() => select(e.event_id)}
                className={`flex w-full items-baseline gap-3 px-1 py-1.5 text-left font-mono text-xs transition-colors hover:bg-surface ${
                  activeEventId === e.event_id ? "bg-bronze-wash" : ""
                }`}
              >
                <span className="shrink-0 text-ink-faint">
                  {formatClock(e.timestamp_seconds)}
                </span>
                <span className="shrink-0 uppercase tracking-wider text-ink-soft">
                  {e.type.replace(/_/g, " ")}
                </span>
                <span className="min-w-0 flex-1 truncate text-ink">
                  ❝{e.verbatim_quote}❞
                </span>
              </button>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
