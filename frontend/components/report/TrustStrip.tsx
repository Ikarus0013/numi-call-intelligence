"use client";

// TrustStrip (NUM-944 / Direction C, redlines NUM-942 §1): three honesty
// chips read straight from trust_gates — Bewertbarkeit · Klassifizierter
// Typ · Transkriptqualität. trust_gates.metadata is absent on pre-NUM-862
// calls, so ASR falls back to the transcript-level value; confidence/ASR
// null -> omit, never fabricate ("100%" / "hoch"). Reclassify is
// relabel-only (D7): it PATCHes call_type and never re-analyzes; kept as a
// trailing affordance when the logged type disagrees with the classifier.

import { useState } from "react";
import { useTranslations } from "next-intl";
import type { TrustGates } from "./types";

// hoch >=0.85 / mittel 0.6-0.85 / niedrig <0.6 (NUM-942 §1).
function asrQuality(asr: number): "high" | "mid" | "low" {
  if (asr >= 0.85) return "high";
  if (asr >= 0.6) return "mid";
  return "low";
}

const KNOWN_CALL_TYPES = new Set([
  "cold_call",
  "discovery",
  "demo",
  "follow_up",
  "closing",
  "other",
]);

const RECLASSIFY_TARGETS = [
  "cold_call",
  "discovery",
  "demo",
  "follow_up",
  "closing",
  "other",
] as const;

export function ReclassifyControl({
  callType,
  saving,
  onReclassify,
  helper,
}: {
  callType: string | null;
  saving: boolean;
  onReclassify: (t: string) => void;
  helper: string;
}) {
  const t = useTranslations("report");
  const tCallTypes = useTranslations("callTypes");
  const [open, setOpen] = useState(false);

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="text-xs text-bronze-deep underline-offset-2 hover:underline"
      >
        {t("reclassify")}
      </button>
    );
  }
  return (
    <span className="inline-flex flex-col gap-1">
      <select
        autoFocus
        value={callType ?? ""}
        disabled={saving}
        onChange={(e) => {
          if (e.target.value) onReclassify(e.target.value);
          setOpen(false);
        }}
        onBlur={() => setOpen(false)}
        className="rounded border border-line bg-white px-1.5 py-0.5 font-mono text-xs text-ink focus:outline-none focus:ring-1 focus:ring-bronze disabled:opacity-50"
      >
        <option value="" disabled>
          {t("reclassify")}
        </option>
        {RECLASSIFY_TARGETS.map((v) => (
          <option key={v} value={v}>
            {tCallTypes(v)}
          </option>
        ))}
      </select>
      <span className="max-w-[220px] text-xs leading-snug text-ink-faint">
        {helper}
      </span>
    </span>
  );
}

// One honesty chip. `ico` is the status-dot colour class; `tone` styles the
// whole chip for the scorability good/bad case (everything else stays on the
// neutral surface and only varies the dot).
function TrustChip({
  label,
  ico,
  tone,
  testid,
  children,
}: {
  label: string;
  ico: string;
  tone?: "good" | "bad";
  testid?: string;
  children: React.ReactNode;
}) {
  const toneClass =
    tone === "good"
      ? "bg-[#EEF2E9] border-[#DDE6D4]"
      : tone === "bad"
        ? "bg-[#F7E9E6] border-[#ECCFC9]"
        : "bg-surface border-line";
  return (
    <span
      data-testid={testid}
      className={`inline-flex items-center gap-[7px] rounded-lg border px-3 py-[7px] text-xs text-ink-soft ${toneClass}`}
    >
      <span
        aria-hidden="true"
        className={`h-[9px] w-[9px] shrink-0 rounded-full ${ico}`}
      />
      <span>
        <span className="text-[10px] uppercase tracking-[0.06em] text-ink-faint">
          {label}
        </span>{" "}
        <b className="font-semibold text-ink">{children}</b>
      </span>
    </span>
  );
}

export function TrustStrip({
  trustGates,
  callType,
  transcriptLanguage,
  transcriptAsrMeanConfidence,
  reclassifySaving,
  onReclassify,
}: {
  trustGates: TrustGates;
  callType: string | null;
  transcriptLanguage: string | null;
  // language no longer surfaced here (moved to the call header in Direction
  // C); kept in the signature so the composition root needs no change.
  transcriptAsrMeanConfidence: number | null;
  reclassifySaving: boolean;
  onReclassify: (t: string) => void;
}) {
  void transcriptLanguage;
  const t = useTranslations("report");
  const tCallTypes = useTranslations("callTypes");
  const meta = trustGates.metadata;

  const asr = meta?.asr_mean_confidence ?? transcriptAsrMeanConfidence;
  const scorable = trustGates.scorability_verdict === "scorable";
  const classified = trustGates.classified_call_type;
  const confidence = trustGates.call_type_confidence;
  const quality = asr != null ? asrQuality(asr) : null;

  // German display name for the classified type, falling back to a humanised
  // raw value if the classifier ever emits a key we do not translate.
  const classifiedLabel =
    classified == null
      ? null
      : KNOWN_CALL_TYPES.has(classified)
        ? tCallTypes(classified as never)
        : classified.replace(/_/g, " ");

  const mismatch =
    callType != null && classified != null && callType !== classified;

  return (
    <div
      data-testid="trust-strip"
      className="flex flex-wrap items-center gap-2"
    >
      <TrustChip
        label={t("trustScorabilityLabel")}
        tone={scorable ? "good" : "bad"}
        ico={scorable ? "bg-verdict-yes" : "bg-verdict-no"}
        testid="trust-scorability"
      >
        {scorable ? t("trustScorabilityGood") : t("trustScorabilityBad")}
      </TrustChip>

      {classifiedLabel && (
        <TrustChip
          label={t("trustTypeLabel")}
          ico="bg-bronze"
          testid="trust-type"
        >
          {classifiedLabel}
          {confidence != null &&
            ` · ${t("trustConfidence", { pct: Math.round(confidence * 100) })}`}
        </TrustChip>
      )}

      {quality && asr != null && (
        <TrustChip
          label={t("trustQualityLabel")}
          ico={
            quality === "high"
              ? "bg-bronze"
              : quality === "mid"
                ? "bg-verdict-partial"
                : "bg-verdict-no"
          }
          testid="trust-asr"
        >
          {t(
            quality === "high"
              ? "trustQualityHigh"
              : quality === "mid"
                ? "trustQualityMid"
                : "trustQualityLow"
          )}{" "}
          · ASR {asr.toFixed(2)}
        </TrustChip>
      )}

      {mismatch && (
        <ReclassifyControl
          callType={callType}
          saving={reclassifySaving}
          onReclassify={onReclassify}
          helper={t("reclassifyHelperScored")}
        />
      )}
    </div>
  );
}
