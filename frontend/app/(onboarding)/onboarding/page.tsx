"use client";

import { Suspense, useEffect, useMemo, useState, useCallback, useRef } from "react";
import { useRouter } from "next/navigation";
import { useTranslations, useLocale } from "next-intl";
import Markdown from "markdown-to-jsx";
import { useAuth } from "@/app/context/AuthContext";
import { capture } from "@/app/lib/posthog";
import {
  CONSENT_TEXT_VERSION,
  CONSENT_TEXT_DE,
  CONSENT_TEXT_EN,
} from "@/components/consent/consentCopy";

const STEP_NAMES: Record<number | "done", string> = {
  1: "workspace_name",
  2: "consent",
  3: "avv",
  4: "invites",
  5: "call_source",
  6: "rubric",
  done: "done",
};

const API = process.env.NEXT_PUBLIC_API_URL ?? "";
// Consent copy + version now live in a single source of truth
// (components/consent/consentCopy.ts) shared with AttestationModal — see
// NUM-1455. The recorder-responsibility clause wording is INTERIM pending
// Ron's external-counsel review (NUM-1449 Ruling 4); it does not block the
// build. The backend stores whatever version this POSTs into the
// consent_attestations ledger.

// O4 (NUM-1331): the /onboarding/avv document GET can fail transiently while
// /onboarding/avv/sign is still healthy, dead-ending onboarding. Bundle the
// current AVV version so the wizard can still capture a real, versioned
// signature — pointing the user at the canonical public DPA to read — rather
// than a hard stop. This constant MUST track backend app/legal/avv.py:AVV_VERSION;
// a drift makes /onboarding/avv/sign return 409, which we surface as "reload".
const AVV_FALLBACK_VERSION = "avv.v1.2026-06-01";
const AVV_DPA_URL = "https://www.numigtm.com/legal/dpa";

// O1 (NUM-1331): persist wizard progress so a mid-flow refresh resumes where the
// user left off instead of resetting to Step 1 and losing the workspace session
// (which otherwise lives only in a ref, so re-submitting would re-POST
// /onboarding/workspace for an existing workspace). sessionStorage — not
// localStorage — keeps the blob tab-scoped and auto-cleared on tab close,
// matching how onboarding_token is already handled here, and never leaks the
// workspace tokens across tabs. Cleared on complete / expiry.
const PROGRESS_KEY = "numi_onboarding_progress";

type Step = 1 | 2 | 3 | 4 | 5 | 6 | "done";

type OnboardingProgress = {
  v: 1;
  step: Step;
  workspaceName: string;
  consentLang: "de" | "en";
  avvLang: "de" | "en";
  callSourceChoice: string | null;
  selectedRubricId: string | null;
  productMode: "sales" | "meeting" | null;
  workspaceCreated: boolean;
  session: { access: string; refresh: string } | null;
};

function loadProgress(): OnboardingProgress | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = sessionStorage.getItem(PROGRESS_KEY);
    if (!raw) return null;
    const p = JSON.parse(raw) as OnboardingProgress;
    return p && p.v === 1 ? p : null;
  } catch {
    return null;
  }
}

function saveProgress(p: OnboardingProgress): void {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.setItem(PROGRESS_KEY, JSON.stringify(p));
  } catch {
    // sessionStorage full/blocked — resume is best-effort, never fatal.
  }
}

function clearProgress(): void {
  if (typeof window === "undefined") return;
  try {
    sessionStorage.removeItem(PROGRESS_KEY);
  } catch {
    // ignore
  }
}

type RubricItem = {
  id: string;
  description: string;
  dimension: string;
  weight: number;
};

type RubricTemplate = {
  id: string;
  motion: string;
  name: string;
  description: string;
  item_count: number;
  items?: RubricItem[];
};

const RUBRIC_SWATCH: Record<string, string> = {
  saas_outbound: "bg-[#b07540]",
  agency_discovery: "bg-green-600",
  recruiting_outbound: "bg-amber-600",
  generic_discovery: "bg-[#a09488]",
};

const RECOMMENDED_FALLBACK = "generic_discovery";

function topWeightedItems(items: RubricItem[] | undefined, n: number): RubricItem[] {
  if (!items || items.length === 0) return [];
  return [...items].sort((a, b) => b.weight - a.weight).slice(0, n);
}

function pickRecommendedId(
  templates: RubricTemplate[],
  workspaceName: string,
  callSource: string | null,
): string {
  const name = workspaceName.toLowerCase();
  const byId = (id: string) =>
    templates.find((t) => t.id === id)?.id ?? null;
  if (callSource === "hubspot_calls" && byId("saas_outbound"))
    return "saas_outbound";
  if (/agentur|agency/.test(name) && byId("agency_discovery"))
    return "agency_discovery";
  if (/recruit|hr|talent/.test(name) && byId("recruiting_outbound"))
    return "recruiting_outbound";
  if (/saas|software/.test(name) && byId("saas_outbound"))
    return "saas_outbound";
  return byId(RECOMMENDED_FALLBACK) ?? templates[0]?.id ?? RECOMMENDED_FALLBACK;
}

function slugify(name: string): string {
  return (
    name
      .toLowerCase()
      .trim()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "workspace"
  );
}

function looksLikeEmail(s: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s.trim());
}

type InviteRow = { id: number; email: string; role: "rep" | "manager" };
let _nextId = 1;
const newRow = (): InviteRow => ({ id: _nextId++, email: "", role: "rep" });

// Consent copy (CONSENT_TEXT_DE / CONSENT_TEXT_EN) is imported from the shared
// source of truth at components/consent/consentCopy.ts (NUM-1455).

// ---------- Progress bar ----------

function ProgressBar({ step, total }: { step: number; total: number }) {
  return (
    <div className="mb-7" aria-label={`Step ${step} of ${total}`}>
      <div className="flex gap-1.5">
        {Array.from({ length: total }, (_, i) => (
          <div
            key={i}
            className={`h-[3px] flex-1 rounded-full transition-colors ${
              i + 1 <= step ? "bg-[#b07540]" : "bg-[#e8e2d6]"
            }`}
          />
        ))}
      </div>
      <p className="mt-2 text-right font-mono text-[11px] tracking-wider text-[#a09488]">
        {step} / {total}
      </p>
    </div>
  );
}

// ---------- Inline error with retry ----------

function InlineError({
  message,
  onRetry,
  retryLabel,
}: {
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}) {
  return (
    <div
      role="alert"
      className="flex items-start gap-2 p-3 rounded-md bg-red-50 border border-red-100 text-sm text-red-700 mb-4"
    >
      <span className="flex-1">{message}</span>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="font-medium underline shrink-0"
        >
          {retryLabel ?? "Retry"}
        </button>
      )}
    </div>
  );
}

// ---------- Step 1: Workspace name ----------

