"use client";

// ScorecardHero (NUM-944 / Direction C, redlines NUM-942 §2): the big
// overall score + adaptive per-dimension bars + an aggregates-only context
// line. Everything renders from real fields:
//   - rubrics.scores       -> overall + per-dimension bars (non-null only)
//   - rubrics.calibration  -> calibrating state + "unsicher" tags + percentile
//   - score-context        -> live team percentile + histogram (preferred)
//   - synthesis.baselines  -> own-average + team-median deltas (BetrVG-safe)
//
// Honesty rules: dims with a null score are hidden (adaptive per call type);
// baselines absent -> the delta clause is omitted, never zero-filled; the
// "unsicher" tag is omit-when-absent (the serializer does not emit
// uncertainty_labels yet, so no doubt is fabricated). BetrVG: deltas vs
// own-average + team-median only, no per-rep rank ever, aggregates_only is
// asserted before any delta renders.

import { useTranslations } from "next-intl";
import { ScoreHistogram } from "./ScoreHistogram";
import { UncertaintyBadge } from "./UncertaintyBadge";
import type { Rubrics, ScoreContext, Synthesis } from "./types";

// Render order is fixed; each entry is hidden when its score is null, so the
// strip adapts to whichever dimensions the call type scored.
const DIMENSIONS = [
  { key: "discovery", label: "dimDiscovery" },
  { key: "objection_handling", label: "dimObjection" },
  { key: "bant_coverage", label: "dimBant" },
  { key: "demo_engagement", label: "dimDemo" },
] as const;

// Minimum reference calls before the team comparison turns on (mirrors the
// backend CALIBRATING_THRESHOLD intent; surfaced only as copy here).
const CALIBRATING_MIN = 10;

export function ScorecardHero({
  rubrics,
  synthesis,
  scoreContext,
}: {
  rubrics: Rubrics;
  synthesis?: Synthesis | null;
  scoreContext?: ScoreContext | null;
}) {
  const t = useTranslations("report");

  const overall = rubrics.scores?.overall ?? null;
  const calibration = rubrics.calibration;
  const uncertain = new Set(calibration?.uncertainty_labels ?? []);

  // Prefer the live team distribution from score-context; fall back to the
  // calibration envelope's stored percentile.
  const calibrating =
    scoreContext?.calibrating ?? calibration?.calibrating ?? false;
  const percentile =
    scoreContext?.percentile ?? calibration?.overall_percentile ?? null;

  const dims = DIMENSIONS.map((d) => ({
    ...d,
    score: rubrics.scores?.[d.key],
    low: uncertain.has(d.key),
  })).filter((d) => d.score != null) as {
    key: string;
    label: string;
    score: number;
    low: boolean;
  }[];

  // BetrVG: deltas only when aggregates_only is asserted true.
  const baselines =
    synthesis?.baselines && synthesis.baselines.aggregates_only === true
      ? synthesis.baselines
      : null;
  const ownDelta = baselines?.own_best.delta ?? null;
  const teamDelta = baselines?.team_median.delta ?? null;

  function deltaClass(d: number): string {
    return d >= 0 ? "text-verdict-yes" : "text-verdict-no";
  }
  function signed(d: number): string {
    return d > 0 ? `+${d}` : `${d}`;
  }

  return (
    <section data-testid="scorecard-hero">
      <div className="grid grid-cols-1 overflow-hidden rounded-[14px] border border-line bg-surface sm:grid-cols-[240px_1fr]">
        {/* left — overall score */}
        <div
          data-testid="score-block"
          className="flex flex-col justify-center border-b border-line bg-bronze-wash px-7 py-[26px] sm:border-b-0 sm:border-r"
        >
          {calibrating && (
            <span className="mb-1.5 inline-flex w-fit items-center rounded border border-[#ECDFC3] bg-[#F6EFE0] px-[7px] py-0.5 text-[9.5px] font-semibold uppercase tracking-[0.04em] text-verdict-partial">
              {t("heroCalibratedBadge")}
            </span>
          )}
          <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-bronze-deep">
            {t("heroOverallLabel")}
          </div>
          {overall != null && (
            <div
              data-testid="overall-score"
              className="my-[6px] font-mono text-[64px] font-semibold leading-[0.95] tracking-[-0.03em] text-bronze-deep"
            >
              {overall}
              <span className="text-[24px] font-medium text-bronze">/100</span>
            </div>
          )}
          {calibrating && (
            <div className="text-[13px] font-[550] text-bronze-deep">
              {t("heroProvisionalWord")}
            </div>
          )}
        </div>

        {/* right — adaptive dimension bars */}
        <div className="flex flex-col justify-center gap-[14px] px-[26px] py-[22px]">
          {dims.map((d) => (
            <div key={d.key} data-testid={`hero-dim-${d.key}`}>
              <div className="mb-[6px] flex items-baseline gap-2">
                <span className="text-[12.5px] font-[550] text-ink">
                  {t(d.label)}
                </span>
                {d.low && (
                  <span className="rounded border border-[#ECDFC3] bg-[#F6EFE0] px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-[0.04em] text-verdict-partial">
                    {t("heroUncertain")}
                  </span>
                )}
                <span className="ml-auto font-mono text-[12.5px] font-semibold text-ink-soft">
                  {d.score}
                </span>
              </div>
              <div className="h-[6px] overflow-hidden rounded-[3px] bg-[#E7E0D3]">
                <div
                  className={`h-full rounded-[3px] ${d.low ? "bg-verdict-partial" : "bg-bronze"}`}
                  style={{ width: `${Math.max(0, Math.min(100, d.score))}%` }}
                />
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* context — calibrating shows the histogram, else the deltas line */}
      {calibrating && scoreContext ? (
        <div className="mt-[14px]">
          <ScoreHistogram context={scoreContext} score={overall} />
          <div className="mt-2">
            <UncertaintyBadge
              text={t("heroCalibratedBadge")}
              caption={t("heroCalibratingCaption", {
                n: scoreContext.n,
                min: CALIBRATING_MIN,
              })}
            />
          </div>
        </div>
      ) : (
        (percentile != null || ownDelta != null || teamDelta != null) && (
          <div
            data-testid="hero-context"
            className="mt-[14px] flex flex-wrap items-center gap-[10px] text-[12.5px] text-ink-soft"
          >
            {percentile != null && (
              <span className="font-semibold text-ink">
                {t("heroPercentile", { pct: Math.round(percentile * 100) })}
              </span>
            )}
            {ownDelta != null && (
              <>
                {percentile != null && (
                  <span className="text-ink-faint" aria-hidden="true">
                    ·
                  </span>
                )}
                <span>
                  <span
                    className={`font-mono font-semibold ${deltaClass(ownDelta)}`}
                  >
                    {signed(ownDelta)}
                  </span>{" "}
                  {t("heroOwnDeltaSuffix")}
                </span>
              </>
            )}
            {teamDelta != null && (
              <>
                {(percentile != null || ownDelta != null) && (
                  <span className="text-ink-faint" aria-hidden="true">
                    ·
                  </span>
                )}
                <span>
                  <span
                    className={`font-mono font-semibold ${deltaClass(teamDelta)}`}
                  >
                    {signed(teamDelta)}
                  </span>{" "}
                  {t("heroTeamDeltaSuffix")}
                </span>
              </>
            )}
          </div>
        )
      )}
    </section>
  );
}
