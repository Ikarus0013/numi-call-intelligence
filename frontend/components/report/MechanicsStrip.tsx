"use client";

// MechanicsStrip (NUM-853 §3.5): deterministic floor metrics as small mono
// facts. Deliberately small, no semantic colors — mechanics must never
// look like verdicts.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { formatClock, type V3Metrics } from "./types";

function Stat({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div title={hint} className="flex flex-col gap-0.5">
      <span className="text-xs uppercase tracking-wider text-ink-faint">
        {label}
      </span>
      <span className="font-mono text-sm text-ink">{value}</span>
    </div>
  );
}

export function MechanicsStrip({
  metrics,
  speakerCount,
}: {
  metrics: V3Metrics;
  speakerCount?: number;
}) {
  const t = useTranslations("report");
  const [perSpeakerOpen, setPerSpeakerOpen] = useState(false);
  const perAttendee = metrics.per_attendee;
  const showPerSpeaker =
    perAttendee != null && speakerCount != null && speakerCount > 2;

  return (
    <section
      data-testid="mechanics-strip"
      className="rounded-lg border border-line bg-white p-4"
    >
      <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-ink-faint">
        {t("mechanicsLabel")}
      </div>
      <div className="flex flex-wrap gap-x-8 gap-y-3">
        <Stat
          label={t("mechTalk")}
          value={`${Math.round(metrics.talk_ratio * 100)}%`}
          hint={t("mechTalkHint")}
        />
        <Stat
          label={t("mechLongestMono")}
          value={formatClock(metrics.longest_monologue_seconds?.rep)}
          hint={t("mechLongestMonoHint")}
        />
        {metrics.patience?.mean_seconds != null && (
          <Stat
            label={t("mechPatience")}
            value={`x̄${Number(metrics.patience.mean_seconds).toFixed(1)}s`}
            hint={t("mechPatienceHint")}
          />
        )}
        <Stat
          label={t("mechQuestions")}
          value={`${metrics.question_count_rep}/${metrics.question_count_prospect}`}
          hint={t("mechQuestionsHint")}
        />
        <Stat
          label={t("mechInterrupts")}
          value={String(metrics.interruption_count)}
          hint={t("mechInterruptsHint")}
        />
        <Stat
          label={t("mechFiller")}
          value={String(metrics.filler_word_count?.rep ?? 0)}
          hint={t("mechFillerHint")}
        />
      </div>
      {showPerSpeaker && (
        <div className="mt-3 border-t border-line pt-3">
          <button
            type="button"
            aria-expanded={perSpeakerOpen}
            onClick={() => setPerSpeakerOpen((v) => !v)}
            className="text-xs text-bronze-deep underline-offset-2 hover:underline"
          >
            {t("perSpeaker")}
          </button>
          {perSpeakerOpen && (
            <div className="mt-2 space-y-1 font-mono text-xs text-ink-soft">
              {Object.entries(perAttendee).map(([speaker, stats]) => (
                <div key={speaker}>
                  <span className="text-ink">{speaker}</span>{" "}
                  {Object.entries(stats)
                    .filter(([, v]) => typeof v === "number")
                    .map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`)
                    .join(" · ")}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
