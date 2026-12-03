// V3 call report wire types (NUM-855). Field names are verbatim from the
// backend read API (NUM-862, D1–D7): app/api/calls.py, event_extraction.py,
// rater.py, critic.py, ledger.py, metrics.py, services/triage.py. Every
// field that can be absent on pre-migration rows is optional here; the UI
// rule is omit-when-absent, never placeholder.

export interface FlatEvent {
  type: string;
  event_id: string;
  timestamp_seconds: number;
  verbatim_quote: string;
  speaker?: string;
  // type-specific extras (objection.resolved, question_type, …) ride along
  [key: string]: unknown;
}

export interface EventTimeline {
  version: number;
  events_by_type: Record<string, unknown>;
  flat: FlatEvent[];
}

// Rater enum is yes | no | partial | "n/a" | not_assessable (NUM-850).
export type Assessment = "yes" | "no" | "partial" | "n/a" | "not_assessable";

export interface RubricItem {
  id: string;
  description: string;
  dimension: string;
  weight: number;
}

export interface RubricAssessment {
  item_id: string;
  assessment: Assessment;
  original_assessment: Assessment;
  cited_event_ids: string[];
  rationale: string;
  rubric_anchor?: string;
}

export interface Rubrics {
  version: number;
  template_id: string;
  call_type: string;
  items: RubricItem[];
  assessments: RubricAssessment[];
  scores: Record<string, number | null>;
  // Added by NUM-862; fall back to upper-cased template_id until present.
  pack_name?: string;
  pack_version?: number;
  // NUM-852 calibration envelope. The backend stores it inside the rubric
  // dict (rubrics["calibration"]) and calls.py passes rubrics through as
  // JSONB, so it rides here. Absent on pre-NUM-852 rows — omit-when-absent.
  calibration?: Calibration;
}

// NUM-852 calibration envelope. Pinned char-for-char to
// backend/app/services/coaching_v2/calibration.py:build_calibration — note
// the field names are `calibrating` / `overall_percentile`, NOT the spec's
// shorthand `is_calibrating` / `percentile`.
export interface Calibration {
  version: number;
  source: "team_corpus" | "eval_corpus";
  n_reference: number;
  calibrating: boolean;
  calibrating_message: string | null;
  overall_percentile: number | null; // 0–1 float on the wire
  percentile_label: string | null; // English bucket label; not surfaced in DE UI
  praise_budget_cap: number;
  praise_items_total: number;
  praise_items_surfaced: number;
  top_strengths: PraiseItem[];
  // NUM-941/942 name this for the per-dimension "unsicher" tag, but the
  // current serializer does not emit it. Optional + omit-when-absent so the
  // tag never fabricates doubt; pinned forward-compatibly for when it lands.
  uncertainty_labels?: string[];
}

export type CriticDisagreement =
  | "confirm"
  | "downgrade_to_partial"
  | "downgrade_to_no";

export interface CriticVerdict {
  item_id: string;
  disagreement: CriticDisagreement;
  counter_evidence: string;
  cited_event_ids: string[];
  from_assessment?: Assessment;
  to_assessment?: Assessment;
}

export interface CriticDeltas {
  version: number;
  model: string;
  verdicts: CriticVerdict[];
  stats: {
    items_reviewed: number;
    downgrade_count: number;
    downgrade_rate: number;
    overall_delta?: number;
    [key: string]: unknown;
  };
}

// NUM-850 score audit ledger — source of the audit-trail expander.
export interface LedgerEntry {
  item_id: string;
  dimension: string;
  rubric_anchor: string;
  weight: number;
  scored: boolean;
  points_earned: number | null;
  points_possible: number | null;
  final_assessment: Assessment;
  rater: {
    assessment: Assessment;
    original_assessment: Assessment;
    cited_event_ids: string[];
    rationale: string;
    mechanical_intervention: string | null;
  };
  critic: {
    verdict: CriticDisagreement;
    from_assessment: Assessment;
    to_assessment: Assessment;
    counter_evidence: string;
    cited_event_ids: string[];
  } | null;
}

export interface ScoreAuditLedger {
  version: number;
  template_id: string;
  call_type: string;
  entries: LedgerEntry[];
  scores: Record<string, unknown>;
  telemetry: Record<string, unknown>;
}

export interface TrustGates {
  classified_call_type: string | null;
  call_type_confidence: number | null;
  scorability_verdict: "scorable" | "cannot_assess";
  scorability_reason: string | null;
  // NUM-862 (D6): persisted at analysis time; key absent pre-migration.
  metadata?: {
    language_detected?: string;
    asr_mean_confidence?: number;
    speaker_count?: number;
    prospect_talk_seconds?: number;
    all_speakers_same_company?: boolean;
    [key: string]: unknown;
  };
}

