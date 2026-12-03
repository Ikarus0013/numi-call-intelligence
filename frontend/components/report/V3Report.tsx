"use client";

// V3 call report (NUM-855, spec NUM-853). Owns the evidence state machine
// (click-to-evidence, #e= / #item= deep links, Esc dismiss), fetches
// score-context, and assembles header → score → coaching point → tribunal
// → mechanics → events beside the sticky transcript pane. When the trust
// gate refused (cannot_assess), the report column is the RefusalCard and
// no score renders anywhere.

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocale, useTranslations } from "next-intl";
import { Skeleton } from "@/components/ui/Skeleton";
import { EvidenceProvider, type EvidenceApi } from "./evidence";
import { TranscriptPane, findSegmentIndex } from "./TranscriptPane";
import { TrustStrip } from "./TrustStrip";
import { RefusalCard } from "./RefusalCard";
import { ScoreHistogram } from "./ScoreHistogram";
import { UncertaintyBadge } from "./UncertaintyBadge";
import { CoachingPointCard } from "./CoachingPointCard";
import { TribunalSection } from "./TribunalSection";
import { MechanicsStrip } from "./MechanicsStrip";
import { EventTimelineList } from "./EventTimelineList";
import {
  formatClock,
  LOW_ASR_THRESHOLD,
  type CoachingPoint,
  type CriticDeltas,
  type EventTimeline,
  type FlatEvent,
  type HappyEarsDelta,
  type ReportTranscriptSegment,
  type Rubrics,
  type ScoreAuditLedger,
  type ScoreContext,
  type Synthesis,
  type TrustGates,
  type V3Metrics,
} from "./types";

export interface V3ReportCall {
  call_id: string;
  rep_name: string | null;
  call_date: string | null;
  duration_seconds: number | null;
  call_type: string | null;
  prospect_type: string | null;
  source: string | null;
  trust_gates?: TrustGates | null;
  transcript: {
    full_text: string;
    segments: ReportTranscriptSegment[] | null;
    language: string;
    asr_mean_confidence?: number | null;
  } | null;
  coaching: {
    overall_score: number;
    metrics?: V3Metrics | null;
    score_audit_ledger?: ScoreAuditLedger | null;
    coaching_point?: CoachingPoint | null;
    pipeline_version?: string | null;
  } | null;
  event_timeline?: EventTimeline;
  rubrics?: Rubrics;
  critic_deltas?: CriticDeltas;
  // NUM-941 (Direction C): synthesis + happy-ears delta passthrough,
  // present only when v3 synthesis / C9 ran.
  synthesis?: Synthesis;
  happy_ears_delta?: HappyEarsDelta;
}

function scoreColorClass(score: number): string {
  if (score >= 75) return "text-score-green";
  if (score >= 50) return "text-score-amber";
  return "text-score-red";
}

