// Single source of truth for the workspace consent copy + its version.
//
// NUM-1455 (CTO follow-up to NUM-1451): the onboarding wizard and the
// post-login AttestationModal previously each carried their own inline copy
// of this text with a "keep in sync" comment. They drifted — onboarding was
// bumped to consent.v2.2026-08-12 with the recorder-responsibility clause
// while the modal still showed the v1 copy. That drift is exactly the
// bus-factor / audit hazard this module removes: both surfaces now import
// from here, so the displayed copy and the recorded version can never fall
// out of lockstep by construction.
//
// LOCKSTEP CONTRACT: CONSENT_TEXT_VERSION below must equal the backend
// `CONSENT_COPY_VERSION` in cc-intelligence/backend/app/api/consent.py. The
// backend value is what /me returns as `consentRequiredCopyVersion`; the
// frontend records the version of the copy it actually rendered. Bump both
// together whenever CONSENT_TEXT_DE / CONSENT_TEXT_EN change.
//
// The trailing "Recording responsibility" / "Verantwortung für Aufzeichnungen"
// paragraph is the NUM-1451 one-time recorder-responsibility clause (accepted
// once at onboarding, never re-shown per meeting — NUM-1449 revised ruling).
// Its wording is INTERIM, pending Ron's external-counsel review (NUM-1449
// Ruling 4); that review does not block the build.

export const CONSENT_TEXT_VERSION = "consent.v2.2026-08-12";

export const CONSENT_TEXT_DE = `Ich bestätige, dass ich die Nutzungsbedingungen und Datenschutzhinweise von Numi gelesen und verstanden habe. Ich willige ein, dass Numi im Rahmen der geschäftlichen Nutzung Anrufaufzeichnungen meines Teams erhebt, speichert und auswertet, um Coaching-Feedback und Leistungsanalysen bereitzustellen.

Die Verarbeitung erfolgt auf Grundlage von Art. 6 Abs. 1 lit. b und f DSGVO sowie § 98 TKG. Die Daten werden ausschließlich für die vertraglich vereinbarten Zwecke verarbeitet und ohne entsprechende Rechtsgrundlage nicht an Dritte weitergegeben. Ich nehme zur Kenntnis, dass ich meine Einwilligung jederzeit mit Wirkung für die Zukunft widerrufen kann.

Verantwortung für Aufzeichnungen: Wenn ich mit Numi ein Meeting aufzeichne, bestätige ich, dass ich die aufzeichnende Person bin, dass ich dafür verantwortlich bin, alle Teilnehmenden über die Aufzeichnung zu informieren, und dass ich zur Aufzeichnung berechtigt bin. Numi zeichnet auf meinem eigenen Gerät auf und tritt dem Gespräch nicht als sichtbarer Teilnehmer bei.`;

export const CONSENT_TEXT_EN = `I confirm that I have read and understood Numi's Terms of Service and Privacy Policy. I consent to Numi collecting, storing, and analyzing call recordings from my team in the context of our business operations to provide coaching feedback and performance analytics.

Processing is based on Art. 6(1)(b) and (f) GDPR and § 98 TKG. Data will be processed exclusively for the purposes defined in our agreement and will not be shared with third parties without a legal basis. I acknowledge that I may withdraw my consent at any time with effect for the future.

Recording responsibility: When I use Numi to record a meeting, I confirm that I am the recorder, that I am responsible for informing every participant that the meeting is being recorded, and that I have the right to record it. Numi records on my own device and does not join the call as a visible participant.`;