function Step1({
  workspaceName,
  slug,
  onChange,
  onContinue,
  t,
}: {
  workspaceName: string;
  slug: string;
  onChange: (v: string) => void;
  onContinue: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  const trimmed = workspaceName.trim();
  const valid = trimmed.length >= 2 && trimmed.length <= 60;

  return (
    <div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">
        {t("workspaceTitle")}
      </h1>
      <p className="text-sm text-[#6b6358] mb-8">{t("workspaceSubtitle")}</p>

      <div className="space-y-5">
        <div>
          <label
            className="block text-sm text-[#6b6358] mb-1.5"
            htmlFor="ws-name"
          >
            {t("workspaceLabel")}
          </label>
          <input
            id="ws-name"
            type="text"
            value={workspaceName}
            onChange={(e) => onChange(e.target.value)}
            maxLength={60}
            autoFocus
            autoComplete="organization"
            className="w-full bg-white border border-[#e8e2d6] text-[#1b1814] rounded-md px-3 py-2 text-sm placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
            placeholder={t("workspacePlaceholder")}
          />
          {slug && (
            <p className="text-xs text-[#a09488] mt-1.5 font-mono">
              {t("workspaceIdPreview", { slug })}
            </p>
          )}
        </div>

        <button
          onClick={onContinue}
          disabled={!valid}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {t("continue")}
        </button>
      </div>
    </div>
  );
}

// ---------- Step 2: Consent attestation ----------

function Step2({
  consentLang,
  onToggleLang,
  consentChecked,
  onCheck,
  onBack,
  onSubmit,
  submitting,
  error,
  onRetry,
  t,
}: {
  consentLang: "de" | "en";
  onToggleLang: () => void;
  consentChecked: boolean;
  onCheck: (v: boolean) => void;
  onBack: () => void;
  onSubmit: () => void;
  submitting: boolean;
  error: string | null;
  onRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  const isDE = consentLang === "de";
  const consentText = isDE ? CONSENT_TEXT_DE : CONSENT_TEXT_EN;
  const title = isDE ? t("consentTitleDE") : t("consentTitleEN");
  const subtitle = isDE ? t("consentSubtitleDE") : t("consentSubtitleEN");
  const checkLabel = isDE ? t("consentCheckDE") : t("consentCheckEN");
  const toggleLabel = isDE ? t("showEnglish") : t("showGerman");

  return (
    <div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">{title}</h1>
      <p className="text-sm text-[#6b6358] mb-6">{subtitle}</p>

      <div className="bg-white border border-[#e8e2d6] rounded-lg p-4 mb-2 max-h-56 overflow-y-auto text-sm text-[#1b1814] leading-relaxed whitespace-pre-wrap">
        {consentText}
      </div>

      <div className="flex items-center justify-between mb-5">
        <button
          type="button"
          onClick={onToggleLang}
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
            className="text-xs text-[#b07540] hover:text-[#8e5d31] underline"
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
            className="text-xs text-[#b07540] hover:text-[#8e5d31] underline"
          >
            {isDE ? "Vollständige Datenschutzerklärung" : "Full Privacy Policy"}
          </a>
        </div>
      </div>

      <label className="flex items-start gap-3 cursor-pointer mb-6">
        <input
          type="checkbox"
          checked={consentChecked}
          onChange={(e) => onCheck(e.target.checked)}
          className="mt-0.5 h-4 w-4 rounded border-[#e8e2d6] text-[#b07540] focus:ring-[#b07540]"
        />
        <span className="text-sm text-[#1b1814]">{checkLabel}</span>
      </label>

      {error && (
        <InlineError
          message={error}
          onRetry={onRetry}
          retryLabel={t("retry")}
        />
      )}

      <div className="flex gap-3">
        <button
          onClick={onBack}
          disabled={submitting}
          className="flex-1 border border-[#e8e2d6] bg-white hover:bg-[#fafaf8] text-[#1b1814] rounded-md px-3 py-2 text-sm font-medium transition-colors"
        >
          {t("back")}
        </button>
        <button
          onClick={onSubmit}
          disabled={!consentChecked || submitting}
          className="flex-1 rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {submitting ? t("creating") : t("continue")}
        </button>
      </div>

      <p className="text-xs text-[#e8e2d6] mt-4 text-center">
        {t("versionLabel", { version: CONSENT_TEXT_VERSION })}
      </p>
    </div>
  );
}

// ---------- Step 3: AVV signature ----------

const AVV_MARKDOWN_OPTIONS = {
  forceBlock: true,
  overrides: {
    h1: {
      props: {
        className:
          "mb-3 mt-0 text-base font-semibold tracking-tight text-[#1b1814]",
      },
    },
    h2: {
      props: {
        className:
          "mb-2 mt-4 text-sm font-semibold tracking-tight text-[#1b1814]",
      },
    },
    h3: {
      props: {
        className:
          "mb-1.5 mt-3 text-sm font-semibold tracking-tight text-[#1b1814]",
      },
    },
    h4: {
      props: {
        className:
          "mb-1 mt-2.5 text-[13px] font-semibold tracking-tight text-[#1b1814]",
      },
    },
    p: { props: { className: "mb-2.5 last:mb-0" } },
    strong: { props: { className: "font-semibold text-[#1b1814]" } },
    em: { props: { className: "italic" } },
    ul: { props: { className: "mb-2.5 list-disc space-y-1 pl-5" } },
    ol: { props: { className: "mb-2.5 list-decimal space-y-1 pl-5" } },
    li: { props: { className: "leading-relaxed" } },
    blockquote: {
      props: {
        className:
          "my-3 border-l-2 border-[#b07540] bg-[#fafaf8] px-3 py-2 text-[#6b6358]",
      },
    },
    hr: { props: { className: "my-4 border-t border-[#e8e2d6]" } },
    a: {
      props: {
        className: "text-[#b07540] underline hover:text-[#8e5d31]",
        target: "_blank",
        rel: "noopener noreferrer",
      },
    },
    code: {
      props: {
        className:
          "rounded bg-[#f3f0eb] px-1 py-0.5 font-mono text-[12px] text-[#1b1814]",
      },
    },
  },
};

function Step3AVV({
  lang,
  onToggleLang,
  body,
  loading,
  loadError,
  onLoadRetry,
  agreed,
  onAgreedChange,
  onBack,
  onSign,
  submitting,
  signError,
  onSignRetry,
  t,
}: {
  lang: "de" | "en";
  onToggleLang: () => void;
  body: string;
  loading: boolean;
  loadError: string | null;
  onLoadRetry: () => void;
  agreed: boolean;
  onAgreedChange: (v: boolean) => void;
  onBack: () => void;
  onSign: () => void;
  submitting: boolean;
  signError: string | null;
  onSignRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  const isDE = lang === "de";
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [scrolledToEnd, setScrolledToEnd] = useState(false);

  useEffect(() => {
    setScrolledToEnd(false);
  }, [lang]);

  // If the rendered AVV body fits without scroll on first paint, the user can
  // never satisfy the scroll-to-bottom gate. Detect that and treat it as read.
  useEffect(() => {
    if (loading || loadError) return;
    const el = scrollerRef.current;
    if (!el) return;
    if (el.scrollHeight <= el.clientHeight + 12) {
      setScrolledToEnd(true);
    }
  }, [body, loading, loadError]);

  function onScroll() {
    const el = scrollerRef.current;
    if (!el) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 12) {
      setScrolledToEnd(true);
    }
  }

  return (
    <div className="flex h-[calc(100dvh-12rem)] min-h-[26rem] flex-col">
      <h1 className="mb-1 shrink-0 text-2xl font-semibold text-[#1b1814]">
        {isDE ? t("avvTitleDE") : t("avvTitleEN")}
      </h1>
      <p className="mb-3 shrink-0 text-sm text-[#6b6358]">
        {isDE ? t("avvSubtitleDE") : t("avvSubtitleEN")}
      </p>

      <div className="mb-2 flex shrink-0 items-center justify-end">
        <button
          type="button"
          onClick={onToggleLang}
          className="text-xs text-[#b07540] hover:text-[#8e5d31]"
        >
          {isDE ? t("showEnglish") : t("showGerman")}
        </button>
      </div>

      {loading && (
        <div className="mb-3 flex flex-1 min-h-[12rem] items-center justify-center rounded-lg border border-[#e8e2d6] bg-white p-4 text-sm text-[#a09488]">
          <div className="h-5 w-5 animate-spin rounded-full border-2 border-[#b07540] border-t-transparent" />
        </div>
      )}

      {!loading && loadError && (
        <div className="mb-3 shrink-0 space-y-2.5">
          <InlineError
            message={loadError}
            onRetry={onLoadRetry}
            retryLabel={t("retry")}
          />
          {/* O4 (NUM-1331): degraded path — the doc GET failed but signing may
              still work. Let the user read the canonical DPA and confirm below
              rather than dead-end onboarding. */}
          <p className="text-xs text-[#6b6358]">
            {isDE ? t("avvLoadFallbackDE") : t("avvLoadFallbackEN")}
          </p>
          <a
            href={AVV_DPA_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-block text-xs text-[#b07540] underline hover:text-[#8e5d31]"
          >
            {isDE ? t("avvDpaLinkDE") : t("avvDpaLinkEN")}
          </a>
        </div>
      )}

      {!loading && !loadError && (
        <div
          ref={scrollerRef}
          onScroll={onScroll}
          data-testid="avv-scroller"
          className="mb-2 flex-1 min-h-[12rem] overflow-y-auto rounded-lg border border-[#e8e2d6] bg-white p-4 text-sm leading-relaxed text-[#1b1814] font-sans"
        >
          <Markdown options={AVV_MARKDOWN_OPTIONS}>{body || ""}</Markdown>
        </div>
      )}

      {!loading && !loadError && (
        <p className="mb-3 shrink-0 text-xs text-[#a09488]">
          {scrolledToEnd
            ? isDE
              ? t("avvScrolledDE")
              : t("avvScrolledEN")
            : isDE
              ? t("avvScrollHintDE")
              : t("avvScrollHintEN")}
        </p>
      )}

      <label className="mb-3 flex shrink-0 cursor-pointer items-start gap-3">
        <input
          type="checkbox"
          checked={agreed}
          // O4: in the degraded (loadError) path there is no doc to scroll, so
          // the scroll-to-read gate is bypassed and agreement gates on the box.
          disabled={loading || (!scrolledToEnd && !loadError)}
          onChange={(e) => onAgreedChange(e.target.checked)}
          className="mt-0.5 h-4 w-4 rounded border-[#e8e2d6] text-[#b07540] focus:ring-[#b07540] disabled:opacity-40"
        />
        <span className="text-sm text-[#1b1814]">
          {isDE ? t("avvOrgAuthorityDE") : t("avvOrgAuthorityEN")}
        </span>
      </label>

      {signError && (
        <div className="mb-1 shrink-0">
          <InlineError
            message={signError}
            onRetry={onSignRetry}
            retryLabel={t("retry")}
          />
        </div>
      )}

      <div className="flex shrink-0 gap-3">
        <button
          onClick={onBack}
          disabled={submitting}
          className="flex-1 rounded-md border border-[#e8e2d6] bg-white px-3 py-2 text-sm font-medium text-[#1b1814] transition-colors hover:bg-[#fafaf8]"
        >
          {t("back")}
        </button>
        <button
          onClick={onSign}
          disabled={!agreed || submitting || loading}
          className="flex-1 rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {submitting
            ? t("avvSigning")
            : isDE
              ? t("avvSignButtonDE")
              : t("avvSignButtonEN")}
        </button>
      </div>
    </div>
  );
}

// ---------- Step 4: Invite reps ----------

function Step3({
  rows,
  onRowsChange,
  onSubmit,
  submitting,
  error,
  onRetry,
  t,
}: {
  rows: InviteRow[];
  onRowsChange: (rows: InviteRow[]) => void;
  onSubmit: (rows: InviteRow[]) => void;
  submitting: boolean;
  error: string | null;
  onRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  function updateRow(id: number, field: keyof Omit<InviteRow, "id">, value: string) {
    onRowsChange(rows.map((r) => (r.id === id ? { ...r, [field]: value } : r)));
  }

  function addRow() {
    onRowsChange([...rows, newRow()]);
  }

  function removeRow(id: number) {
    const next = rows.filter((r) => r.id !== id);
    onRowsChange(next.length > 0 ? next : [newRow()]);
  }

  const hasValidEmail = rows.some((r) => looksLikeEmail(r.email));

  return (
    <div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">
        {t("inviteTitle")}
      </h1>
      <p className="text-sm text-[#6b6358] mb-8">{t("inviteSubtitle")}</p>

      <div className="space-y-2.5 mb-3">
        {rows.map((row) => (
          <div key={row.id} className="flex gap-2 items-center">
            <input
              type="email"
              value={row.email}
              onChange={(e) => updateRow(row.id, "email", e.target.value)}
              placeholder={t("invitePlaceholder")}
              autoComplete="off"
              className="flex-1 bg-white border border-[#e8e2d6] text-[#1b1814] rounded-md px-3 py-2 text-sm placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
            />
            <select
              value={row.role}
              onChange={(e) =>
                updateRow(row.id, "role", e.target.value as "rep" | "manager")
              }
              className="bg-white border border-[#e8e2d6] text-[#1b1814] rounded-md px-2.5 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-[#b07540]"
            >
              <option value="rep">{t("roleRep")}</option>
              <option value="manager">{t("roleManager")}</option>
            </select>
            {rows.length > 1 && (
              <button
                type="button"
                onClick={() => removeRow(row.id)}
                aria-label="Remove"
                className="p-1.5 text-[#a09488] hover:text-[#6b6358] transition-colors"
              >
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            )}
          </div>
        ))}
      </div>

      <button
        type="button"
        onClick={addRow}
        disabled={submitting}
        className="text-sm text-[#b07540] hover:text-[#8e5d31] mb-6 block transition-colors"
      >
        {t("addAnother")}
      </button>

      {error && (
        <InlineError
          message={error}
          onRetry={onRetry}
          retryLabel={t("retry")}
        />
      )}

      <div className="flex gap-3">
        <button
          onClick={() => onSubmit([])}
          disabled={submitting}
          className="flex-1 border border-[#e8e2d6] bg-white hover:bg-[#fafaf8] text-[#1b1814] rounded-md px-3 py-2 text-sm font-medium transition-colors"
        >
          {t("skipForNow")}
        </button>
        <button
          onClick={() => onSubmit(rows)}
          disabled={!hasValidEmail || submitting}
          className="flex-1 rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {submitting ? t("inviting") : t("sendInvites")}
        </button>
      </div>
    </div>
  );
}

// ---------- Step 5 (UI step): Call source + integration interest (NUM-816) ----------

// FROZEN analytics keys — demand ranking counts distinct workspaces per
// slug. Do not rename (NUM-815 research, NUM-816).
const INTEREST_CHIP_SLUGS = [
  "ms-teams",
  "zoom",
  "google-meet",
  "sipgate",
  "placetel",
  "aircall",
  "cloudtalk",
  "hubspot",
  "pipedrive",
  "gong",
  "local-files",
] as const;

const CHIP_LABELS: Record<string, string> = {
  "ms-teams": "Microsoft Teams",
  zoom: "Zoom",
  "google-meet": "Google Meet",
  sipgate: "sipgate",
  placetel: "Placetel",
  aircall: "Aircall",
  cloudtalk: "CloudTalk",
  hubspot: "HubSpot",
  pipedrive: "Pipedrive",
  gong: "Gong, tl;dv, Fireflies…",
};

function Step5CallSource({
  onManualUpload,
  onSkip,
  onInterestSubmit,
  onInterestDone,
  submitting,
  error,
  onRetry,
  t,
}: {
  onManualUpload: (tools: string[], otherText: string) => void;
  onSkip: () => void;
  onInterestSubmit: (tools: string[], otherText: string) => void;
  onInterestDone: (toolsCount: number) => void;
  submitting: boolean;
  error: string | null;
  onRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  const [selected, setSelected] = useState<string[]>([]);
  const [otherText, setOtherText] = useState("");
  const [phase, setPhase] = useState<"select" | "thanks">("select");

  const chipLabel = (slug: string): string =>
    slug === "local-files"
      ? t("chipLocalFiles")
      : slug === "other"
        ? otherText.trim() || t("chipOther")
        : (CHIP_LABELS[slug] ?? slug);

  // Stable grid order for the payload and the thank-you copy.
  const orderedSelection = [...INTEREST_CHIP_SLUGS, "other"].filter((s) =>
    selected.includes(s),
  );

  function toggle(slug: string) {
    setSelected((cur) =>
      cur.includes(slug) ? cur.filter((s) => s !== slug) : [...cur, slug],
    );
  }

  function humanList(slugs: string[]): string {
    const labels = slugs.map(chipLabel);
    if (labels.length === 1) return labels[0];
    return `${labels.slice(0, -1).join(", ")} ${t("listAnd")} ${labels[labels.length - 1]}`;
  }

  if (phase === "thanks") {
    return (
      <div>
        <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">
          {t("interestThanksTitle")}
        </h1>
        <p className="text-sm text-[#6b6358] leading-relaxed mb-8">
          {t("interestThanksBody", { tools: humanList(orderedSelection) })}
        </p>
        <button
          onClick={() => onInterestDone(orderedSelection.length)}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a]"
        >
          {t("continue")}
        </button>
      </div>
    );
  }

  const otherActive = selected.includes("other");

  return (
    <div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">
        {t("callSourceTitle")}
      </h1>
      <p className="text-sm text-[#6b6358] mb-6">{t("callSourceIntro")}</p>

      <button
        onClick={() => onManualUpload(orderedSelection, otherText)}
        disabled={submitting}
        className="w-full flex items-center gap-4 p-4 mb-7 bg-white border border-[#e8e2d6] rounded-lg hover:border-[#b07540] hover:bg-[#f3f0eb] transition-colors text-left disabled:opacity-40"
      >
        <span className="shrink-0">
          <svg
            width="24"
            height="24"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            className="text-[#8e5d31]"
          >
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="17 8 12 3 7 8" />
            <line x1="12" y1="3" x2="12" y2="15" />
          </svg>
        </span>
        <div>
          <p className="text-sm font-medium text-[#1b1814]">{t("manualName")}</p>
          <p className="text-xs text-[#a09488] mt-0.5">{t("manualDesc")}</p>
        </div>
      </button>

      <div className="mb-6">
        <div className="mb-1 flex items-center gap-2">
          <h2 className="text-sm font-medium text-[#1b1814]">
            {t("callSourceSubtitle")}
          </h2>
          <span className="rounded-full bg-[#f3f0eb] px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider text-[#8e5d31]">
            {t("comingSoon")}
          </span>
        </div>
        <p className="text-xs text-[#a09488] mb-3">{t("interestHint")}</p>

        <div className="flex flex-wrap gap-2" role="group" aria-label={t("callSourceSubtitle")}>
          {[...INTEREST_CHIP_SLUGS, "other"].map((slug) => {
            const on = selected.includes(slug);
            return (
              <button
                key={slug}
                type="button"
                aria-pressed={on}
                onClick={() => toggle(slug)}
                disabled={submitting}
                className={`rounded-full border px-3 py-1.5 text-[13px] transition-colors disabled:opacity-40 ${
                  on
                    ? "border-[#b07540] bg-[#f3f0eb] font-medium text-[#8e5d31]"
                    : "border-[#e8e2d6] bg-white text-[#1b1814] hover:border-[#b07540]"
                }`}
              >
                {slug === "other" ? t("chipOther") : chipLabel(slug)}
              </button>
            );
          })}
        </div>

        {otherActive && (
          <input
            type="text"
            value={otherText}
            onChange={(e) => setOtherText(e.target.value)}
            maxLength={100}
            autoFocus
            placeholder={t("otherPlaceholder")}
            className="mt-3 w-full bg-white border border-[#e8e2d6] text-[#1b1814] rounded-md px-3 py-2 text-sm placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
          />
        )}
      </div>

      {error && (
        <InlineError
          message={error}
          onRetry={onRetry}
          retryLabel={t("retry")}
        />
      )}

      {orderedSelection.length > 0 && (
        <button
          type="button"
          onClick={() => {
            onInterestSubmit(orderedSelection, otherText);
            setPhase("thanks");
          }}
          disabled={submitting}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40 mb-2"
        >
          {t("continue")}
        </button>
      )}

      <button
        type="button"
        onClick={onSkip}
        disabled={submitting}
        className="w-full text-sm text-[#a09488] hover:text-[#6b6358] py-2 transition-colors disabled:opacity-40"
      >
        {submitting ? t("finishing") : t("doLater")}
      </button>
    </div>
  );
}


// ---------- Step 6: Coaching rubric picker ----------

function firstSentence(s: string, max: number): string {
  const trimmed = s.trim();
  const dotIdx = trimmed.search(/\.(\s|$)/);
  const head = dotIdx > 0 ? trimmed.slice(0, dotIdx + 1) : trimmed;
  return head.length > max ? head.slice(0, max - 1).trimEnd() + "…" : head;
}

function humanizeRubricItemId(id: string): string {
  const cleaned = id.replace(/[_-]+/g, " ").trim();
  if (!cleaned) return id;
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function Step5RubricPicker({
  templates,
  selectedId,
  recommendedId,
  onSelect,
  loading,
  loadError,
  onLoadRetry,
  onSkipDefault,
  forbidden,
  onBack,
  onSubmit,
  submitting,
  error,
  onRetry,
  t,
}: {
  templates: RubricTemplate[] | null;
  selectedId: string | null;
  recommendedId: string | null;
  onSelect: (id: string) => void;
  loading: boolean;
  loadError: string | null;
  onLoadRetry: () => void;
  onSkipDefault: () => void;
  forbidden: boolean;
  onBack: () => void;
  onSubmit: () => void;
  submitting: boolean;
  error: string | null;
  onRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  return (
    <div>
      <h1 className="mb-1 text-[22px] font-semibold tracking-tight text-[#1b1814]">
        {t("rubricTitle")}
      </h1>
      <p className="mb-4 text-[13px] leading-relaxed text-[#6b6358]">
        {t("rubricSubtitle")}
      </p>

      {loading && (
        <div className="mb-4 flex items-center justify-center rounded-lg border border-[#e8e2d6] bg-white p-8">
          <div className="h-5 w-5 animate-spin rounded-full border-2 border-gray-900 border-t-transparent" />
        </div>
      )}

      {!loading && loadError && (
        <div className="mb-4 space-y-3">
          <InlineError
            message={loadError}
            onRetry={onLoadRetry}
            retryLabel={t("retry")}
          />
          {/* O4 (NUM-1331): rubric is a default, not a gate — let the owner
              finish with Numi's default rather than dead-end onboarding. */}
          <button
            type="button"
            onClick={onSkipDefault}
            disabled={submitting}
            className="w-full rounded-md border border-[#e8e2d6] bg-white px-3 py-2.5 text-sm font-medium text-[#1b1814] transition-colors hover:bg-[#fafaf8] disabled:opacity-40"
          >
            {submitting ? t("rubricSaving") : t("rubricUseDefault")}
          </button>
        </div>
      )}

      {!loading && !loadError && templates && (
        <div
          className="mb-4 grid grid-cols-1 gap-2.5 sm:grid-cols-2"
          role="radiogroup"
          aria-label={t("rubricTitle")}
        >
          {templates.map((tpl) => {
            const isSelected = tpl.id === selectedId;
            const isRecommended = tpl.id === recommendedId;
            const swatch = RUBRIC_SWATCH[tpl.id] ?? "bg-gray-400";
            const topItems = topWeightedItems(tpl.items, 3);
            return (
              <button
                key={tpl.id}
                type="button"
                role="radio"
                aria-checked={isSelected}
                onClick={() => onSelect(tpl.id)}
                disabled={submitting}
                className={`relative flex flex-col rounded-xl border bg-white p-3 text-left transition-colors disabled:opacity-40 ${
                  isSelected
                    ? "border-gray-900 shadow-[0_0_0_1px_#09090b]"
                    : "border-[#e8e2d6] hover:border-gray-400"
                }`}
              >
                <span
                  className={`absolute right-3 top-3 grid h-[16px] w-[16px] place-items-center rounded-full border-[1.5px] ${
                    isSelected
                      ? "border-gray-900 bg-gray-900 text-white"
                      : "border-[#e8e2d6] bg-white"
                  }`}
                  aria-hidden="true"
                >
                  {isSelected && (
                    <svg
                      width="9"
                      height="9"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="3"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    >
                      <polyline points="20 6 9 17 4 12" />
                    </svg>
                  )}
                </span>

                <div className="mb-1.5 flex items-center gap-2 pr-6 font-mono text-[10px] uppercase tracking-[0.12em] text-[#a09488]">
                  <span
                    aria-hidden="true"
                    className={`block h-2 w-2 rounded-sm ${swatch}`}
                  />
                  <span className="truncate">{tpl.id}</span>
                </div>

                <h3 className="mb-1 text-[14px] font-semibold tracking-tight text-[#1b1814]">
                  {tpl.name}
                </h3>
                <p className="mb-2.5 text-[12px] leading-snug text-[#6b6358] line-clamp-2">
                  {firstSentence(tpl.description, 100)}
                </p>

                {topItems.length > 0 && (
                  <ul className="flex flex-col gap-1">
                    {topItems.map((it) => (
                      <li
                        key={it.id}
                        className="flex items-center gap-2 text-[11.5px] leading-snug text-[#1b1814]"
                      >
                        <span className="shrink-0 font-mono text-[10px] text-[#a09488]">
                          {it.weight.toFixed(1)}
                        </span>
                        <span className="truncate">
                          {humanizeRubricItemId(it.id)}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}

                <div className="mt-2.5 font-mono text-[10.5px] tracking-wide text-[#a09488]">
                  {t("rubricItemCount", { count: tpl.item_count })}
                  {isRecommended && (
                    <>
                      {" · "}
                      <strong className="font-medium text-[#1b1814]">
                        {t("rubricRecommended")}
                      </strong>
                    </>
                  )}
                </div>
              </button>
            );
          })}
        </div>
      )}

      {forbidden && (
        <p className="mb-4 text-xs text-[#6b6358]">{t("rubricForbidden")}</p>
      )}

      {error && (
        <div className="mb-4">
          <InlineError
            message={error}
            onRetry={onRetry}
            retryLabel={t("retry")}
          />
        </div>
      )}

      <div className="flex gap-3">
        <button
          onClick={onBack}
          disabled={submitting}
          className="flex-1 rounded-md border border-[#e8e2d6] bg-white px-3 py-2.5 text-sm font-medium text-[#1b1814] transition-colors hover:bg-[#fafaf8]"
        >
          {t("back")}
        </button>
        <button
          onClick={onSubmit}
          disabled={!selectedId || submitting || loading || !!loadError}
          className="flex-1 rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
        >
          {submitting ? t("rubricSaving") : t("continue")}
        </button>
      </div>
    </div>
  );
}

// ---------- Step 4 (meeting mode): ready to capture ----------

// NUM-1167: the meeting-native replacement for the sales "invite your reps"
// step. Meeting-mode signups have no call source, CRM, or rubric to configure —
// their whole job is to get a first meeting in. This screen frames the value,
// shows the three honest capture paths (invite Numi to a live Teams/Google Meet
// on sovereign EU infra, record a browser tab, upload a recording — mirrors the
// NUM-1101 hero + NUM-1122 InviteNumi), and offers an optional teammate invite.
// The primary CTA reuses the shared invite submit, which for meeting mode
// completes onboarding straight into /meetings.
function Step4MeetingReady({
  rows,
  onRowsChange,
  onSubmit,
  submitting,
  error,
  onRetry,
  t,
}: {
  rows: InviteRow[];
  onRowsChange: (rows: InviteRow[]) => void;
  onSubmit: (rows: InviteRow[]) => void;
  submitting: boolean;
  error: string | null;
  onRetry: () => void;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  const [showInvites, setShowInvites] = useState(false);

  function updateRow(id: number, value: string) {
    onRowsChange(rows.map((r) => (r.id === id ? { ...r, email: value } : r)));
  }
  function addRow() {
    onRowsChange([...rows, newRow()]);
  }
  function removeRow(id: number) {
    const next = rows.filter((r) => r.id !== id);
    onRowsChange(next.length > 0 ? next : [newRow()]);
  }

  const paths = [
    {
      key: "invite",
      badge: t("meetingEuBadge"),
      title: t("meetingCaptureInviteTitle"),
      desc: t("meetingCaptureInviteDesc"),
      icon: (
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
          <path d="m22 8-6 4 6 4V8Z" />
          <rect width="14" height="12" x="2" y="6" rx="2" ry="2" />
        </svg>
      ),
    },
    {
      key: "record",
      title: t("meetingCaptureRecordTitle"),
      desc: t("meetingCaptureRecordDesc"),
      icon: (
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
          <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
          <line x1="12" y1="19" x2="12" y2="22" />
        </svg>
      ),
    },
    {
      key: "upload",
      title: t("meetingCaptureUploadTitle"),
      desc: t("meetingCaptureUploadDesc"),
      icon: (
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
          <polyline points="17 8 12 3 7 8" />
          <line x1="12" y1="3" x2="12" y2="15" />
        </svg>
      ),
    },
  ];

  return (
    <div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-1">
        {t("meetingReadyTitle")}
      </h1>
      <p className="text-sm text-[#6b6358] mb-6">{t("meetingReadySubtitle")}</p>

      <div className="space-y-2.5 mb-5">
        {paths.map((p) => (
          <div
            key={p.key}
            className="flex items-start gap-4 p-4 bg-white border border-[#e8e2d6] rounded-lg"
          >
            <span className="shrink-0 text-[#8e5d31] mt-0.5">{p.icon}</span>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <p className="text-sm font-medium text-[#1b1814]">{p.title}</p>
                {p.badge && (
                  <span className="rounded-full bg-[#f3f0eb] px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider text-[#8e5d31]">
                    {p.badge}
                  </span>
                )}
              </div>
              <p className="text-xs text-[#a09488] mt-0.5 leading-relaxed">
                {p.desc}
              </p>
            </div>
          </div>
        ))}
      </div>

      <p className="flex items-start gap-2 rounded-lg bg-[#f3f0eb]/70 px-3 py-2.5 text-xs text-[#6b6358] leading-relaxed mb-6">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="shrink-0 mt-0.5 text-[#8e5d31]">
          <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z" />
        </svg>
        <span>{t("meetingEuNote")}</span>
      </p>

      <button
        type="button"
        onClick={() => setShowInvites((v) => !v)}
        className="text-sm text-[#b07540] hover:text-[#8e5d31] mb-3 block transition-colors"
      >
        {t("meetingInviteTeammatesToggle")}
      </button>

      {showInvites && (
        <div className="mb-5">
          <div className="space-y-2.5 mb-2">
            {rows.map((row) => (
              <div key={row.id} className="flex gap-2 items-center">
                <input
                  type="email"
                  value={row.email}
                  onChange={(e) => updateRow(row.id, e.target.value)}
                  placeholder={t("invitePlaceholder")}
                  autoComplete="off"
                  className="flex-1 bg-white border border-[#e8e2d6] text-[#1b1814] rounded-md px-3 py-2 text-sm placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
                />
                {rows.length > 1 && (
                  <button
                    type="button"
                    onClick={() => removeRow(row.id)}
                    aria-label="Remove"
                    className="p-1.5 text-[#a09488] hover:text-[#6b6358] transition-colors"
                  >
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <line x1="18" y1="6" x2="6" y2="18" />
                      <line x1="6" y1="6" x2="18" y2="18" />
                    </svg>
                  </button>
                )}
              </div>
            ))}
          </div>
          <button
            type="button"
            onClick={addRow}
            disabled={submitting}
            className="text-sm text-[#b07540] hover:text-[#8e5d31] block transition-colors"
          >
            {t("addAnother")}
          </button>
        </div>
      )}

      {error && (
        <InlineError message={error} onRetry={onRetry} retryLabel={t("retry")} />
      )}

      <button
        onClick={() => onSubmit(rows)}
        disabled={submitting}
        className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-40"
      >
        {submitting ? t("finishing") : t("continue")}
      </button>
    </div>
  );
}

// ---------- Done screen ----------

function DoneScreen({
  onGoToDashboard,
  submitting,
  isMeetingMode,
  t,
}: {
  onGoToDashboard: () => void;
  submitting: boolean;
  isMeetingMode: boolean;
  t: ReturnType<typeof useTranslations<"onboarding">>;
}) {
  return (
    <div className="text-center">
      <div
        className="inline-flex items-center justify-center w-16 h-16 rounded-full bg-green-50 mb-6"
        aria-hidden="true"
      >
        <svg
          width="32"
          height="32"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="text-green-600"
        >
          <polyline points="20 6 9 17 4 12" />
        </svg>
      </div>
      <h1 className="text-2xl font-semibold text-[#1b1814] mb-2">
        {t("doneTitle")}
      </h1>
      <p className="text-sm text-[#6b6358] mb-8">
        {isMeetingMode ? t("doneBodyMeeting") : t("doneBody")}
      </p>
      <button
        onClick={onGoToDashboard}
        disabled={submitting}
        className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:cursor-not-allowed disabled:opacity-50"
      >
        {isMeetingMode ? t("goToMeetings") : t("goToDashboard")}
      </button>
    </div>
  );
}

// ---------- Main wizard ----------

function OnboardingWizard() {
  const t = useTranslations("onboarding");
  const locale = useLocale();
  const router = useRouter();
  const { bootstrapSession, currentUser, initializing } = useAuth();

  const tokenRef = useRef<string>("");
  const sessionTokensRef = useRef<{ access: string; refresh: string } | null>(
    null,
  );

  const [step, setStep] = useState<Step>(1);
  // O1/O2 (NUM-1331): true once /onboarding/workspace has minted a session.
  // Gates the re-POST guard in submitWorkspace and is persisted so a resumed
  // refresh knows the creation boundary was already crossed.
  const [workspaceCreated, setWorkspaceCreated] = useState(false);
  // O1: false until the mount effect has restored any saved progress. The
  // persistence effect stays inert until then so it can't clobber the saved
  // blob with default state on first paint.
  const [hydrated, setHydrated] = useState(false);
  const [workspaceName, setWorkspaceName] = useState("");
  const [slug, setSlug] = useState("");
  const initialLang: "de" | "en" = locale === "en" ? "en" : "de";
  const [consentLang, setConsentLang] = useState<"de" | "en">(initialLang);
  const [consentChecked, setConsentChecked] = useState(false);
  const [avvLang, setAvvLang] = useState<"de" | "en">(initialLang);
  const [avvAgreed, setAvvAgreed] = useState(false);
  const [avvDoc, setAvvDoc] = useState<{
    version: string;
    body_de: string;
    body_en: string;
  } | null>(null);
  const [avvLoading, setAvvLoading] = useState(false);
  const [avvLoadError, setAvvLoadError] = useState<string | null>(null);
  const [inviteRows, setInviteRows] = useState<InviteRow[]>([newRow()]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rubricTemplates, setRubricTemplates] = useState<
    RubricTemplate[] | null
  >(null);
  const [selectedRubricId, setSelectedRubricId] = useState<string | null>(null);
  const [rubricLoading, setRubricLoading] = useState(false);
  const [rubricLoadError, setRubricLoadError] = useState<string | null>(null);
  const [rubricForbidden, setRubricForbidden] = useState(false);
  const [callSourceChoice, setCallSourceChoice] = useState<string | null>(null);
  // NUM-1166: meeting-mode signups skip the sales-only steps (call source +
  // rubric) and land in /meetings, not the sales dashboard. Resolved from /me
  // once the workspace session exists; null until then / on lookup failure, in
  // which case we fall back to the full sales flow (never wrongly skip steps).
  const [productMode, setProductMode] = useState<"sales" | "meeting" | null>(
    null,
  );
  const isMeetingMode = productMode === "meeting";

  const recommendedRubricId = useMemo<string | null>(() => {
    if (!rubricTemplates) return null;
    return pickRecommendedId(rubricTemplates, workspaceName, callSourceChoice);
  }, [rubricTemplates, workspaceName, callSourceChoice]);

  // Read onboarding token from sessionStorage on mount.
  // If there's no token but the user is already authenticated (already-onboarded
  // user landing on /onboarding), bounce them to the role-aware home rather than
  // /signup. If unauthenticated, send them to /login.
  useEffect(() => {
    const stored =
      typeof window !== "undefined"
        ? sessionStorage.getItem("onboarding_token")
        : null;
    if (stored) {
      tokenRef.current = stored;
      // O1: resume an in-flight wizard after a refresh. Runs once (guarded by
      // `hydrated`): restore the saved step + form state and, crucially, the
      // workspace session tokens that otherwise live only in a ref — so we
      // never re-POST /onboarding/workspace for an already-created workspace.
      if (!hydrated) {
        const p = loadProgress();
        if (p) {
          if (p.session) sessionTokensRef.current = p.session;
          setWorkspaceCreated(p.workspaceCreated);
          setWorkspaceName(p.workspaceName);
          setConsentLang(p.consentLang);
          setAvvLang(p.avvLang);
          setCallSourceChoice(p.callSourceChoice);
          setSelectedRubricId(p.selectedRubricId);
          setProductMode(p.productMode);
          setStep(p.step);
        }
        setHydrated(true);
      }
      return;
    }
    if (initializing) return;
    if (currentUser) {
      // NUM-1166: meeting-mode accounts belong in /meetings, never the sales
      // dashboard/calls surfaces. NUM-1520: same when the sales-surface kill
      // switch is off — the sales routes have no backing API.
      const home =
        currentUser.productMode === "meeting" ||
        currentUser.salesSurfaceEnabled === false
          ? "/meetings"
          : currentUser.role === "manager" || currentUser.role === "owner"
            ? "/dashboard"
            : "/calls";
      router.replace(home);
      return;
    }
    router.replace("/login");
  }, [router, currentUser, initializing, hydrated]);

  // O1 (NUM-1331): mirror wizard progress to sessionStorage on every meaningful
  // change so a refresh can resume. Inert until `hydrated` so it can't overwrite
  // the saved blob with default state before the mount effect restores it.
  // Session tokens are read from the ref (not state) at persist time.
  useEffect(() => {
    if (!hydrated) return;
    if (step === "done") {
      clearProgress();
      return;
    }
    saveProgress({
      v: 1,
      step,
      workspaceName,
      consentLang,
      avvLang,
      callSourceChoice,
      selectedRubricId,
      productMode,
      workspaceCreated,
      session: sessionTokensRef.current,
    });
  }, [
    hydrated,
    step,
    workspaceName,
    consentLang,
    avvLang,
    callSourceChoice,
    selectedRubricId,
    productMode,
    workspaceCreated,
  ]);

  // NUM-604: fire onboarding_step_viewed whenever the step changes.
  useEffect(() => {
    const stepKey = step === "done" ? "done" : step;
    capture("onboarding_step_viewed", {
      step,
      step_name: STEP_NAMES[stepKey],
    });
  }, [step]);

  // Derive slug preview from workspace name
  useEffect(() => {
    setSlug(slugify(workspaceName));
  }, [workspaceName]);

  const apiCall = useCallback(
    async (path: string, method: string, body?: unknown): Promise<Response> => {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15_000);
      try {
        return await fetch(`${API}${path}`, {
          method,
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${tokenRef.current}`,
          },
          body: body !== undefined ? JSON.stringify(body) : undefined,
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timeout);
      }
    },
    [],
  );

  // /coaching/* needs the real workspace session token, not the onboarding JWT.
  const apiCallWithSession = useCallback(
    async (path: string, method: string, body?: unknown): Promise<Response> => {
      const access = sessionTokensRef.current?.access;
      if (!access) {
        throw new Error("missing_session");
      }
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15_000);
      try {
        return await fetch(`${API}${path}`, {
          method,
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${access}`,
          },
          body: body !== undefined ? JSON.stringify(body) : undefined,
          signal: controller.signal,
        });
      } finally {
        clearTimeout(timeout);
      }
    },
    [],
  );

  function handleExpired() {
    sessionStorage.removeItem("onboarding_token");
    clearProgress();
    router.replace("/signup");
  }

  async function submitWorkspace() {
    // O2 (NUM-1331): workspace creation is a one-way boundary. If we already
    // hold a session — Back from a later step, or a resumed refresh — re-POSTing
    // /onboarding/workspace would spawn a duplicate workspace (or 409 for
    // force-list emails). Skip the call and just advance past the boundary.
    if (workspaceCreated && sessionTokensRef.current) {
      setError(null);
      setStep(3);
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiCall("/onboarding/workspace", "POST", {
        name: workspaceName.trim(),
        consent_attested: true,
        consent_text_version: CONSENT_TEXT_VERSION,
        locale: consentLang,
      });
      if (res.status === 401) return handleExpired();
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as {
          detail?: string;
        };
        setError(data.detail ?? t("errorGeneric"));
        return;
      }
      const data = await res.json();
      sessionTokensRef.current = {
        access: data.access_token as string,
        refresh: data.refresh_token as string,
      };
      // O1/O2: mark the creation boundary crossed. The persistence effect fires
      // on this state change and captures the session tokens from the ref.
      setWorkspaceCreated(true);
      // NUM-1166: the workspace-creation response carries its product_mode
      // (meeting by default via NUM-1164). Later steps branch on this to skip
      // the sales-only config and route into /meetings. If the field is absent
      // (older backend) productMode stays null and we run the full sales flow.
      if (data.product_mode === "meeting" || data.product_mode === "sales") {
        setProductMode(data.product_mode);
      }
      capture("onboarding_step_completed", {
        step: 2,
        step_name: STEP_NAMES[2],
      });
      setStep(3);
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  const loadAVV = useCallback(async () => {
    setAvvLoading(true);
    setAvvLoadError(null);
    try {
      const res = await apiCall("/onboarding/avv", "GET");
      if (res.status === 401) return handleExpired();
      if (!res.ok) {
        setAvvLoadError(t("errorGeneric"));
        return;
      }
      const data = (await res.json()) as {
        version: string;
        body_de: string;
        body_en: string;
      };
      setAvvDoc(data);
    } catch {
      setAvvLoadError(t("errorNetwork"));
    } finally {
      setAvvLoading(false);
    }
  }, [apiCall, t]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (step === 3 && !avvDoc && !avvLoading) {
      loadAVV();
    }
  }, [step, avvDoc, avvLoading, loadAVV]);

  async function signAVV() {
    // O4 (NUM-1331): when the doc GET failed we still sign, using the bundled
    // fallback version, so a transient read outage isn't a dead-end. The user
    // reviewed the agreement via the public DPA link in the error panel.
    const version = avvDoc?.version ?? AVV_FALLBACK_VERSION;
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiCall("/onboarding/avv/sign", "POST", {
        locale: avvLang,
        avv_version: version,
      });
      if (res.status === 401) return handleExpired();
      if (res.status === 409) {
        // Version drift: our bundled fallback is stale vs the backend. Never
        // record a stale signature — force a fresh load of the live document
        // so the user signs the current version.
        setAvvDoc(null);
        setError(t("avvVersionStale"));
        loadAVV();
        return;
      }
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as {
          detail?: string;
        };
        setError(data.detail ?? t("errorGeneric"));
        return;
      }
      capture("onboarding_step_completed", {
        step: 3,
        step_name: STEP_NAMES[3],
      });
      setStep(4);
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  async function submitInvites(rows: InviteRow[]) {
    setSubmitting(true);
    setError(null);
    const valid = rows.filter((r) => looksLikeEmail(r.email));
    const skipped = valid.length === 0;
    try {
      const res = await apiCall("/onboarding/invites", "POST", {
        invites: valid.map((r) => ({ email: r.email.trim(), role: r.role })),
      });
      if (res.status === 401) return handleExpired();
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as {
          detail?: string;
        };
        setError(data.detail ?? t("errorGeneric"));
        return;
      }
      if (skipped) {
        capture("onboarding_skipped", {
          step: 4,
          step_name: STEP_NAMES[4],
        });
      } else {
        capture("onboarding_step_completed", {
          step: 4,
          step_name: STEP_NAMES[4],
          invites_sent: valid.length,
        });
      }
      // NUM-1166: meeting-mode signups have no calls to source and no call
      // rubric to pick, so skip steps 5 (call source + CRM interest, NUM-816)
      // and 6 (rubric) and finish onboarding straight into /meetings, where the
      // NUM-1101 hero + checklist takes over.
      if (isMeetingMode) {
        if (await completeOnboarding()) setStep("done");
        return;
      }
      setStep(5);
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  async function selectCallSource(source: "manual_upload" | null) {
    setSubmitting(true);
    setError(null);
    setCallSourceChoice(source);
    try {
      if (source !== null) {
        const res = await apiCall("/onboarding/call-source", "POST", {
          source_type: source,
        });
        if (res.status === 401) return handleExpired();
        if (!res.ok) {
          const data = (await res.json().catch(() => ({}))) as {
            detail?: string;
          };
          setError(data.detail ?? t("errorGeneric"));
          return;
        }
      }
      if (source === null) {
        capture("onboarding_skipped", {
          step: 5,
          step_name: STEP_NAMES[5],
        });
      } else {
        capture("onboarding_step_completed", {
          step: 5,
          step_name: STEP_NAMES[5],
          source,
        });
      }
      setStep(6);
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  // NUM-816: integration-interest capture is strictly fire-and-forget — a
  // failed POST must never block step completion or onboarding.
  function fireIntegrationInterest(
    tools: string[],
    otherText: string,
    opts?: { persistPendingSource?: boolean },
  ) {
    if (tools.length === 0) return;
    capture("integration_interest_selected", { tools, surface: "onboarding" });
    const trimmedOther = otherText.trim().slice(0, 100);
    void apiCall("/onboarding/integration-interest", "POST", {
      tools,
      other_text:
        tools.includes("other") && trimmedOther ? trimmedOther : null,
    }).catch(() => {});
    if (tools.includes("hubspot")) {
      // Feeds the rubric-template recommendation on the next step.
      setCallSourceChoice("hubspot_calls");
    }
    if (opts?.persistPendingSource) {
      // Keep persisting pending_call_source — it feeds the eventual OAuth
      // resume flow. The redirect_url in the response is ignored: the
      // /integrations/{source}/start route does not exist yet (NUM-816).
      const oauthSource = tools.includes("aircall")
        ? "aircall"
        : tools.includes("hubspot")
          ? "hubspot_calls"
          : null;
      if (oauthSource) {
        void apiCall("/onboarding/call-source", "POST", {
          source_type: oauthSource,
        }).catch(() => {});
      }
    }
  }

  const loadRubricStep = useCallback(async () => {
    setRubricLoading(true);
    setRubricLoadError(null);
    setRubricForbidden(false);
    try {
      const [templatesRes, settingsRes] = await Promise.all([
        apiCallWithSession("/coaching/rubric-templates", "GET"),
        apiCallWithSession("/coaching/settings", "GET"),
      ]);
      if (templatesRes.status === 401 || settingsRes.status === 401) {
        setRubricLoadError(t("errorGeneric"));
        return;
      }
      if (!templatesRes.ok || !settingsRes.ok) {
        setRubricLoadError(t("errorGeneric"));
        return;
      }
      const templates = (await templatesRes.json()) as RubricTemplate[];
      const settings = (await settingsRes.json()) as {
        default_rubric_template_id: string;
      };
      setRubricTemplates(templates);
      setSelectedRubricId(settings.default_rubric_template_id);
    } catch {
      setRubricLoadError(t("errorNetwork"));
    } finally {
      setRubricLoading(false);
    }
  }, [apiCallWithSession, t]);

  useEffect(() => {
    if (step === 6 && !rubricTemplates && !rubricLoading && !rubricLoadError) {
      loadRubricStep();
    }
  }, [step, rubricTemplates, rubricLoading, rubricLoadError, loadRubricStep]);

  async function completeOnboarding() {
    const completeRes = await apiCall("/onboarding/complete", "POST");
    if (completeRes.status === 401) {
      handleExpired();
      return false;
    }
    if (!completeRes.ok) {
      const data = (await completeRes.json().catch(() => ({}))) as {
        detail?: string;
      };
      setError(data.detail ?? t("errorGeneric"));
      return false;
    }
    sessionStorage.removeItem("onboarding_token");
    clearProgress();
    return true;
  }

  // O4 (NUM-1331): the rubric is a coaching default, not a hard gate. If
  // /coaching/rubric-templates (or /coaching/settings) is down, let the owner
  // finish onboarding anyway — the workspace keeps its server-side default
  // rubric, changeable later in Settings — instead of dead-ending the wizard.
  async function skipRubricAndComplete() {
    setSubmitting(true);
    setError(null);
    try {
      capture("onboarding_skipped", {
        step: 6,
        step_name: STEP_NAMES[6],
        reason: "rubric_load_failed",
      });
      if (await completeOnboarding()) setStep("done");
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  async function submitRubric() {
    if (!selectedRubricId) return;
    setSubmitting(true);
    setError(null);
    setRubricForbidden(false);
    try {
      const patchRes = await apiCallWithSession(
        "/coaching/settings",
        "PATCH",
        { default_rubric_template_id: selectedRubricId },
      );
      if (patchRes.status === 401) return handleExpired();
      if (patchRes.status === 403) {
        // Picker is informational only for non-owners; advance anyway so the
        // user can finish onboarding.
        setRubricForbidden(true);
        if (await completeOnboarding()) setStep("done");
        return;
      }
      if (!patchRes.ok) {
        const data = (await patchRes.json().catch(() => ({}))) as {
          detail?: string;
        };
        setError(data.detail ?? t("errorGeneric"));
        return;
      }
      capture("onboarding_step_completed", {
        step: 6,
        step_name: STEP_NAMES[6],
        rubric_template_id: selectedRubricId,
      });
      if (await completeOnboarding()) setStep("done");
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  async function goToDashboard() {
    const tokens = sessionTokensRef.current;
    if (!tokens) {
      // Should never happen — the button only renders after the workspace
      // step succeeded. Fail loud rather than silently bouncing through /login.
      setError(t("errorGeneric"));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await bootstrapSession(tokens.access, tokens.refresh);
      // NUM-1166: meeting-mode accounts land in /meetings, not the sales
      // dashboard.
      router.push(isMeetingMode ? "/meetings" : "/dashboard");
    } catch {
      setError(t("errorNetwork"));
    } finally {
      setSubmitting(false);
    }
  }

  const stepNumber = step === "done" ? 6 : (step as number);
  const avvBody = avvDoc ? (avvLang === "de" ? avvDoc.body_de : avvDoc.body_en) : "";

  const useWideShell = step === 6;
  return (
    <div className="min-h-screen bg-[#fafaf8] px-4 py-12 sm:px-6">
      <div
        className={`mx-auto w-full ${useWideShell ? "max-w-3xl" : "max-w-xl"} px-2 sm:px-6`}
      >
        <div className="mb-6 flex items-center gap-2.5">
          <div
            aria-hidden="true"
            className="grid h-6 w-6 place-items-center rounded-md bg-gray-900 font-mono text-[13px] font-semibold text-white"
          >
            N
          </div>
          <span className="font-semibold tracking-tight text-[#1b1814]">
            Numi
          </span>
        </div>
        {step !== "done" && (
          <ProgressBar step={stepNumber} total={isMeetingMode ? 4 : 6} />
        )}

        {step === 1 && (
          <Step1
            workspaceName={workspaceName}
            slug={slug}
            onChange={setWorkspaceName}
            onContinue={() => {
              setError(null);
              setStep(2);
            }}
            t={t}
          />
        )}

        {step === 2 && (
          <Step2
            consentLang={consentLang}
            onToggleLang={() =>
              setConsentLang((l) => (l === "de" ? "en" : "de"))
            }
            consentChecked={consentChecked}
            onCheck={setConsentChecked}
            onBack={() => {
              setError(null);
              setStep(1);
            }}
            onSubmit={submitWorkspace}
            submitting={submitting}
            error={error}
            onRetry={submitWorkspace}
            t={t}
          />
        )}

        {step === 3 && (
          <Step3AVV
            lang={avvLang}
            onToggleLang={() =>
              setAvvLang((l) => (l === "de" ? "en" : "de"))
            }
            body={avvBody}
            loading={avvLoading}
            loadError={avvLoadError}
            onLoadRetry={loadAVV}
            agreed={avvAgreed}
            onAgreedChange={setAvvAgreed}
            onBack={() => {
              setError(null);
              setStep(2);
            }}
            onSign={signAVV}
            submitting={submitting}
            signError={error}
            onSignRetry={signAVV}
            t={t}
          />
        )}

        {step === 4 &&
          (isMeetingMode ? (
            <Step4MeetingReady
              rows={inviteRows}
              onRowsChange={setInviteRows}
              onSubmit={submitInvites}
              submitting={submitting}
              error={error}
              onRetry={() => submitInvites(inviteRows)}
              t={t}
            />
          ) : (
            <Step3
              rows={inviteRows}
              onRowsChange={setInviteRows}
              onSubmit={submitInvites}
              submitting={submitting}
              error={error}
              onRetry={() => submitInvites(inviteRows)}
              t={t}
            />
          ))}

        {step === 5 && (
          <Step5CallSource
            onManualUpload={(tools, otherText) => {
              fireIntegrationInterest(tools, otherText);
              selectCallSource("manual_upload");
            }}
            onSkip={() => selectCallSource(null)}
            onInterestSubmit={(tools, otherText) =>
              fireIntegrationInterest(tools, otherText, {
                persistPendingSource: true,
              })
            }
            onInterestDone={(toolsCount) => {
              capture("onboarding_step_completed", {
                step: 5,
                step_name: STEP_NAMES[5],
                source: "interest_capture",
                tools_count: toolsCount,
              });
              setError(null);
              setStep(6);
            }}
            submitting={submitting}
            error={error}
            onRetry={() => selectCallSource(null)}
            t={t}
          />
        )}

        {step === 6 && (
          <Step5RubricPicker
            templates={rubricTemplates}
            selectedId={selectedRubricId}
            recommendedId={recommendedRubricId}
            onSelect={setSelectedRubricId}
            loading={rubricLoading}
            loadError={rubricLoadError}
            onLoadRetry={loadRubricStep}
            onSkipDefault={skipRubricAndComplete}
            forbidden={rubricForbidden}
            onBack={() => {
              setError(null);
              setStep(5);
            }}
            onSubmit={submitRubric}
            submitting={submitting}
            error={error}
            onRetry={submitRubric}
            t={t}
          />
        )}

        {step === "done" && (
          <DoneScreen
            onGoToDashboard={goToDashboard}
            submitting={submitting}
            isMeetingMode={isMeetingMode}
            t={t}
          />
        )}
      </div>
    </div>
  );
}

function LoadingFallback() {
  return (
    <div className="min-h-screen bg-[#fafaf8] flex items-center justify-center">
      <div className="w-8 h-8 rounded-full border-2 border-[#b07540] border-t-transparent animate-spin" />
    </div>
  );
}

export default function OnboardingPage() {
  return (
    <Suspense fallback={<LoadingFallback />}>
      <OnboardingWizard />
    </Suspense>
  );
}
