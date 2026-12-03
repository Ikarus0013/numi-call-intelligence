"use client";

// Audit trail "So entsteht die Bewertung" (NUM-945 / Direction C, redlines
// NUM-942 §3). One card per scored rubric criterion. The collapsed row shows
// the German anchor question + the final chip (Ja/Teilweise/Nein). Expanding
// reveals the three-step chain that produced the value:
//   1. Bewerter — first assessment + rationale + the cited transcript quote
//      (resolved live via event_timeline.flat; omitted when it cannot resolve,
//      never a blank quote).
//   2. Kritiker — "bestätigt", or a prominent "Heruntergestuft von X auf Y"
//      downgrade badge + counter evidence + counter quote.
//   3. Endwert — the final chip + points_earned / points_possible.
// Rows come from the P3 score_audit_ledger when present, falling back to the
// assessments × critic_deltas join on pre-ledger rows. One downgrade row is
// pre-expanded so the rater/critic mechanic is visible without a click.

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { NavArrowDown } from "iconoir-react";
import { useEvidence } from "./evidence";
import {
  finalAssessment,
  formatClock,
  type Assessment,
  type CriticDeltas,
  type CriticDisagreement,
  type Rubrics,
  type ScoreAuditLedger,
} from "./types";

interface CriticModel {
  verdict: CriticDisagreement;
  from: Assessment;
  to: Assessment;
  counterEvidence: string;
  cited: string[];
}

interface AuditRow {
  itemId: string;
  anchor: string;
  raterAssessment: Assessment;
  final: Assessment;
  rationale: string;
  raterCited: string[];
  mechanicalIntervention: string | null;
  critic: CriticModel | null;
  pointsEarned: number | null;
  pointsPossible: number | null;
  isDowngrade: boolean;
}

// German verdict labels for chips + the "Erstwert" line.
function assessmentLabel(
  a: Assessment,
  t: ReturnType<typeof useTranslations<"report">>
): string {
  switch (a) {
    case "yes":
      return t("assessYes");
    case "partial":
      return t("assessPartial");
    case "no":
      return t("assessNo");
    case "n/a":
      return t("notApplicable");
    default:
      return t("notAssessable");
  }
}

const CHIP_STYLES: Record<Assessment, string> = {
  yes: "bg-[#eef2e9] text-verdict-yes",
  partial: "bg-[#f6efe0] text-verdict-partial",
  no: "bg-[#f7e9e6] text-verdict-no",
  "n/a": "bg-surface text-ink-faint",
  not_assessable: "bg-surface text-ink-faint",
};

function VerdictChip({ assessment }: { assessment: Assessment }) {
  const t = useTranslations("report");
  return (
    <span
      data-testid="verdict-chip"
      data-assessment={assessment}
      className={`shrink-0 rounded-md px-[11px] py-1 text-[11.5px] font-semibold ${CHIP_STYLES[assessment]}`}
    >
      {assessmentLabel(assessment, t)}
    </span>
  );
}

// Resolves a cited event to its transcript quote and renders it as a
// clickable block that jumps the transcript. A citation that cannot resolve
// renders nothing — a quote block is never shown blank (Done-when §2).
function AuditQuote({
  eventId,
  counter = false,
}: {
  eventId: string | undefined;
  counter?: boolean;
}) {
  const { resolve, select } = useEvidence();
  const t = useTranslations("report");
  if (!eventId) return null;
  const event = resolve(eventId);
  if (!event || !event.verbatim_quote) return null;

  const clock = formatClock(event.timestamp_seconds);
  const cite = [event.event_id, clock, event.speaker]
    .filter(Boolean)
    .join(" · ");

  return (
    <button
      type="button"
      aria-label={t("jumpToQuote", { time: clock })}
      onClick={() => select(eventId)}
      className={`mt-[9px] block w-full rounded-r-lg border-l-2 bg-paper px-[13px] py-[9px] text-left text-[12.5px] leading-[1.5] text-ink transition-colors hover:bg-bronze-wash ${
        counter ? "border-verdict-no" : "border-bronze"
      }`}
    >
      ❝ {event.verbatim_quote} ❞
      <span className="mt-[5px] block font-mono text-[11px] text-ink-faint">
        {cite}
      </span>
    </button>
  );
}

