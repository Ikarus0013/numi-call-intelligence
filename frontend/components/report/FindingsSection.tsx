"use client";

// FindingsSection (NUM-947 / Direction C, redlines NUM-942 §5): "Was zählt".
// Renders the priority finding, 2-3 ranked findings, and capped praise from
// real synthesis (no placeholders). Honesty rules carried verbatim from the
// redline:
//   - should_have_said is ALWAYS labeled "Modell-Vorschlag, kein Zitat" and
//     rendered as engine-authored sans italic, never as a transcript quote.
//   - measured quotes are citation-marked (❝ ❞) with a mono timestamp meta;
//     engine-authored coaching + suggestions carry no citation marks.
//   - praise never exceeds praise.budget_cap (capped again here defensively)
//     and the whole Stärken block is omitted when nothing is surfaced.
//   - priority_point and ranked_findings never overlap (backend ranks[0] vs
//     ranks[1:]), so the priority card is rank "Priorität" and ranked cards
//     count up from 02.

import { useTranslations } from "next-intl";
import { useEvidence } from "./evidence";
import {
  formatClock,
  type PraiseItem,
  type Synthesis,
  type SynthesisCitation,
  type SynthesisFinding,
  type SynthesisPriorityPoint,
} from "./types";

// Ranked finding cards shown below the priority point (spec: 2-3).
const MAX_RANKED = 3;

// German severity labels + chip styling. critical/high read as danger,
// medium as warn — mirrors the redline sevtag styles.
const SEVERITY: Record<string, { key: string; cls: string }> = {
  critical: { key: "sevCritical", cls: "bg-[#f7e9e6] text-verdict-no" },
  high: { key: "sevHigh", cls: "bg-[#f7e9e6] text-verdict-no" },
  medium: { key: "sevMedium", cls: "bg-[#f6efe0] text-verdict-partial" },
};

// The accent-bordered "▶ Abspielen" quote block. The quote text comes from
// the synthesis citation (engine-measured), and the play button jumps the
// transcript to the cited moment via the shared evidence state.
function PlayQuote({ citation }: { citation: SynthesisCitation }) {
  const t = useTranslations("report");
  const { select } = useEvidence();
  if (!citation.verbatim_quote) return null;

  const meta = [
    citation.event_id,
    formatClock(citation.timestamp_seconds),
    citation.speaker,
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div className="mt-[11px] flex items-start gap-[11px] rounded-r-lg border-l-2 border-bronze bg-paper px-[13px] py-[9px]">
      <button
        type="button"
        aria-label={t("playLabel", { time: formatClock(citation.timestamp_seconds) })}
        onClick={() => select(citation.event_id)}
        className="mt-px flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-[7px] bg-bronze text-white transition-colors hover:bg-bronze-deep"
      >
        <svg viewBox="0 0 24 24" fill="currentColor" className="h-[11px] w-[11px]">
          <path d="M8 5v14l11-7z" />
        </svg>
      </button>
      <span className="text-[12.5px] leading-[1.5] text-ink">
        {/* engine-measured: mono on the timestamp meta only; the quote stays
            readable sans but is wrapped as a literal citation. */}
        ❝ {citation.verbatim_quote} ❞
        <span className="mt-[5px] block font-mono text-[11px] text-ink-faint">
          {meta}
        </span>
      </span>
    </div>
  );
}

function PriorityCard({ point }: { point: SynthesisPriorityPoint }) {
  const t = useTranslations("report");
  const shs = point.should_have_said;

  return (
    <div
      data-testid="finding-priority"
      className="rounded-xl border border-line border-l-[3px] border-l-bronze bg-bronze-wash px-[18px] py-4"
    >
      <div className="mb-[7px] flex items-center gap-[9px]">
        <span className="font-mono text-[11px] font-semibold text-ink-faint">
          {t("findingsPriorityRank")}
        </span>
        <span className="text-[14px] font-semibold tracking-[-0.01em] text-bronze-deep">
          {point.summary}
        </span>
      </div>
      {point.coaching_text && (
        <p className="text-[13px] leading-[1.5] text-ink-soft">
          {point.coaching_text}
        </p>
      )}
      {point.citation && <PlayQuote citation={point.citation} />}

      {shs?.suggested_line && (
        <div className="mt-[11px] rounded-[9px] border border-dashed border-line bg-paper px-[13px] py-[11px]">
          <div className="mb-[6px] inline-flex items-center gap-[6px] text-[10px] font-semibold uppercase tracking-[0.05em] text-verdict-partial">
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="h-3 w-3"
            >
              <path d="M12 16V12M12 8H12.01" />
              <circle cx="12" cy="12" r="9" />
            </svg>
            {t("suggestLabel")}
          </div>
          {/* Engine-authored model suggestion — sans italic, in quotes, never
              a citation. The rep never said this. */}
          <p
            data-testid="should-have-said"
            className="text-[13px] italic leading-[1.5] text-ink"
          >
            “{shs.suggested_line}”
          </p>
          <p className="mt-[5px] text-[11.5px] leading-[1.4] text-ink-faint">
            {t("suggestNote")}
          </p>
        </div>
      )}
    </div>
  );
}

