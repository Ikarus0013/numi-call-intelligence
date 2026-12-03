"use client";

/**
 * /settings — three-section IA (NUM-756, per NUM-753 spec).
 *
 * Layout
 * ------
 * Left rail (sticky on desktop) with three sections:
 *   Profile · Security · Legal
 * Active section persists in the URL hash (#profile / #security / #legal)
 * so deep links and back-button navigation Just Work.
 *
 * Mobile: rail collapses, all sections render stacked one column.
 *
 * Sections
 * --------
 * Profile  — display name (PATCH /users/me), email (read-only), language toggle (DE/EN/NL)
 * Security — change password (current + new + confirm) via POST /auth/password/change
 * Legal    — existing 3 cards (DPA · Subprocessors · Privacy)
 *
 * Conventions
 * -----------
 * - Save buttons are per-form, disabled until the form is dirty.
 * - On success: inline success banner that auto-hides after 4s.
 * - On error: inline error banner, NO mock fallback (NUM-662 rule).
 * - All copy through useTranslations; DE + EN + NL parity in messages/{de,en,nl}.json.
 */

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { Shield, Page, BookLock, User as UserIcon, Lock, Check, CreditCard } from "iconoir-react";

import { useAuth } from "@/app/context/AuthContext";
import {
  type BillingBlock,
  type BillingConfig,
  type BillingStatus,
  formatPrice,
} from "@/app/lib/billing";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

const PRIVACY_URL_EN = "https://www.numigtm.com/legal/privacy";
const PRIVACY_URL_DE = "https://www.numigtm.com/legal/privacy-de";
const DPA_URL = "https://www.numigtm.com/legal/dpa";
const SUBPROCESSORS_URL = "https://www.numigtm.com/legal/subprocessors";

const SECTIONS = ["profile", "security", "billing", "legal"] as const;
type SectionKey = (typeof SECTIONS)[number];

function setLocaleCookie(locale: string) {
  if (typeof document === "undefined") return;
  document.cookie = `NEXT_LOCALE=${locale}; path=/; max-age=31536000; SameSite=Lax`;
  try {
    localStorage.setItem("cc_locale", locale);
  } catch {
    // localStorage may be disabled (Safari private mode); cookie is enough.
  }
}

