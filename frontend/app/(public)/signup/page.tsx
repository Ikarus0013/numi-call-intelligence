"use client";

import { useState, FormEvent, useEffect, useMemo, useRef } from "react";
import Link from "next/link";
import { useTranslations, useLocale } from "next-intl";
import zxcvbn from "zxcvbn";

import { capture } from "@/app/lib/posthog";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";
import AuthBrandPanel from "@/components/AuthBrandPanel";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";
const GOOGLE_ENABLED = process.env.NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED === "true";
const RESEND_COOLDOWN_S = 60;
const PRIVACY_URL_EN = "https://www.numigtm.com/legal/privacy";
const PRIVACY_URL_DE = "https://www.numigtm.com/legal/privacy-de";
const TERMS_URL_EN = "https://www.numigtm.com/legal/terms";
const TERMS_URL_DE = "https://www.numigtm.com/legal/terms-de";

type Step = "form" | "check-email";
type FieldErrors = { email?: string; password?: string };

const STRENGTH_COLORS = [
  "bg-red-500",
  "bg-red-500",
  "bg-orange-400",
  "bg-green-500",
  "bg-green-500",
];
const STRENGTH_TEXT_COLORS = [
  "text-red-500",
  "text-red-500",
  "text-orange-500",
  "text-green-600",
  "text-green-600",
];