function RankedCard({
  finding,
  rank,
}: {
  finding: SynthesisFinding;
  rank: string;
}) {
  const t = useTranslations("report");
  const sev = SEVERITY[finding.severity];
  const citation: SynthesisCitation | null = finding.cited_event_ids?.length
    ? {
        event_id: finding.cited_event_ids[0],
        timestamp_seconds: finding.timestamp_seconds,
        speaker: null,
        verbatim_quote: null,
      }
    : null;

  return (
    <div
      data-testid="finding-ranked"
      className="rounded-xl border border-line bg-surface px-[18px] py-4"
    >
      <div className="mb-[7px] flex items-center gap-[9px]">
        <span className="font-mono text-[11px] font-semibold text-ink-faint">
          {rank}
        </span>
        <span className="text-[14px] font-semibold tracking-[-0.01em] text-ink">
          {finding.summary}
        </span>
        {sev && (
          <span
            className={`ml-auto rounded-[5px] px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.04em] ${sev.cls}`}
          >
            {t(sev.key)}
          </span>
        )}
      </div>
      {finding.coaching_text && (
        <p className="text-[13px] leading-[1.5] text-ink-soft">
          {finding.coaching_text}
        </p>
      )}
      {/* Ranked findings carry only an event id + timestamp on the wire, so
          their quote is resolved live from the evidence map. */}
      <RankedQuote citation={citation} />
    </div>
  );
}

// Ranked findings have no inline verbatim_quote; resolve it from the shared
// evidence map so the play-quote block matches the priority card.
function RankedQuote({ citation }: { citation: SynthesisCitation | null }) {
  const { resolve } = useEvidence();
  if (!citation) return null;
  const ev = resolve(citation.event_id);
  if (!ev) return null;
  return (
    <PlayQuote
      citation={{
        event_id: ev.event_id,
        timestamp_seconds: ev.timestamp_seconds,
        speaker: ev.speaker ?? null,
        verbatim_quote: ev.verbatim_quote,
      }}
    />
  );
}

// A single Stärken row: engine praise statement (description) + the cited
// transcript quote resolved live from the evidence map (italic) + timestamp.
// The quote is omitted when the cited event cannot be resolved — never a
// fabricated strength.
function PraiseRow({ item }: { item: PraiseItem }) {
  const { resolve } = useEvidence();
  const ev = item.cited_event_ids?.length
    ? resolve(item.cited_event_ids[0])
    : undefined;

  return (
    <div className="flex gap-[11px] border-t border-[#dde6d4] py-[9px] first:border-t-0 first:pt-0">
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        className="mt-px h-[18px] w-[18px] shrink-0 text-verdict-yes"
      >
        <path d="M5 13L9 17L19 7" />
      </svg>
      <span className="text-[12.5px] leading-[1.45] text-ink">
        {item.description}{" "}
        {ev?.verbatim_quote && (
          <>
            <span className="italic text-ink-soft">“{ev.verbatim_quote}”</span>
            <span className="ml-[5px] font-mono text-[10.5px] text-ink-faint">
              {formatClock(ev.timestamp_seconds)}
            </span>
          </>
        )}
      </span>
    </div>
  );
}

export function FindingsSection({ synthesis }: { synthesis: Synthesis }) {
  const t = useTranslations("report");

  const priority = synthesis.priority_point;
  // Spec: 2-3 ranked cards below the priority point. The backend ranks the
  // full remaining set; surface only the top few so the section stays the
  // "was zählt" shortlist, not an exhaustive dump.
  const ranked = (synthesis.ranked_findings ?? []).slice(0, MAX_RANKED);

  const praise = synthesis.praise;
  const cap = praise?.budget_cap ?? 0;
  // Defensive: the backend already caps surfaced at budget_cap, but enforce
  // it here so the UI can never exceed the cap regardless of payload.
  const surfaced = (praise?.surfaced ?? []).slice(0, cap);

  // Nothing to render at all -> render nothing (no empty shell).
  if (!priority && ranked.length === 0 && surfaced.length === 0) return null;

  return (
    <section data-testid="findings-section" className="space-y-3">
      <div className="flex items-baseline gap-2">
        <h2 className="text-base font-semibold text-ink">
          {t("findingsHeading")}
        </h2>
        <span className="text-xs text-ink-faint">{t("findingsSub")}</span>
      </div>

      {priority && <PriorityCard point={priority} />}

      {ranked.map((f, i) => (
        <RankedCard
          key={f.key || `${f.source}-${i}`}
          finding={f}
          rank={String(i + 2).padStart(2, "0")}
        />
      ))}

      {surfaced.length > 0 && (
        <div
          data-testid="praise-block"
          className="rounded-xl border border-[#dde6d4] bg-[#eef2e9] px-[18px] py-4"
        >
          <div className="mb-[11px] flex items-center gap-2">
            <span className="text-[14px] font-semibold text-verdict-yes">
              {t("praiseHeading")}
            </span>
            <span className="ml-auto font-mono text-[11px] text-ink-soft">
              {t("praiseCap", { shown: surfaced.length, cap })}
            </span>
          </div>
          {surfaced.map((p, i) => (
            <PraiseRow key={i} item={p} />
          ))}
        </div>
      )}
    </section>
  );
}
