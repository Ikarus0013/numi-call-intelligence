// NUM-1451 (child of NUM-1449): silent local-capture disclosure aid.
//
// The original spec here mandated a blocking per-capture operator attestation.
// The revised NUM-1449 ruling (2026-08-12) WITHDREW that: silent capture no
// longer shows a per-meeting consent popup. Responsibility for informing
// participants is accepted ONCE at onboarding (see the workspace consent step),
// never re-shown per meeting. The mandated ATTESTATION_COPY / versioned
// per-capture attestation record are therefore retired.
//
// What remains is the optional disclosure snippet below, surfaced off-by-default
// by DisclosureHelper (Ruling 3): announcing the recording stays the easy path
// but is never forced.

/**
 * Ruling 3 disclosure aid: make active disclosure the path of least resistance.
 * A one-line snippet the operator can drop into the calendar invite or say at
 * the top of the call. Kept short enough to paste without editing.
 */
export const DISCLOSURE_SNIPPET =
  "Heads up: I'll be recording this meeting with Numi so I can capture notes and action items. Let me know if you'd prefer I don't.";
