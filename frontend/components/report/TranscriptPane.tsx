"use client";

// TranscriptPane (NUM-853 §3.6): permanently visible evidence surface.
// Click-to-evidence scrolls the cited segment to 25% from the pane top and
// highlights the exact verbatim quote; if the substring is not found (it
// was validated server-side), the whole segment highlights and a console
// warning carries the event_id. Segments with asr_confidence < 0.60 get a
// dotted caution underline; the key is absent on pre-NUM-845 rows and
// absence never reads as low confidence.

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  formatClock,
  LOW_ASR_THRESHOLD,
  type FlatEvent,
  type ReportTranscriptSegment,
} from "./types";

const VIRTUALIZE_AFTER = 300;

export function findSegmentIndex(
  segments: ReportTranscriptSegment[],
  timestampSeconds: number
): number {
  let nearest = -1;
  let nearestDist = Infinity;
  for (let i = 0; i < segments.length; i++) {
    const s = segments[i];
    if (s.start == null) continue;
    const end = s.end ?? segments[i + 1]?.start ?? Infinity;
    if (timestampSeconds >= s.start && timestampSeconds < end) return i;
    const dist = Math.abs(s.start - timestampSeconds);
    if (dist < nearestDist) {
      nearestDist = dist;
      nearest = i;
    }
  }
  return nearest;
}

function QuoteHighlight({
  text,
  quote,
  eventId,
}: {
  text: string;
  quote: string;
  eventId: string;
}) {
  const idx = text.indexOf(quote);
  if (idx < 0) {
    // Validated server-side against the raw transcript; display text should
    // match. Fall back to whole-segment highlight, keep the trail.
    console.warn(`NUM-855: quote substring not found for event ${eventId}`);
    return (
      <mark className="rounded-sm bg-bronze-wash text-bronze-deep">{text}</mark>
    );
  }
  return (
    <>
      {text.slice(0, idx)}
      <mark className="rounded-sm bg-bronze-wash text-bronze-deep">
        {quote}
      </mark>
      {text.slice(idx + quote.length)}
    </>
  );
}

export function TranscriptPane({
  segments,
  activeEvent,
  onWhitespaceClick,
  className = "",
}: {
  segments: ReportTranscriptSegment[];
  activeEvent: FlatEvent | null;
  onWhitespaceClick: () => void;
  className?: string;
}) {
  const t = useTranslations("report");
  const paneRef = useRef<HTMLDivElement>(null);
  const rowRefs = useRef<(HTMLDivElement | null)[]>([]);
  // Timestamp-click selection ("browse from the transcript side"); cleared
  // whenever a quote highlight lands.
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null);
  const [pulseKey, setPulseKey] = useState(0);

  const targetIdx = useMemo(
    () =>
      activeEvent
        ? findSegmentIndex(segments, activeEvent.timestamp_seconds)
        : -1,
    [activeEvent, segments]
  );

  useEffect(() => {
    if (!activeEvent || targetIdx < 0) return;
    setSelectedIdx(null);
    setPulseKey((k) => k + 1);
    const pane = paneRef.current;
    const row = rowRefs.current[targetIdx];
    if (!pane || !row) return;
    const reduced = window.matchMedia(
      "(prefers-reduced-motion: reduce)"
    ).matches;
    const top = row.offsetTop - pane.clientHeight * 0.25;
    pane.scrollTo({ top: Math.max(0, top), behavior: reduced ? "auto" : "smooth" });
  }, [activeEvent, targetIdx]);

  const virtualize = segments.length > VIRTUALIZE_AFTER;

  return (
    <div
      ref={paneRef}
      data-testid="transcript-pane"
      onClick={(e) => {
        if (e.target === e.currentTarget) onWhitespaceClick();
      }}
      className={`overflow-y-auto rounded-lg border border-line bg-white p-4 ${className}`}
    >
      <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-ink-faint">
        {t("transcriptLabel")}
      </div>
      {segments.map((seg, i) => {
        const isTarget = i === targetIdx && activeEvent != null;
        const isSelected = i === selectedIdx;
        const lowAsr =
          seg.asr_confidence != null && seg.asr_confidence < LOW_ASR_THRESHOLD;
        const isRep =
          seg.speaker === "rep" ||
          seg.speaker === "Rep" ||
          seg.speaker === "SPEAKER_00";
        return (
          <div
            key={isTarget ? `${i}-${pulseKey}` : i}
            ref={(el) => {
              rowRefs.current[i] = el;
            }}
            data-testid="transcript-segment"
            data-segment-index={i}
            className={`flex gap-3 rounded px-2 py-2 motion-reduce:animate-none ${
              isTarget || isSelected
                ? "border-l-2 border-bronze pl-[6px]"
                : "border-l-2 border-transparent pl-[6px]"
            } ${isTarget ? "animate-pulse-wash" : ""} ${
              virtualize ? "[content-visibility:auto]" : ""
            }`}
          >
            <div className="w-16 shrink-0">
              {seg.speaker && (
                <div
                  className={`truncate font-mono text-xs font-semibold ${
                    isRep ? "text-bronze-deep" : "text-ink-soft"
                  }`}
                >
                  {seg.speaker}
                </div>
              )}
              {seg.start != null && (
                <button
                  type="button"
                  aria-label={t("selectSegment", {
                    time: formatClock(seg.start),
                  })}
                  onClick={() => setSelectedIdx(i)}
                  className="font-mono text-xs text-ink-faint hover:text-bronze-deep"
                >
                  {formatClock(seg.start)}
                </button>
              )}
            </div>
            <p
              title={
                lowAsr
                  ? t("lowAsrSegment", {
                      confidence: seg.asr_confidence!.toFixed(2),
                    })
                  : undefined
              }
              data-low-asr={lowAsr || undefined}
              className={`min-w-0 flex-1 font-mono text-sm leading-relaxed text-ink ${
                lowAsr
                  ? "underline decoration-verdict-partial decoration-dotted underline-offset-4"
                  : ""
              }`}
            >
              {isTarget && activeEvent ? (
                <QuoteHighlight
                  text={seg.text}
                  quote={activeEvent.verbatim_quote}
                  eventId={activeEvent.event_id}
                />
              ) : (
                seg.text
              )}
            </p>
          </div>
        );
      })}
    </div>
  );
}