export default function SignupPage() {
  const t = useTranslations("signup");
  const locale = useLocale();
  const privacyUrl = locale === "de" ? PRIVACY_URL_DE : PRIVACY_URL_EN;
  const termsUrl = locale === "de" ? TERMS_URL_DE : TERMS_URL_EN;
  const [step, setStep] = useState<Step>("form");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [loading, setLoading] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const [resendSent, setResendSent] = useState(false);
  const [resendLoading, setResendLoading] = useState(false);
  // NUM-1444: "open" | "invite_only" | "unknown" — stamped onto signup events
  // so the open-beta cohort is segmentable from the prior invite cohort.
  const signupModeRef = useRef<string>("unknown");
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const pwScore = useMemo(() => {
    if (!password) return 0;
    return zxcvbn(password, [email, name].filter(Boolean)).score;
  }, [password, email, name]);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, []);

  const startedRef = useRef(false);
  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;
    // Resolve the live signup mode first so signup_started carries it. Never
    // let a failed/slow status call swallow the event — fall back to "unknown".
    fetch(`${API}/auth/signup/status`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d: { mode?: string } | null) => {
        signupModeRef.current = d?.mode ?? "unknown";
      })
      .catch(() => {})
      .finally(() => {
        capture("signup_started", { locale, signup_mode: signupModeRef.current });
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function startCooldown() {
    if (timerRef.current) clearInterval(timerRef.current);
    setCooldown(RESEND_COOLDOWN_S);
    timerRef.current = setInterval(() => {
      setCooldown((prev) => {
        if (prev <= 1) {
          clearInterval(timerRef.current!);
          timerRef.current = null;
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
  }

  function validate(): FieldErrors {
    const errors: FieldErrors = {};
    if (!email) {
      errors.email = t("emailRequired");
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      errors.email = t("emailInvalid");
    }
    if (!password) {
      errors.password = t("passwordRequired");
    } else if (pwScore < 3) {
      errors.password = t("passwordStrengthRequired");
    }
    return errors;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");

    const errors = validate();
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      return;
    }
    setFieldErrors({});
    setLoading(true);

    const emailDomain = email.includes("@") ? email.split("@")[1].toLowerCase() : "";
    capture("signup_submitted", {
      email_domain: emailDomain,
      locale,
      signup_mode: signupModeRef.current,
    });

    try {
      const res = await fetch(`${API}/auth/signup`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email,
          password,
          name: name || undefined,
        }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error((data as { detail?: string }).detail ?? t("errorGeneric"));
      }
      setStep("check-email");
      startCooldown();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errorGeneric"));
    } finally {
      setLoading(false);
    }
  }

  async function handleResend() {
    if (cooldown > 0 || resendLoading) return;
    setResendLoading(true);
    setResendSent(false);
    try {
      await fetch(`${API}/auth/resend-verification`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
    } catch {
      // silent — anti-enumeration, always treat as sent
    } finally {
      setResendSent(true);
      startCooldown();
      setResendLoading(false);
    }
  }

  async function handleGoogleSignIn() {
    setError("");
    try {
      const res = await fetch(`${API}/auth/google/start`, { method: "GET" });
      if (!res.ok) throw new Error(t("errorGeneric"));
      const data = (await res.json()) as { auth_url?: string };
      if (!data.auth_url) throw new Error(t("errorGeneric"));
      window.location.href = data.auth_url;
    } catch (err) {
      setError(err instanceof Error ? err.message : t("errorGeneric"));
    }
  }

  if (step === "check-email") {
    return (
      <AuthShell
        topSlot={<AuthLocaleToggle />}
        brandPanel={<AuthBrandPanel />}
      >
        <p className="mb-2.5 font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[#b07540]">
          {t("checkEmailEyebrow")}
        </p>
        <h1 className="text-[22px] font-semibold leading-[1.2] tracking-tight text-[#1b1814]">
          {t("checkEmailTitle")}
        </h1>
        <p className="mt-1.5 text-sm leading-relaxed text-[#6b6358]">
          {t("checkEmailBody", { email })}
        </p>

        <div className="mt-5 rounded-lg border border-[#e8e2d6] bg-[#f3f0eb] p-4">
          <div className="mb-2 flex items-center gap-2.5">
            <div
              aria-hidden="true"
              className="grid h-6 w-6 place-items-center rounded-md bg-[#1b1814] font-mono text-[11px] font-semibold text-white"
            >
              N
            </div>
            <div className="text-[13px] font-medium text-[#1b1814]">
              Numi · noreply@numigtm.com
            </div>
          </div>
          <p className="text-[13px] leading-relaxed text-[#6b6358]">
            {t("checkEmailBody", { email })}
          </p>
        </div>

        <div className="mt-4 space-y-3">
          <button
            onClick={handleResend}
            disabled={cooldown > 0 || resendLoading}
            aria-live="polite"
            aria-label={
              cooldown > 0
                ? t("resendCooldown", { seconds: cooldown })
                : t("resend")
            }
            className="w-full rounded-md border border-[#e8e2d6] bg-white px-3 py-2.5 text-sm font-medium text-[#1b1814] transition-colors hover:bg-[#f3f0eb] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {resendSent && cooldown > 0
              ? t("resendSent")
              : cooldown > 0
                ? t("resendCooldown", { seconds: cooldown })
                : resendLoading
                  ? "…"
                  : t("resend")}
          </button>

          <p className="flex items-center justify-between text-sm text-[#6b6358]">
            <span>{t("alreadyHaveAccount")}</span>
            <Link
              href="/login"
              className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31]"
            >
              {t("signIn")}
            </Link>
          </p>
        </div>
      </AuthShell>
    );
  }

  const pwFilled = password.length > 0;
  const strengthLabel = !pwFilled
    ? ""
    : pwScore <= 1
      ? t("passwordStrengthWeak")
      : pwScore === 2
        ? t("passwordStrengthFair")
        : pwScore === 3
          ? t("passwordStrengthGood")
          : t("passwordStrengthStrong");
  const strengthColor = pwFilled ? STRENGTH_COLORS[pwScore] : "bg-[#e8e2d6]";
  const strengthTextColor = pwFilled ? STRENGTH_TEXT_COLORS[pwScore] : "";

  return (
    <AuthShell
      topSlot={<AuthLocaleToggle />}
      brandPanel={<AuthBrandPanel />}
    >
      <p className="mb-2.5 font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-[#b07540]">
        {t("eyebrow")}
      </p>
      <h1 className="text-[22px] font-semibold leading-[1.2] tracking-tight text-[#1b1814]">
        {t("title")}
      </h1>
      <p className="mt-1.5 text-sm leading-relaxed text-[#6b6358]">
        {t("subtitle")}
      </p>

      {GOOGLE_ENABLED && (
        <>
          <button
            type="button"
            onClick={handleGoogleSignIn}
            className="mt-5 flex w-full items-center justify-center gap-2 rounded-md border border-[#e8e2d6] bg-white px-3 py-2.5 text-sm font-medium text-[#1b1814] transition-colors hover:bg-[#f3f0eb]"
          >
            <svg
              width="16"
              height="16"
              viewBox="0 0 18 18"
              aria-hidden="true"
              focusable="false"
            >
              <path
                d="M17.64 9.2c0-.637-.057-1.251-.164-1.84H9v3.481h4.844a4.14 4.14 0 0 1-1.796 2.716v2.259h2.908c1.702-1.567 2.684-3.875 2.684-6.615z"
                fill="#4285F4"
              />
              <path
                d="M9 18c2.43 0 4.467-.806 5.956-2.18l-2.908-2.259c-.806.54-1.837.86-3.048.86-2.344 0-4.328-1.584-5.036-3.711H.957v2.332A8.997 8.997 0 0 0 9 18z"
                fill="#34A853"
              />
              <path
                d="M3.964 10.71A5.41 5.41 0 0 1 3.682 9c0-.593.102-1.17.282-1.71V4.958H.957A8.996 8.996 0 0 0 0 9c0 1.452.348 2.827.957 4.042l3.007-2.332z"
                fill="#FBBC05"
              />
              <path
                d="M9 3.58c1.321 0 2.508.454 3.44 1.345l2.582-2.58C13.463.891 11.426 0 9 0A8.997 8.997 0 0 0 .957 4.958L3.964 7.29C4.672 5.163 6.656 3.58 9 3.58z"
                fill="#EA4335"
              />
            </svg>
            {t("continueWithGoogle")}
          </button>
          <div className="relative my-4" aria-hidden="true">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-[#e8e2d6]" />
            </div>
            <div className="relative flex justify-center">
              <span className="bg-[#fafaf8] px-3 font-mono text-[10px] uppercase tracking-[0.16em] text-[#a09488]">
                {t("orSeparator")}
              </span>
            </div>
          </div>
        </>
      )}

      <form
        onSubmit={handleSubmit}
        noValidate
        className={`space-y-3.5 ${GOOGLE_ENABLED ? "" : "mt-5"}`}
      >
        <div>
          <label
            className="mb-1.5 block text-sm text-[#6b6358]"
            htmlFor="name"
          >
            {t("name")}{" "}
            <span className="text-xs text-[#a09488]" aria-hidden="true">
              {t("nameOptional")}
            </span>
          </label>
          <input
            id="name"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            autoComplete="name"
            className="w-full rounded-md border border-[#e8e2d6] bg-white px-3 py-2 text-sm text-[#1b1814] placeholder:text-[#a09488] focus:border-[#b07540] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
            placeholder={t("namePlaceholder")}
          />
        </div>

        <div>
          <label
            className="mb-1.5 block text-sm text-[#6b6358]"
            htmlFor="email"
          >
            {t("email")}
          </label>
          <input
            id="email"
            type="email"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              if (fieldErrors.email)
                setFieldErrors((prev) => ({ ...prev, email: undefined }));
            }}
            required
            autoComplete="email"
            aria-invalid={!!fieldErrors.email || undefined}
            aria-describedby={fieldErrors.email ? "email-error" : undefined}
            className={`w-full rounded-md border bg-white px-3 py-2 text-sm text-[#1b1814] placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540] ${
              fieldErrors.email ? "border-red-400" : "border-[#e8e2d6] focus:border-[#b07540]"
            }`}
            placeholder="you@example.com"
          />
          {fieldErrors.email && (
            <p
              id="email-error"
              className="mt-1 text-xs text-red-500"
              role="alert"
            >
              {fieldErrors.email}
            </p>
          )}
        </div>

        <div>
          <label
            className="mb-1.5 block text-sm text-[#6b6358]"
            htmlFor="password"
          >
            {t("password")}
          </label>
          <input
            id="password"
            type="password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              if (fieldErrors.password)
                setFieldErrors((prev) => ({ ...prev, password: undefined }));
            }}
            required
            autoComplete="new-password"
            aria-invalid={!!fieldErrors.password || undefined}
            aria-describedby={[
              pwFilled ? "pw-strength" : "",
              fieldErrors.password ? "password-error" : "",
            ]
              .filter(Boolean)
              .join(" ") || undefined}
            className={`w-full rounded-md border bg-white px-3 py-2 text-sm text-[#1b1814] placeholder:text-[#a09488] focus:outline-none focus:ring-1 focus:ring-[#b07540] ${
              fieldErrors.password ? "border-red-400" : "border-[#e8e2d6] focus:border-[#b07540]"
            }`}
            placeholder={t("passwordPlaceholder")}
          />
          {pwFilled && (
            <div className="mt-1.5" id="pw-strength">
              <div
                role="meter"
                aria-valuenow={pwScore}
                aria-valuemin={0}
                aria-valuemax={4}
                aria-label={`${t("passwordStrengthLabel")}: ${strengthLabel}`}
                className="flex gap-1"
              >
                {[0, 1, 2, 3].map((i) => (
                  <div
                    key={i}
                    className={`h-1 flex-1 rounded-full transition-colors ${
                      i < pwScore ? strengthColor : "bg-[#e8e2d6]"
                    }`}
                  />
                ))}
              </div>
              <p
                className={`mt-1 text-xs ${strengthTextColor}`}
                aria-hidden="true"
              >
                {strengthLabel}
              </p>
            </div>
          )}
          {fieldErrors.password && (
            <p
              id="password-error"
              className="mt-1 text-xs text-red-500"
              role="alert"
            >
              {fieldErrors.password}
            </p>
          )}
        </div>

        {error && (
          <p className="text-sm text-red-500" role="alert">
            {error}
          </p>
        )}

        <button
          type="submit"
          disabled={loading}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-50"
        >
          {loading ? t("creating") : t("createAccount")}
        </button>
      </form>

      <p className="mt-3.5 flex items-center justify-between text-sm text-[#6b6358]">
        <span>{t("alreadyHaveAccount")}</span>
        <Link
          href="/login"
          className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31]"
        >
          {t("signIn")}
        </Link>
      </p>

      <p className="mt-3 text-[11px] leading-relaxed text-[#a09488]">
        {t.rich("legalNotice", {
          terms: (chunks) => (
            <a
              href={termsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="underline transition-colors hover:text-[#6b6358]"
            >
              {chunks}
            </a>
          ),
          privacy: (chunks) => (
            <a
              href={privacyUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="underline transition-colors hover:text-[#6b6358]"
            >
              {chunks}
            </a>
          ),
        })}
      </p>

      <p className="mt-1.5 text-[11px] leading-relaxed text-[#a09488]">
        {t("productEmailsNotice")}
      </p>
    </AuthShell>
  );
}