function readHashSection(): SectionKey {
  if (typeof window === "undefined") return "profile";
  const raw = window.location.hash.replace(/^#/, "");
  return (SECTIONS as readonly string[]).includes(raw) ? (raw as SectionKey) : "profile";
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function SettingsPage() {
  const t = useTranslations("settings");
  const [active, setActive] = useState<SectionKey>("profile");

  useEffect(() => {
    setActive(readHashSection());
    const onHash = () => setActive(readHashSection());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  function selectSection(key: SectionKey) {
    if (typeof window !== "undefined") {
      window.location.hash = key;
    }
    setActive(key);
  }

  return (
    <div className="animate-fade-in max-w-5xl">
      <div className="mb-8">
        <h1 className="text-xl font-semibold text-gray-900">{t("title")}</h1>
        <p className="text-gray-500 text-sm mt-1">{t("subtitle")}</p>
      </div>

      <div className="flex flex-col md:flex-row md:gap-12">
        <aside className="md:w-48 md:shrink-0 mb-6 md:mb-0" aria-label={t("nav.label")}>
          <nav className="md:sticky md:top-6 flex md:flex-col gap-1 overflow-x-auto md:overflow-visible">
            {SECTIONS.map((key) => (
              <button
                key={key}
                type="button"
                onClick={() => selectSection(key)}
                aria-current={active === key ? "page" : undefined}
                className={`text-left text-sm px-3 py-2 rounded-md md:rounded-none md:border-l-2 transition-colors whitespace-nowrap ${
                  active === key
                    ? "md:border-gray-900 text-gray-900 font-semibold bg-gray-50 md:bg-transparent"
                    : "md:border-transparent text-gray-500 hover:text-gray-900 hover:bg-gray-50 md:hover:bg-transparent"
                }`}
              >
                {t(`nav.${key}`)}
              </button>
            ))}
          </nav>
        </aside>

        <div className="flex-1 min-w-0 space-y-12 md:space-y-24">
          <ProfileSection visible={active === "profile"} />
          <SecuritySection visible={active === "security"} />
          <BillingSection visible={active === "billing"} />
          <LegalSection visible={active === "legal"} />
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Profile section
// ---------------------------------------------------------------------------

function ProfileSection({ visible }: { visible: boolean }) {
  const t = useTranslations("settings.profile");
  const tCommon = useTranslations("common");
  const router = useRouter();
  const locale = useLocale();
  const { currentUser, authFetch } = useAuth();

  const initialName = currentUser?.name ?? "";
  const [name, setName] = useState(initialName);
  const [selectedLocale, setSelectedLocale] = useState<string>(locale);
  const [saving, setSaving] = useState(false);
  const [success, setSuccess] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Re-seed when currentUser arrives after initial render.
  useEffect(() => {
    if (currentUser?.name && !name) {
      setName(currentUser.name);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentUser?.name]);

  const dirty =
    (name.trim() !== "" && name.trim() !== initialName) || selectedLocale !== locale;

  useAutoHideSuccess(success, setSuccess);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccess(false);
    setSaving(true);

    const trimmed = name.trim();
    const body: Record<string, string> = {};
    if (trimmed && trimmed !== initialName) body.name = trimmed;
    if (selectedLocale !== locale) body.locale = selectedLocale;

    try {
      const res = await authFetch(`${API}/users/me`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const detail = await safeDetail(res);
        setError(detail ?? t("errorSave"));
        return;
      }
      if (body.locale && body.locale !== locale) {
        setLocaleCookie(body.locale);
        // router.refresh() re-runs the server-side i18n request config
        // (i18n/request.ts reads the NEXT_LOCALE cookie) so the whole
        // app picks up the new language without a hard reload.
        router.refresh();
      }
      setSuccess(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errorSave"));
    } finally {
      setSaving(false);
    }
  }

  if (!visible) return null;

  return (
    <SectionShell id="profile" icon={<UserIcon width={18} height={18} />} title={t("title")} subtitle={t("subtitle")}>
      <form onSubmit={handleSubmit} className="space-y-5 max-w-lg">
        <Field label={t("nameLabel")} htmlFor="profile-name">
          <input
            id="profile-name"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={80}
            required
            className="w-full px-3 py-2 border border-gray-200 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-gray-900/10 focus:border-gray-400"
          />
        </Field>

        <Field label={t("emailLabel")} htmlFor="profile-email" hint={t("emailHint")}>
          <input
            id="profile-email"
            type="email"
            value={currentUser?.email ?? ""}
            readOnly
            disabled
            className="w-full px-3 py-2 border border-gray-200 rounded-md text-sm bg-gray-50 text-gray-500 cursor-not-allowed"
          />
        </Field>

        <Field label={t("localeLabel")} htmlFor="profile-locale" hint={t("localeHint")}>
          <div
            id="profile-locale"
            role="radiogroup"
            aria-label={t("localeLabel")}
            className="inline-flex items-center gap-0.5 bg-white border border-gray-200 rounded-lg p-0.5"
          >
            {(["de", "en", "nl"] as const).map((lng) => (
              <button
                key={lng}
                type="button"
                role="radio"
                aria-checked={selectedLocale === lng}
                onClick={() => setSelectedLocale(lng)}
                className={`px-3 py-1.5 text-xs font-medium rounded-md transition-colors ${
                  selectedLocale === lng
                    ? "bg-gray-900 text-white"
                    : "text-gray-600 hover:text-gray-900"
                }`}
              >
                {lng.toUpperCase()}
              </button>
            ))}
          </div>
        </Field>

        <SaveRow
          saving={saving}
          dirty={dirty}
          saveLabel={tCommon("save")}
          savingLabel={tCommon("saving")}
        />

        <Banner kind="success" show={success}>
          {t("successSaved")}
        </Banner>
        <Banner kind="error" show={Boolean(error)}>
          {error}
        </Banner>
      </form>
    </SectionShell>
  );
}

// ---------------------------------------------------------------------------
// Security section
// ---------------------------------------------------------------------------

function SecuritySection({ visible }: { visible: boolean }) {
  const t = useTranslations("settings.security");
  const tCommon = useTranslations("common");
  const { authFetch } = useAuth();

  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [saving, setSaving] = useState(false);
  const [success, setSuccess] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mismatch = next.length > 0 && confirm.length > 0 && next !== confirm;
  const dirty = current.length > 0 && next.length >= 12 && confirm.length > 0 && !mismatch;

  useAutoHideSuccess(success, setSuccess);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccess(false);

    if (next !== confirm) {
      setError(t("errorMismatch"));
      return;
    }
    if (next.length < 12) {
      setError(t("errorTooShort"));
      return;
    }

    setSaving(true);
    try {
      const res = await authFetch(`${API}/auth/password/change`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password: current, new_password: next }),
      });
      if (!res.ok) {
        const detail = await safeDetail(res);
        setError(detail ?? t("errorSave"));
        return;
      }
      // Successful change returns a fresh token pair; the existing
      // refresh-token flow on the next 401 will pick them up. We don't
      // hot-swap here — keeping the current access token is fine until
      // it naturally expires.
      setCurrent("");
      setNext("");
      setConfirm("");
      setSuccess(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errorSave"));
    } finally {
      setSaving(false);
    }
  }

  if (!visible) return null;

  return (
    <SectionShell id="security" icon={<Lock width={18} height={18} />} title={t("title")} subtitle={t("subtitle")}>
      <form onSubmit={handleSubmit} className="space-y-5 max-w-lg">
        <Field label={t("currentLabel")} htmlFor="security-current">
          <input
            id="security-current"
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            required
            className="w-full px-3 py-2 border border-gray-200 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-gray-900/10 focus:border-gray-400"
          />
        </Field>

        <Field label={t("newLabel")} htmlFor="security-new" hint={t("newHint")}>
          <input
            id="security-new"
            type="password"
            autoComplete="new-password"
            minLength={12}
            value={next}
            onChange={(e) => setNext(e.target.value)}
            required
            className="w-full px-3 py-2 border border-gray-200 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-gray-900/10 focus:border-gray-400"
          />
        </Field>

        <Field label={t("confirmLabel")} htmlFor="security-confirm">
          <input
            id="security-confirm"
            type="password"
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            required
            aria-invalid={mismatch || undefined}
            className={`w-full px-3 py-2 border rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-gray-900/10 ${
              mismatch ? "border-red-300 focus:border-red-400" : "border-gray-200 focus:border-gray-400"
            }`}
          />
          {mismatch ? (
            <p className="text-xs text-red-600 mt-1">{t("errorMismatch")}</p>
          ) : null}
        </Field>

        <SaveRow
          saving={saving}
          dirty={dirty}
          saveLabel={t("changePassword")}
          savingLabel={tCommon("saving")}
        />

        <Banner kind="success" show={success}>
          {t("successChanged")}
        </Banner>
        <Banner kind="error" show={Boolean(error)}>
          {error}
        </Banner>
      </form>
    </SectionShell>
  );
}

// ---------------------------------------------------------------------------
// Legal section (existing block, moved as-is)
// ---------------------------------------------------------------------------

interface LegalLink {
  href: string;
  icon: ReactNode;
  title: string;
  description: string;
}

function LegalSection({ visible }: { visible: boolean }) {
  const t = useTranslations("settings.legal");
  const locale = useLocale();

  const links: LegalLink[] = [
    {
      href: DPA_URL,
      icon: <BookLock width={16} height={16} />,
      title: t("dpaTitle"),
      description: t("dpaDescription"),
    },
    {
      href: SUBPROCESSORS_URL,
      icon: <Page width={16} height={16} />,
      title: t("subprocessorsTitle"),
      description: t("subprocessorsDescription"),
    },
    {
      href: locale === "de" ? PRIVACY_URL_DE : PRIVACY_URL_EN,
      icon: <Shield width={16} height={16} />,
      title: t("privacyTitle"),
      description: t("privacyDescription"),
    },
  ];

  if (!visible) return null;

  return (
    <SectionShell id="legal" icon={<Shield width={18} height={18} />} title={t("heading")} subtitle={t("subheading")}>
      <div className="border border-gray-200 rounded-lg bg-white divide-y divide-gray-100 max-w-lg">
        {links.map((link) => (
          <a
            key={link.href}
            href={link.href}
            rel="noopener"
            target="_blank"
            className="flex items-start gap-3 px-4 py-3 hover:bg-gray-50 transition-colors"
          >
            <span className="mt-0.5 shrink-0 text-gray-500">{link.icon}</span>
            <span className="min-w-0">
              <span className="block text-sm font-medium text-gray-900">{link.title}</span>
              <span className="block text-xs text-gray-500 mt-0.5">{link.description}</span>
            </span>
          </a>
        ))}
      </div>
      <p className="text-[11px] text-gray-400 mt-3 leading-relaxed max-w-lg">
        {t("entityNotice")}
      </p>
    </SectionShell>
  );
}

// ---------------------------------------------------------------------------
// Billing section (NUM-1739)
// ---------------------------------------------------------------------------

const BILLING_STATUS_KEY: Record<BillingStatus, string> = {
  none: "statusNone",
  trialing: "statusTrialing",
  active: "statusActive",
  past_due: "statusPastDue",
  paused: "statusPaused",
  canceled: "statusCanceled",
};

/**
 * Subscription state + the two self-serve actions: a Paddle portal link
 * (card updates, invoices, VAT receipts) and cancellation.
 *
 * Reads GET /billing/subscription rather than currentUser.billing so a
 * user who just paid sees the truth without a full session refetch. Both
 * mutations are manager-only server-side (require_role("manager")); the
 * UI mirrors that rather than relying on it, so a rep is told why instead
 * of being handed a 403.
 */
function BillingSection({ visible }: { visible: boolean }) {
  const t = useTranslations("settings.billing");
  const locale = useLocale();
  const { authFetch, isManager, refetchMe } = useAuth();

  const [block, setBlock] = useState<BillingBlock | null>(null);
  const [config, setConfig] = useState<BillingConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  useAutoHideSuccess(Boolean(success), (v) => {
    if (!v) setSuccess(null);
  });

  const load = useRef<() => Promise<void>>(async () => {});
  load.current = async () => {
    setError(null);
    try {
      const [subRes, cfgRes] = await Promise.all([
        authFetch(`${API}/billing/subscription`),
        authFetch(`${API}/billing/config`),
      ]);
      if (!subRes.ok || !cfgRes.ok) throw new Error("billing load failed");
      const sub = await subRes.json();
      setBlock(sub.billing as BillingBlock);
      setConfig((await cfgRes.json()) as BillingConfig);
    } catch {
      // NUM-662: no mock fallback. An honest error beats invented state,
      // which here would mean showing someone a subscription they do not
      // have (or hiding one they are paying for).
      setError(t("loadError"));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load.current();
  }, []);

  function fmtDate(iso: string | null): string {
    if (!iso) return "-";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "-";
    return d.toLocaleDateString(locale, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }

  async function onCancel() {
    if (!block) return;
    const message =
      block.status === "trialing" ? t("cancelConfirmTrial") : t("cancelConfirm");
    if (!window.confirm(message)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await authFetch(`${API}/billing/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        // A trial has nothing paid for, so there is no period to honour;
        // anything else keeps the access the customer already bought.
        body: JSON.stringify({ immediately: block.status === "trialing" }),
      });
      if (!res.ok) throw new Error((await safeDetail(res)) ?? "cancel failed");
      const body = await res.json();
      setBlock(body.billing as BillingBlock);
      setSuccess(t("canceledSuccess"));
      // The gate keys off /auth/v2/me's billing block, so refresh it or
      // the user keeps full access in this tab until the next reload.
      await refetchMe();
    } catch {
      setError(t("actionError"));
    } finally {
      setBusy(false);
    }
  }

  async function onManage() {
    setBusy(true);
    setError(null);
    try {
      const res = await authFetch(`${API}/billing/portal`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      if (!res.ok) throw new Error("portal failed");
      const body = await res.json();
      if (typeof body?.url !== "string" || !body.url) throw new Error("no url");
      // Paddle portal sessions are short-lived, so navigate immediately
      // rather than rendering a link that may be dead by the time it is
      // clicked. noopener: the portal must not get a handle on this window.
      window.open(body.url, "_blank", "noopener,noreferrer");
    } catch {
      setError(t("actionError"));
    } finally {
      setBusy(false);
    }
  }

  const hasSubscription = Boolean(block && block.status !== "none");
  const canCancel =
    hasSubscription &&
    block !== null &&
    block.status !== "canceled" &&
    !block.cancel_scheduled_at;

  return (
    <SectionShell
      id="billing"
      icon={<CreditCard width={18} height={18} />}
      title={t("heading")}
      subtitle={t("subheading")}
    >
      <div className={visible ? "space-y-4" : "space-y-4"}>
        <Banner kind="error" show={Boolean(error)}>
          {error}
        </Banner>
        <Banner kind="success" show={Boolean(success)}>
          {success}
        </Banner>

        {loading ? (
          <p className="text-xs text-gray-500">...</p>
        ) : block ? (
          <>
            <dl className="divide-y divide-gray-100 rounded-md border border-gray-200">
              <Row label={t("statusLabel")}>
                {t(BILLING_STATUS_KEY[block.status])}
              </Row>
              <Row label={t("priceLabel")}>
                {t("pricePerSeat", {
                  price: formatPrice(block.price_cents, block.price_currency),
                })}
              </Row>
              {block.status === "trialing" && (
                <Row label={t("trialEndsLabel")}>
                  {fmtDate(block.trial_ends_at)}
                  {block.trial_days_remaining !== null && (
                    <span className="text-gray-500">
                      {" "}
                      ({t("trialEndsIn", { days: block.trial_days_remaining })})
                    </span>
                  )}
                </Row>
              )}
              {block.next_billed_at && !block.cancel_scheduled_at && (
                <Row label={t("nextBilledLabel")}>
                  {fmtDate(block.next_billed_at)}
                </Row>
              )}
              {block.cancel_scheduled_at && (
                <Row label={t("cancelScheduledLabel")}>
                  {fmtDate(block.cancel_scheduled_at)}
                </Row>
              )}
            </dl>

            {block.cancel_scheduled_at && (
              <p className="text-[11px] text-gray-500">
                {t("cancelScheduledNote")}
              </p>
            )}

            {/* Honest about the environment's posture: without this, a
                workspace with no subscription looks fine on staging purely
                because the gate is switched off. */}
            {block.enforced === false && (
              <p className="text-[11px] text-gray-500">{t("notEnforced")}</p>
            )}

            {config?.configured === false && (
              <p className="text-[11px] text-gray-500">{t("notConfigured")}</p>
            )}

            {!isManager ? (
              <p className="text-[11px] text-gray-500">{t("managerOnly")}</p>
            ) : (
              <div className="flex flex-col gap-2 pt-1 sm:flex-row">
                {hasSubscription && (
                  <button
                    type="button"
                    onClick={onManage}
                    disabled={busy}
                    className="bg-gray-900 text-white text-sm px-4 py-2 rounded-md font-medium hover:bg-gray-800 disabled:bg-gray-200 disabled:text-gray-400 disabled:cursor-not-allowed transition-colors"
                  >
                    {t("manageButton")}
                  </button>
                )}
                {canCancel && (
                  <button
                    type="button"
                    onClick={onCancel}
                    disabled={busy}
                    className="border border-gray-200 text-gray-700 text-sm px-4 py-2 rounded-md font-medium hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50 transition-colors"
                  >
                    {busy ? t("cancelPending") : t("cancelButton")}
                  </button>
                )}
              </div>
            )}

            {hasSubscription && isManager && (
              <p className="text-[11px] text-gray-500">{t("manageHint")}</p>
            )}
          </>
        ) : null}
      </div>
    </SectionShell>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 px-3 py-2">
      <dt className="text-xs font-medium text-gray-700">{label}</dt>
      <dd className="text-xs text-gray-900">{children}</dd>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Shared section primitives
// ---------------------------------------------------------------------------

function SectionShell({
  id,
  icon,
  title,
  subtitle,
  children,
}: {
  id: string;
  icon: ReactNode;
  title: string;
  subtitle: string;
  children: ReactNode;
}) {
  return (
    <section id={id} aria-labelledby={`${id}-heading`}>
      <header className="mb-5 flex items-center gap-2">
        <span className="text-gray-500">{icon}</span>
        <div>
          <h2 id={`${id}-heading`} className="text-base font-semibold text-gray-900">
            {title}
          </h2>
          <p className="text-xs text-gray-500 mt-0.5">{subtitle}</p>
        </div>
      </header>
      {children}
    </section>
  );
}

function Field({
  label,
  htmlFor,
  hint,
  children,
}: {
  label: string;
  htmlFor: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <div>
      <label htmlFor={htmlFor} className="block text-xs font-medium text-gray-700 mb-1.5">
        {label}
      </label>
      {children}
      {hint ? <p className="text-[11px] text-gray-500 mt-1">{hint}</p> : null}
    </div>
  );
}

function SaveRow({
  saving,
  dirty,
  saveLabel,
  savingLabel,
}: {
  saving: boolean;
  dirty: boolean;
  saveLabel: string;
  savingLabel: string;
}) {
  return (
    <div className="flex items-center gap-3 pt-1">
      <button
        type="submit"
        disabled={!dirty || saving}
        className="bg-gray-900 text-white text-sm px-4 py-2 rounded-md font-medium hover:bg-gray-800 disabled:bg-gray-200 disabled:text-gray-400 disabled:cursor-not-allowed transition-colors"
      >
        {saving ? savingLabel : saveLabel}
      </button>
    </div>
  );
}

function Banner({
  kind,
  show,
  children,
}: {
  kind: "success" | "error";
  show: boolean;
  children: ReactNode;
}) {
  if (!show || !children) return null;
  const styles =
    kind === "success"
      ? "bg-green-50 border-green-200 text-green-800"
      : "bg-red-50 border-red-200 text-red-800";
  return (
    <div
      role={kind === "error" ? "alert" : "status"}
      className={`flex items-start gap-2 px-3 py-2 border rounded-md text-xs ${styles}`}
    >
      {kind === "success" ? (
        <Check width={14} height={14} className="mt-0.5 shrink-0" />
      ) : null}
      <span>{children}</span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function useAutoHideSuccess(active: boolean, setActive: (v: boolean) => void) {
  // setActive is the React state setter — stable across renders, so listing
  // it as a dep does not re-fire the timer on each render.
  const setActiveRef = useRef(setActive);
  setActiveRef.current = setActive;
  useEffect(() => {
    if (!active) return;
    const id = window.setTimeout(() => setActiveRef.current(false), 4000);
    return () => window.clearTimeout(id);
  }, [active]);
}

async function safeDetail(res: Response): Promise<string | null> {
  try {
    const body = await res.json();
    if (typeof body?.detail === "string") return body.detail;
  } catch {
    /* no body or non-JSON */
  }
  return null;
}
