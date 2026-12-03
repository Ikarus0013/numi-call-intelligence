"use client";

// CoachingPointCard (NUM-853 §3.3): the apex. Exactly one renders per
// report. The mono/sans split is the load-bearing honesty cue: measured
// quotes are mono, engine-authored text is sans. Never render
// engine-authored text in mono. Empty cited_event_ids ⇒ the point does
// not render as a verdict at all (D4).

import { useTranslations } from "next-intl";
import { EvidenceChip, useEvidence } from "./evidence";
import { formatClock, type CoachingPoint } from "./types";

export function CoachingPointCard({ point }: { point: CoachingPoint }) {
  const t = useTranslations("report");
  const { resolve, select } = useEvidence();

  if (!point.cited_event_ids?.length) return null;
  const primaryId = point.cited_event_ids[0];
  const primary = resolve(primaryId);
  if (!primary) return null;

  const saidNext = point.what_you_said_event_id
    ? resolve(point.what_you_said_event_id)
    : undefined;

  return (
    <section
      data-testid="coaching-point"
      className="rounded-lg border border-line border-l-[3px] border-l-bronze bg-white p-6"
    >
      <div className="mb-2 flex items-baseline justify-between">
        <span className="text-xs font-semibold uppercase tracking-wider text-bronze">
          {t("theOneThing")}
        </span>
        <span className="font-mono text-xs text-ink-faint">
          {formatClock(primary.timestamp_seconds)}
        </span>
      </div>
      <h2 className="mb-4 text-xl font-semibold leading-snug text-ink">
        {point.title}
      </h2>

      {/* The chip inside is the real button; the block itself is a
          convenience click target for the same select action. */}
      <div
        onClick={() => select(primaryId)}
        className="mb-4 block w-full cursor-pointer rounded bg-surface p-4 text-left transition-colors hover:bg-bronze-wash"
      >
        <span className="block font-mono text-sm leading-relaxed text-ink">
          ❝ {primary.verbatim_quote} ❞
        </span>
        <span className="mt-2 flex justify-end">
          <EvidenceChip eventId={primaryId} />
        </span>
      </div>

      {(saidNext || point.should_have_said_text) && (
        <div className="mb-4 grid gap-4 sm:grid-cols-2">
          {saidNext && (
            <div>
              <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-faint">
                {t("whatYouSaidNext")}
              </div>
              <p className="font-mono text-sm leading-relaxed text-ink-soft">
                ❝ {saidNext.verbatim_quote} ❞
              </p>
              <div className="mt-1.5">
                <EvidenceChip eventId={saidNext.event_id} />
              </div>
            </div>
          )}
          {point.should_have_said_text && (
            <div>
              <div className="mb-1.5 text-xs font-semibold uppercase tracking-wider text-ink-faint">
                {t("whatWouldHaveWorked")}
              </div>
              {/* Engine-authored: sans on purpose. The rep never said this. */}
              <p
                data-testid="should-have-said"
                className="text-sm leading-relaxed text-ink"
              >
                “{point.should_have_said_text}”
              </p>
            </div>
          )}
        </div>
      )}

      {point.drill && (
        <p className="text-sm leading-relaxed text-ink">
          <span className="mr-2 text-xs font-semibold uppercase tracking-wider text-ink-faint">
            {t("drill")}
          </span>
          {point.drill}
          {point.expected_delta && (
            <span className="text-ink-soft"> {point.expected_delta}</span>
          )}
        </p>
      )}
    </section>
  );
}