function parseHash(): { eventId: string | null; itemId: string | null } {
  if (typeof window === "undefined") return { eventId: null, itemId: null };
  const hash = window.location.hash;
  const e = hash.match(/^#e=(.+)$/);
  const item = hash.match(/^#item=(.+)$/);
  return { eventId: e ? decodeURIComponent(e[1]) : null, itemId: item ? decodeURIComponent(item[1]) : null };
}

export function V3Report({
  call,
  token,
  reclassifySaving,
  onReclassify,
}: {
  call: V3ReportCall;
  token: string | null;
  reclassifySaving: boolean;
  onReclassify: (t: string) => void;
}) {
  const t = useTranslations("report");
  const locale = useLocale();
  const segments = useMemo(
    () => call.transcript?.segments ?? [],
    [call.transcript]
  );
  const refused = call.trust_gates?.scorability_verdict === "cannot_assess";

  const events = useMemo(() => {
    const map = new Map<string, FlatEvent>();
    for (const e of call.event_timeline?.flat ?? []) map.set(e.event_id, e);
    return map;
  }, [call.event_timeline]);

  // Caution propagation (§3.6): events whose timestamp falls in a low-ASR
  // segment carry the ~ mark wherever their chip appears.
  const cautionEventIds = useMemo(() => {
    const set = new Set<string>();
    for (const e of Array.from(events.values())) {
      const idx = findSegmentIndex(segments, e.timestamp_seconds);
      const conf = idx >= 0 ? segments[idx]?.asr_confidence : undefined;
      if (conf != null && conf < LOW_ASR_THRESHOLD) set.add(e.event_id);
    }
    return set;
  }, [events, segments]);

  const [initialHash] = useState(parseHash);
  const [activeEventId, setActiveEventId] = useState<string | null>(() =>
    initialHash.eventId && events.has(initialHash.eventId)
      ? initialHash.eventId
      : null
  );
  const [sheetOpen, setSheetOpen] = useState(false);
  const transcriptAnchorRef = useRef<HTMLDivElement>(null);

  const select = useCallback(
    (eventId: string) => {
      if (!events.has(eventId)) return;
      setActiveEventId(eventId);
      window.history.replaceState(null, "", `#e=${encodeURIComponent(eventId)}`);
      if (window.matchMedia("(max-width: 1279px)").matches) setSheetOpen(true);
    },
    [events]
  );
  const clear = useCallback(() => {
    setActiveEventId(null);
    setSheetOpen(false);
    if (window.location.hash.startsWith("#e=")) {
      window.history.replaceState(
        null,
        "",
        window.location.pathname + window.location.search
      );
    }
  }, []);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") clear();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [clear]);

  const evidenceApi: EvidenceApi = useMemo(
    () => ({
      resolve: (id) => events.get(id),
      select,
      clear,
      activeEventId,
      cautionEventIds,
    }),
    [events, select, clear, activeEventId, cautionEventIds]
  );

  // Score context (D3) — only meaningful on scored v3 calls.
  const [scoreContext, setScoreContext] = useState<ScoreContext | null>(null);
  const [scoreContextLoading, setScoreContextLoading] = useState(!refused);
  useEffect(() => {
    if (refused || !call.rubrics) {
      setScoreContextLoading(false);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const apiUrl = process.env.NEXT_PUBLIC_API_URL;
        const headers: HeadersInit = token
          ? { Authorization: `Bearer ${token}` }
          : {};
        const r = await fetch(`${apiUrl}/calls/${call.call_id}/score-context`, {
          headers,
        });
        if (!cancelled && r.ok) setScoreContext(await r.json());
      } catch {
        // omit-when-absent: the score still renders with the calibrating
        // badge missing rather than a broken histogram
      } finally {
        if (!cancelled) setScoreContextLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [call.call_id, call.rubrics, refused, token]);

  const activeEvent = activeEventId ? events.get(activeEventId) ?? null : null;
  const overallScore =
    (call.rubrics?.scores?.overall as number | null | undefined) ??
    call.coaching?.overall_score ??
    null;

  const header = (
    <header className="mb-4 flex flex-wrap items-start justify-between gap-3 rounded-lg border border-line bg-white p-5">
      <div>
        <h1 className="text-base font-semibold text-ink">
          {call.prospect_type ?? t("callFallbackTitle")}
        </h1>
        <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-ink-soft">
          {call.rep_name && <span>{call.rep_name}</span>}
          {call.call_date && (
            <span>
              {new Date(call.call_date).toLocaleDateString(
                locale === "de" ? "de-DE" : "en-US",
                { dateStyle: "medium" }
              )}
            </span>
          )}
          <span className="font-mono">{formatClock(call.duration_seconds)}</span>
          {call.source && <span>{call.source.replace(/_/g, " ")}</span>}
        </div>
      </div>
      {call.trust_gates && (
        <TrustStrip
          trustGates={call.trust_gates}
          callType={call.call_type}
          transcriptLanguage={call.transcript?.language ?? null}
          transcriptAsrMeanConfidence={
            call.transcript?.asr_mean_confidence ?? null
          }
          reclassifySaving={reclassifySaving}
          onReclassify={onReclassify}
        />
      )}
    </header>
  );

  const transcriptPane = (
    <TranscriptPane
      segments={segments}
      activeEvent={activeEvent}
      onWhitespaceClick={clear}
      className="h-full max-h-[calc(100vh-2rem)]"
    />
  );

  const reportColumn = refused ? (
    <RefusalCard
      trustGates={call.trust_gates!}
      callType={call.call_type}
      durationSeconds={call.duration_seconds}
      transcriptLanguage={call.transcript?.language ?? null}
      transcriptAsrMeanConfidence={call.transcript?.asr_mean_confidence ?? null}
      hasTranscript={segments.length > 0}
      reclassifySaving={reclassifySaving}
      onReclassify={onReclassify}
      onViewTranscript={() => {
        if (window.matchMedia("(max-width: 1279px)").matches) {
          setSheetOpen(true);
        } else {
          transcriptAnchorRef.current?.scrollIntoView({ behavior: "smooth" });
        }
      }}
    />
  ) : (
    <div className="space-y-4">
      {/* A — score block */}
      <section
        data-testid="score-block"
        className="flex flex-wrap items-start gap-6 rounded-lg border border-line bg-white p-5"
      >
        <div className="shrink-0">
          {overallScore != null && (
            <div
              data-testid="overall-score"
              className={`font-mono text-5xl font-semibold ${scoreColorClass(overallScore)}`}
            >
              {overallScore}
            </div>
          )}
          {scoreContext?.percentile != null && (
            <div className="mt-1 text-xs text-ink-soft">
              {t("percentileCaption", {
                pct: Math.round(scoreContext.percentile * 100),
                n: scoreContext.n,
              })}
            </div>
          )}
          <div className="mt-3 space-y-1">
            {(["discovery", "objection_handling"] as const).map((dim) => {
              const v = call.rubrics?.scores?.[dim];
              if (v == null) return null;
              return (
                <button
                  key={dim}
                  type="button"
                  onClick={() =>
                    document
                      .getElementById(`dimension-${dim}`)
                      ?.scrollIntoView({ behavior: "smooth", block: "start" })
                  }
                  className="block font-mono text-xs text-ink-soft hover:text-bronze-deep"
                >
                  {t(dim === "discovery" ? "subDiscovery" : "subObjection")}{" "}
                  {v}
                </button>
              );
            })}
          </div>
        </div>
        <div className="min-w-[200px] flex-1">
          {scoreContextLoading ? (
            <Skeleton className="h-[72px] w-full" />
          ) : scoreContext ? (
            <>
              <ScoreHistogram context={scoreContext} score={overallScore} />
              {scoreContext.calibrating && (
                <div className="mt-2">
                  <UncertaintyBadge
                    text={`${t("calibrating")} · n=${scoreContext.n}`}
                    caption={scoreContext.calibrating_message}
                  />
                </div>
              )}
            </>
          ) : null}
        </div>
      </section>

      {/* B — the ONE coaching point (apex) */}
      {call.coaching?.coaching_point && (
        <CoachingPointCard point={call.coaching.coaching_point} />
      )}

      {/* C — tribunal */}
      {call.rubrics && (
        <TribunalSection
          rubrics={call.rubrics}
          criticDeltas={call.critic_deltas ?? null}
          ledger={call.coaching?.score_audit_ledger ?? null}
          initialOpenItemId={initialHash.itemId}
        />
      )}

      {/* D — mechanics strip */}
      {call.coaching?.metrics && (
        <MechanicsStrip
          metrics={call.coaching.metrics}
          speakerCount={call.trust_gates?.metadata?.speaker_count}
        />
      )}

      {/* E — event timeline */}
      {call.event_timeline && (
        <EventTimelineList timeline={call.event_timeline} />
      )}
    </div>
  );

  return (
    <EvidenceProvider value={evidenceApi}>
      <div data-testid="v3-report" className="animate-fade-in">
        {header}
        <div className="flex items-start gap-4">
          <div className="min-w-0 flex-1">{reportColumn}</div>
          {segments.length > 0 && (
            <div
              ref={transcriptAnchorRef}
              className="sticky top-4 hidden max-h-[calc(100vh-2rem)] w-[40%] min-w-[420px] xl:block"
            >
              {transcriptPane}
            </div>
          )}
        </div>

        {/* <1280px: transcript bottom sheet (§3, fallback) */}
        {sheetOpen && segments.length > 0 && (
          <div className="fixed inset-0 z-40 xl:hidden">
            <div
              className="absolute inset-0 bg-ink/20"
              onClick={clear}
              aria-hidden="true"
            />
            <div
              role="dialog"
              aria-label={t("transcriptLabel")}
              className="absolute inset-x-0 bottom-0 h-[70vh] rounded-t-xl border-t border-line bg-white p-2 shadow-sm"
            >
              <button
                type="button"
                aria-label={t("closeTranscript")}
                onClick={clear}
                className="mx-auto mb-1 block h-1.5 w-10 rounded-full bg-line"
              />
              <div className="h-[calc(70vh-2rem)] overflow-hidden">
                {transcriptPane}
              </div>
            </div>
          </div>
        )}
      </div>
    </EvidenceProvider>
  );
}
