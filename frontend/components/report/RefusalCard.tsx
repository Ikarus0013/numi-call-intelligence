"use client";

// RefusalCard (NUM-853 §4): refusal is a product feature, not an error.
// Calm, precise, complete — what we measured, why we will not judge, what
// to do next. No red, no warning icon, no score anywhere. Measured facts
// come from trust_gates.metadata persisted at gate time (D6); facts that
// do not exist are omitted, never synthesized.

import { useTranslations } from "next-intl";
import { ReclassifyControl } from "./TrustStrip";
import { formatClock, type TrustGates } from "./types";

const KNOWN_REASONS = new Set([
  "no_show",
  "voicemail",
  "internal_call",
  "call_too_short",
  "low_asr_confidence",
  "wrong_language",
]);

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <span className="font-mono text-xs uppercase text-ink-soft">
      {label} {value}
    </span>
  );
}

export function RefusalCard({
  trustGates,
  callType,
  durationSeconds,
  transcriptLanguage,
  transcriptAsrMeanConfidence,
  hasTranscript,
  reclassifySaving,
  onReclassify,
  onViewTranscript,
}: {
  trustGates: TrustGates;
  callType: string | null;
  durationSeconds: number | null;
  transcriptLanguage: string | null;
  transcriptAsrMeanConfidence: number | null;
  hasTranscript: boolean;
  reclassifySaving: boolean;
  onReclassify: (t: string) => void;
  onViewTranscript: () => void;
}) {
  const t = useTranslations("report");
  const reason =
    trustGates.scorability_reason && KNOWN_REASONS.has(trustGates.scorability_reason)
      ? trustGates.scorability_reason
      : "no_show";
  const meta = trustGates.metadata;

  const language = meta?.language_detected ?? transcriptLanguage;
  const asr = meta?.asr_mean_confidence ?? transcriptAsrMeanConfidence;
  const prospectTalk = meta?.prospect_talk_seconds;
  const speakers = meta?.speaker_count;

  const why = t(`refusalWhy_${reason}` as never, {
    prospectTalk: formatClock(prospectTalk ?? null),
    duration: formatClock(durationSeconds),
    asr: asr != null ? asr.toFixed(2) : "—",
    language: language ?? "—",
  } as never);

  // Per-reason measured-fact rows (§4 table). Only facts that exist render.
  const facts: { label: string; value: string }[] = [];
  const durationFact =
    durationSeconds != null
      ? { label: t("factDuration"), value: formatClock(durationSeconds) }
      : null;
  const asrFact = asr != null ? { label: "ASR", value: asr.toFixed(2) } : null;
  const langFact = language
    ? { label: "", value: language.toUpperCase() }
    : null;
  const prospectTalkFact =
    prospectTalk != null
      ? { label: t("factProspectTalk"), value: formatClock(prospectTalk) }
      : null;

  if (reason === "no_show") {
    for (const f of [durationFact, prospectTalkFact, asrFact, langFact])
      if (f) facts.push(f);
  } else if (reason === "voicemail") {
    for (const f of [durationFact, langFact]) if (f) facts.push(f);
  } else if (reason === "internal_call") {
    if (durationFact) facts.push(durationFact);
    if (speakers != null)
      facts.push({ label: String(speakers), value: t("speakersFact").toUpperCase() });
    if (meta?.all_speakers_same_company)
      facts.push({ label: "", value: t("internalFact") });
  } else if (reason === "call_too_short") {
    for (const f of [durationFact, prospectTalkFact]) if (f) facts.push(f);
  } else if (reason === "low_asr_confidence") {
    for (const f of [asrFact, langFact, durationFact]) if (f) facts.push(f);
  } else {
    for (const f of [langFact, durationFact]) if (f) facts.push(f);
  }

  return (
    <div className="flex justify-center pt-[8vh]">
      <section
        data-testid="refusal-card"
        className="w-full max-w-[560px] rounded-lg border border-line border-t-[3px] border-t-bronze bg-white p-6"
      >
        <div className="mb-4 text-xs font-semibold uppercase tracking-wider text-bronze">
          {t("notScored")}
        </div>
        <p className="mb-5 text-sm leading-relaxed text-ink">
          {t("refusalStanding")}
        </p>

        <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-ink-faint">
          {t("refusalWhy")}
        </div>
        <p className="mb-5 text-sm leading-relaxed text-ink">{why}</p>

        {facts.length > 0 && (
          <>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-ink-faint">
              {t("refusalMeasured")}
            </div>
            <div className="mb-5 flex flex-wrap items-baseline gap-x-2 gap-y-1">
              {facts.map((f, i) => (
                <span key={i} className="inline-flex items-baseline gap-2">
                  {i > 0 && <span className="text-ink-faint">·</span>}
                  <Fact label={f.label} value={f.value} />
                </span>
              ))}
            </div>
          </>
        )}

        <div className="mb-1 text-xs font-semibold uppercase tracking-wider text-ink-faint">
          {t("refusalMeans")}
        </div>
        <p className="mb-6 text-sm leading-relaxed text-ink">
          {t("refusalMeansBody")}
          {reason === "low_asr_confidence" && ` ${t("refusalMeansLowAsr")}`}
        </p>

        <div className="flex flex-wrap items-start gap-4">
          <div className="flex flex-col gap-1">
            <ReclassifyControl
              callType={callType}
              saving={reclassifySaving}
              onReclassify={onReclassify}
              helper={t("reclassifyHelperRefused")}
            />
          </div>
          {hasTranscript && (
            <button
              type="button"
              onClick={onViewTranscript}
              className="text-xs text-bronze-deep underline-offset-2 hover:underline"
            >
              {t("viewTranscript")}
            </button>
          )}
        </div>
      </section>
    </div>
  );
}
