"use client";

/**
 * AttestationModal — NUM-779
 *
 * Full-screen blocking surface shown when a returning user lands in
 * (app) but their active workspace has not yet attested consent.
 * Replaces the prior behaviour where every /api/* call 403d and the
 * page rendered empty chrome (NUM-772 shipped the backend gate;
 * NUM-779 wires the frontend surface).
 *
 * Submits the same versioned copy the onboarding wizard uses, against
 * POST /api/workspaces/{workspace_id}/consent (body shape per backend
 * `app.api.consent.AttestConsentRequest`: `copyVersion` + `locale`).
 */

import { useState } from "react";
import { useLocale } from "next-intl";

import { useAuth } from "@/app/context/AuthContext";
import { capture } from "@/app/lib/posthog";
import {
  CONSENT_TEXT_VERSION,
  CONSENT_TEXT_DE,
  CONSENT_TEXT_EN,
} from "@/components/consent/consentCopy";

// Legal copy + version come from the single source of truth shared with the
// onboarding wizard (components/consent/consentCopy.ts). NUM-1455 brought this
// recovery surface back into lockstep: it now shows the same v2 copy (including
// the one-time recorder-responsibility clause) and records the version of the
// copy it actually rendered, so we can never persist a version string the
// operator did not see. Recording wording is INTERIM pending counsel review
// (NUM-1449 Ruling 4); that review does not block the build.

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

export function AttestationModal() {
  const { currentUser, authFetch, refetchMe } = useAuth();
  const sessionLocale = useLocale();
  const [lang, setLang] = useState<"de" | "en">(
    sessionLocale === "en" ? "en" : "de",
  );
  const [checked, setChecked] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isDE = lang === "de";
  const consentText = isDE ? CONSENT_TEXT_DE : CONSENT_TEXT_EN;

  // Record the version of the copy actually rendered here (the shared
  // CONSENT_TEXT_VERSION), not the backend echo — the operator must never be
  // logged against a version string they did not see. The backend
  // consentRequiredCopyVersion from /me is expected to match by the lockstep
  // contract in consentCopy.ts; warn if it has drifted so we catch a
  // frontend/backend version skew in the field.
  const copyVersion = CONSENT_TEXT_VERSION;
  const backendVersion = currentUser?.consentRequiredCopyVersion ?? null;
  if (
    backendVersion &&
    backendVersion !== copyVersion &&
    typeof console !== "undefined"
  ) {
    console.warn(
      "[AttestationModal] consentRequiredCopyVersion (" +
        backendVersion +
        ") differs from rendered copy version (" +
        copyVersion +
        "); recording the rendered version.",
    );
  }

  async function onSubmit() {
    if (!currentUser || !checked || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const res = await authFetch(
        `${API}/api/workspaces/${currentUser.workspace_id}/consent`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            copyVersion,
            locale: lang,
          }),
        },
      );
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as {
          detail?: string;
        };
        setError(
          body.detail ??
            (isDE
              ? "Senden fehlgeschlagen. Bitte erneut versuchen."
              : "Submission failed. Please try again."),
        );
        return;
      }
      capture("consent_attested", { surface: "post_login_modal" });
      // Refetch /me AFTER the POST has committed so consentAttested
      // flips to true and the layout gate auto-hides without flicker.
      await refetchMe();
    } catch {
      setError(
        isDE
          ? "Netzwerkfehler. Bitte erneut versuchen."
          : "Network error. Please try again.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  const title = isDE
    ? "Bestätigung erforderlich"
    : "Confirmation required";
  const subtitle = isDE
    ? "Bevor du auf das Dashboard zugreifst, bestätige bitte die Datenverarbeitung."
    : "Before you can access the dashboard, please confirm data processing.";
  const checkLabel = isDE
    ? "Ich habe die Hinweise gelesen und stimme der Verarbeitung zu."
    : "I have read the notice and consent to processing.";
  const submitLabel = isDE
    ? submitting
      ? "Wird gesendet…"
      : "Bestätigen"
    : submitting
      ? "Submitting…"
      : "Confirm";
  const toggleLabel = isDE ? "Show English" : "Auf Deutsch anzeigen";

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="consent-attestation-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
    >
      <div className="w-full max-w-xl rounded-2xl bg-[#fafaf8] p-8 shadow-2xl">
        <h2
          id="consent-attestation-title"
          className="mb-1 text-2xl font-semibold text-[#1b1814]"
        >
          {title}
        </h2>
        <p className="mb-6 text-sm text-[#6b6358]">{subtitle}</p>

        <div className="mb-2 max-h-56 overflow-y-auto whitespace-pre-wrap rounded-lg border border-[#e8e2d6] bg-white p-4 text-sm leading-relaxed text-[#1b1814]">
          {consentText}
        </div>

        <div className="mb-5 flex items-center justify-between">
          <button
            type="button"
            onClick={() => setLang(isDE ? "en" : "de")}
            className="text-xs text-[#b07540] hover:text-[#8e5d31]"
          >
            {toggleLabel}
          </button>
          <div className="flex items-center gap-3">
            <a
              href={
                isDE
                  ? "https://www.numigtm.com/legal/terms-de"
                  : "https://www.numigtm.com/legal/terms"
              }
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-[#b07540] underline hover:text-[#8e5d31]"
            >
              {isDE ? "AGB" : "Terms of Service"}
            </a>
            <a
              href={
                isDE
                  ? "https://www.numigtm.com/legal/privacy-de"
                  : "https://www.numigtm.com/legal/privacy"
              }
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-[#b07540] underline hover:text-[#8e5d31]"
            >
              {isDE ? "Vollständige Datenschutzerklärung" : "Full Privacy Policy"}
            </a>
          </div>
        </div>

        <label className="mb-6 flex cursor-pointer items-start gap-3">
          <input
            type="checkbox"
            checked={checked}
            onChange={(e) => setChecked(e.target.checked)}
            disabled={submitting}
            className="mt-0.5 h-4 w-4 rounded border-[#e8e2d6] text-[#b07540] focus:ring-[#b07540]"
          />
          <span className="text-sm text-[#1b1814]">{checkLabel}</span>
        </label>

        {error && (
          <div
            role="alert"
            className="mb-4 rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-800"
          >
            {error}
          </div>
        )}

        <button
          type="button"
          onClick={onSubmit}
          disabled={!checked || submitting}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {submitLabel}
        </button>

        <p className="mt-4 text-center text-xs text-[#a09488]">
          {isDE ? "Fassung" : "Version"} {copyVersion}
        </p>
      </div>
    </div>
  );
}