function AuditStepLabel({
  title,
  sub,
  tone,
}: {
  title: string;
  sub?: string;
  tone: "rater" | "critic" | "final";
}) {
  const toneCls =
    tone === "rater"
      ? "text-bronze-deep"
      : tone === "critic"
        ? "text-verdict-no"
        : "text-ink";
  return (
    <div
      className={`shrink-0 pt-px text-[11px] font-semibold uppercase tracking-[0.06em] ${toneCls}`}
    >
      {title}
      {sub && (
        <span className="mt-0.5 block text-[10px] font-medium normal-case tracking-normal text-ink-faint">
          {sub}
        </span>
      )}
    </div>
  );
}

function fmtPoints(n: number): string {
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

function AuditExpander({ row }: { row: AuditRow }) {
  const t = useTranslations("report");
  const critic = row.critic;

  return (
    <div
      data-testid="audit-expander"
      className="border-t border-line/70 px-4 pb-4"
    >
      {/* 1. Bewerter */}
      <div className="grid grid-cols-[96px_1fr] gap-[14px] border-b border-line/70 py-[14px]">
        <AuditStepLabel
          title={t("auditStepRater")}
          sub={t("auditStepRaterSub")}
          tone="rater"
        />
        <div className="text-[13px] leading-[1.5] text-ink-soft">
          <span className="font-semibold text-ink">
            {t("auditFirstValue", {
              value: assessmentLabel(row.raterAssessment, t),
            })}
          </span>{" "}
          {row.rationale}
          {row.mechanicalIntervention && (
            <span className="mt-1 block text-[12px] italic text-ink-faint">
              {row.mechanicalIntervention}
            </span>
          )}
          <AuditQuote eventId={row.raterCited[0]} />
        </div>
      </div>

      {/* 2. Kritiker — only when a critic actually reviewed this item */}
      {critic && (
        <div className="grid grid-cols-[96px_1fr] gap-[14px] border-b border-line/70 py-[14px]">
          <AuditStepLabel
            title={t("auditStepCritic")}
            sub={t("auditStepCriticSub")}
            tone="critic"
          />
          <div className="text-[13px] leading-[1.5] text-ink-soft">
            {row.isDowngrade ? (
              <div
                data-testid="downgrade-badge"
                className="mb-[9px] inline-flex items-center gap-[7px] rounded-md border border-[#eccfc9] bg-[#f7e9e6] px-[10px] py-[5px] text-[12px] font-semibold text-verdict-no"
              >
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className="h-[14px] w-[14px]"
                  aria-hidden="true"
                >
                  <path d="M12 5V19M12 19L6 13M12 19L18 13" />
                </svg>
                {t("auditDowngraded", {
                  from: assessmentLabel(critic.from, t),
                  to: assessmentLabel(critic.to, t),
                })}
              </div>
            ) : (
              <span className="mr-1.5 inline-flex items-center gap-[6px] align-middle text-[12px] font-semibold text-verdict-yes">
                <svg
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  className="h-[13px] w-[13px]"
                  aria-hidden="true"
                >
                  <path d="M5 13L9 17L19 7" />
                </svg>
                {t("auditConfirmed")}
              </span>
            )}
            {critic.counterEvidence}
            {row.isDowngrade && (
              <AuditQuote eventId={critic.cited[0]} counter />
            )}
          </div>
        </div>
      )}

      {/* 3. Endwert */}
      <div className="grid grid-cols-[96px_1fr] gap-[14px] pt-[14px]">
        <AuditStepLabel title={t("auditStepFinal")} tone="final" />
        <div className="flex items-center gap-[10px]">
          <VerdictChip assessment={row.final} />
          {row.pointsEarned != null && row.pointsPossible != null && (
            <span className="font-mono text-[12px] font-semibold text-ink-soft">
              {t("auditPoints", {
                earned: fmtPoints(row.pointsEarned),
                possible: fmtPoints(row.pointsPossible),
              })}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function AuditRowCard({
  row,
  open,
  onToggle,
}: {
  row: AuditRow;
  open: boolean;
  onToggle: () => void;
}) {
  const t = useTranslations("report");
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (open && ref.current && window.location.hash === `#item=${row.itemId}`) {
      ref.current.scrollIntoView({ block: "center" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div
      ref={ref}
      id={`item-${row.itemId}`}
      data-testid="tribunal-row"
      className="mb-[10px] overflow-hidden rounded-xl border border-line bg-surface"
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={`audit-${row.itemId}`}
        onClick={onToggle}
        className="flex w-full items-center gap-3 px-4 py-[14px] text-left"
      >
        <span className="min-w-0 flex-1 text-[13.5px] font-medium text-ink">
          {row.anchor}
        </span>
        <VerdictChip assessment={row.final} />
        <NavArrowDown
          width={15}
          height={15}
          className={`shrink-0 text-ink-faint transition-transform ${open ? "rotate-180" : ""}`}
          aria-hidden="true"
        />
      </button>
      {open && (
        <div id={`audit-${row.itemId}`}>
          <AuditExpander row={row} />
        </div>
      )}
    </div>
  );
}

function buildRows(
  rubrics: Rubrics,
  criticDeltas: CriticDeltas | null,
  ledger: ScoreAuditLedger | null
): AuditRow[] {
  const items = new Map(rubrics.items.map((i) => [i.id, i]));

  // Primary path: the P3 score audit ledger is the authoritative chain.
  if (ledger?.entries?.length) {
    return ledger.entries.map((e) => {
      const critic: CriticModel | null = e.critic
        ? {
            verdict: e.critic.verdict,
            from: e.critic.from_assessment,
            to: e.critic.to_assessment,
            counterEvidence: e.critic.counter_evidence,
            cited: e.critic.cited_event_ids ?? [],
          }
        : null;
      return {
        itemId: e.item_id,
        anchor:
          e.rubric_anchor || items.get(e.item_id)?.description || e.item_id,
        raterAssessment: e.rater.assessment,
        final: e.final_assessment,
        rationale: e.rater.rationale,
        raterCited: e.rater.cited_event_ids ?? [],
        mechanicalIntervention: e.rater.mechanical_intervention,
        critic,
        pointsEarned: e.points_earned,
        pointsPossible: e.points_possible,
        isDowngrade: critic != null && critic.verdict !== "confirm",
      };
    });
  }

  // Fallback: pre-ledger rows reconstruct the chain from the assessments ×
  // critic_deltas join. Points are unknown here, so the Endwert step shows
  // the chip only.
  const verdicts = new Map(
    (criticDeltas?.verdicts ?? []).map((v) => [v.item_id, v])
  );
  return rubrics.assessments.map((a) => {
    const v = verdicts.get(a.item_id);
    const final = finalAssessment(a, v);
    const critic: CriticModel | null = v
      ? {
          verdict: v.disagreement,
          from: v.from_assessment ?? a.assessment,
          to: v.to_assessment ?? final,
          counterEvidence: v.counter_evidence,
          cited: v.cited_event_ids ?? [],
        }
      : null;
    return {
      itemId: a.item_id,
      anchor: a.rubric_anchor || items.get(a.item_id)?.description || a.item_id,
      raterAssessment: a.assessment,
      final,
      rationale: a.rationale,
      raterCited: a.cited_event_ids ?? [],
      mechanicalIntervention: null,
      critic,
      pointsEarned: null,
      pointsPossible: null,
      isDowngrade: critic != null && critic.verdict !== "confirm",
    };
  });
}

export function TribunalSection({
  rubrics,
  criticDeltas,
  ledger,
  initialOpenItemId,
}: {
  rubrics: Rubrics;
  criticDeltas: CriticDeltas | null;
  ledger: ScoreAuditLedger | null;
  initialOpenItemId: string | null;
}) {
  const t = useTranslations("report");
  const rows = buildRows(rubrics, criticDeltas, ledger);

  // Pre-expand: the deep-linked row (if any) plus the first row the critic
  // downgraded, so the rater/critic mechanic is visible on first paint.
  const firstDowngradeId = rows.find((r) => r.isDowngrade)?.itemId ?? null;
  const [openItems, setOpenItems] = useState<Set<string>>(() => {
    const set = new Set<string>();
    if (initialOpenItemId) set.add(initialOpenItemId);
    if (firstDowngradeId) set.add(firstDowngradeId);
    return set;
  });

  function toggle(itemId: string) {
    setOpenItems((prev) => {
      const next = new Set(prev);
      if (next.has(itemId)) next.delete(itemId);
      else next.add(itemId);
      return next;
    });
  }

  if (rows.length === 0) return null;

  return (
    <section data-testid="tribunal-section" className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-2">
        <h2 className="text-base font-semibold text-ink">
          {t("auditHeading")}
        </h2>
        <span className="text-xs text-ink-faint">{t("auditSub")}</span>
        <span className="ml-auto font-mono text-[11px] text-ink-faint">
          {t("auditCount", { count: rows.length })}
        </span>
      </div>
      <div>
        {rows.map((row) => (
          <AuditRowCard
            key={row.itemId}
            row={row}
            open={openItems.has(row.itemId)}
            onToggle={() => toggle(row.itemId)}
          />
        ))}
      </div>
    </section>
  );
}