export interface ScoreContext {
  bins: { lo: number; hi: number; count: number }[];
  percentile: number | null; // 0–1 float on the wire
  percentile_label: string | null;
  n: number;
  source: "team_corpus" | "eval_corpus";
  calibrating: boolean;
  calibrating_message: string | null;
}

// NUM-854 synthesis payload (D4). Omit-when-absent until synthesis ships.
export interface CoachingPoint {
  title: string;
  cited_event_ids: string[];
  what_you_said_event_id: string | null;
  should_have_said_text: string;
  drill: string;
  expected_delta?: string;
}

// NUM-941 Direction C synthesis payload (D4). Pinned char-for-char to
// backend/app/services/coaching_v2/synthesis.py:build_synthesis. Present
// only when v3 synthesis ran; omit-when-absent, every field optional at
// the call-detail boundary.

// _resolve_moment() — the quoted transcript moment for a citation.
export interface SynthesisCitation {
  event_id: string;
  timestamp_seconds: number | null;
  speaker: string | null;
  verbatim_quote: string | null;
}

// _build_replay() — the actual moment (evidence) plus a strong rep's line
// (model suggestion). is_evidence is always false so the UI can never
// present suggested_line as a transcript quote.
export interface ShouldHaveSaid {
  type: string; // "model_suggestion"
  is_evidence: boolean; // always false
  moment: SynthesisCitation | null;
  suggested_line: string;
  note: string;
}

// A ranked candidate. ranked_findings[] are raw candidates; priority_point
// is the top-ranked one with citation + should_have_said attached.
export interface SynthesisFinding {
  source: string; // derived_detection | timeline_signal | rubric_item
  key: string;
  severity: string; // critical | high | medium
  rubric_anchor: string;
  summary: string;
  coaching_text: string;
  cited_event_ids: string[];
  timestamp_seconds: number | null;
  leverage: number;
}

export interface SynthesisPriorityPoint extends SynthesisFinding {
  citation: SynthesisCitation | null;
  should_have_said: ShouldHaveSaid;
}

// build_baselines() — BetrVG-aware, aggregates only, deltas only.
export interface SynthesisBaselineRef {
  score: number | null;
  delta: number | null;
  n_own?: number;
  n_team?: number;
}

export interface SynthesisBaselines {
  own_best: SynthesisBaselineRef;
  team_median: SynthesisBaselineRef;
  aggregates_only: boolean;
}

// calibration.top_strengths entries, capped at praise.budget_cap.
export interface PraiseItem {
  description: string;
  cited_event_ids: string[];
  rationale: string;
}

export interface SynthesisPraise {
  budget_cap: number;
  total_justified: number;
  surfaced: PraiseItem[];
}

export interface Synthesis {
  version: number;
  priority_point: SynthesisPriorityPoint | null;
  ranked_findings: SynthesisFinding[];
  praise: SynthesisPraise;
  baselines: SynthesisBaselines | null;
}

// NUM-858 happy-ears delta (C9). Pinned to
// backend/app/services/coaching_v2/crm_delta.py:compute_happy_ears_delta.
export interface HappyEarsDiscrepancy {
  field: string;
  crm_claim: string;
  transcript_quote: string;
  event_id: string;
  event_type: string;
  discrepancy_type: "contradiction" | "qualification" | "stale";
  severity: "high" | "medium" | "low";
}

export interface HappyEarsDelta {
  version: number;
  deal_id: string;
  discrepancies: HappyEarsDiscrepancy[];
  consistent_fields: string[];
  skipped_fields: string[];
}

export interface V3Metrics {
  talk_ratio: number;
  longest_monologue_seconds: { rep: number; prospect: number };
  patience: { mean_seconds?: number; [key: string]: unknown };
  question_count_rep: number;
  question_count_prospect: number;
  interruption_count: number;
  filler_word_count: { rep: number; prospect: number };
  per_attendee?: Record<string, Record<string, unknown>>;
  [key: string]: unknown;
}

export interface ReportTranscriptSegment {
  speaker?: string;
  text: string;
  start?: number;
  end?: number;
  // exp(avg_logprob), 4dp; absent on pre-NUM-845 rows — omit marks when
  // missing, never treat absence as low confidence.
  asr_confidence?: number;
}

export const LOW_ASR_THRESHOLD = 0.6;

export function formatClock(seconds: number | null | undefined): string {
  if (seconds == null || !isFinite(seconds)) return "—";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function finalAssessment(
  a: RubricAssessment,
  critic: CriticVerdict | undefined
): Assessment {
  if (critic && critic.disagreement !== "confirm" && critic.to_assessment) {
    return critic.to_assessment;
  }
  return a.assessment;
}
