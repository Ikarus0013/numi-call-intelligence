"use client";

import { Suspense, useEffect, useRef, useState, FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";
const RESEND_COOLDOWN_S = 60;

type State = "verifying" | "success" | "expired" | "used" | "invalid";

function VerifyEmailInner() {
  const t = useTranslations("verifyEmail");
  const router = useRouter();
  const searchParams = useSearchParams();
  const token = searchParams.get("token");

  const [state, setState] = useState<State>("verifying");
  const [resendEmail, setResendEmail] = useState("");
  const [resendEmailError, setResendEmailError] = useState("");
  const [resendError, setResendError] = useState("");
  const [resendLoading, setResendLoading] = useState(false);
  const [resendDone, setResendDone] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const didRun = useRef(false);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, []);

  useEffect(() => {
    if (didRun.current) return;
    didRun.current = true;

    if (!token) {
      setState("invalid");
      return;
    }

    (async () => {
      try {
        const res = await fetch(`${API}/auth/verify-email`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token }),
        });

        if (res.ok) {
          const data = await res.json().catch(() => ({}));
          if (data.onboarding_token) {
            sessionStorage.setItem("onboarding_token", data.onboarding_token);
            // Hold the spinner while the wizard takes over; the success
            // screen is only for the no-token path below.
            router.replace("/onboarding");
            return;
          }
          // Email is verified, but the server returned no onboarding token
          // (already-provisioned account, or a proxy that stripped the body).
          // Redirecting to /onboarding here would bounce an anonymous visitor
          // straight to /login with no session and no reason (NUM-1330 A1).
          // Show an explicit next step instead of the dead end.
          setState("success");
          return;
        }

        const data = await res.json().catch(() => ({}));
        const detail: string = (data as { detail?: string }).detail ?? "";

        if (detail.includes("has expired")) {
          setState("expired");
        } else if (detail.includes("already been used")) {
          setState("used");
        } else {
          setState("invalid");
        }
      } catch {
        setState("invalid");
      }
    })();
  }, [token, router]);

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

  async function handleResend(e: FormEvent) {
    e.preventDefault();
    setResendEmailError("");
    setResendError("");

    if (!resendEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(resendEmail)) {
      setResendEmailError(t("resendEmailInvalid"));
      return;
    }

    setResendLoading(true);
    try {
      const res = await fetch(`${API}/auth/resend-verification`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: resendEmail }),
      });
      // The endpoint always returns 204 regardless of whether the address
      // exists (anti-enumeration), so a 2xx is the only real success. A 5xx
      // or network throw is a genuine transport failure — surface it instead
      // of falsely claiming the link was sent (NUM-1330 A2).
      if (!res.ok) {
        setResendError(t("resendFailed"));
        return;
      }
      setResendDone(true);
      startCooldown();
    } catch {
      setResendError(t("resendFailed"));
    } finally {
      setResendLoading(false);
    }
  }

  return (
    <AuthShell align="center" topSlot={<AuthLocaleToggle />}>
      <div className="w-full text-center">
        {state === "verifying" && (
          <>
            <div
              className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4"
              role="status"
              aria-label={t("verifying")}
            />
            <p className="text-gray-600 text-sm">{t("verifying")}</p>
          </>
        )}

        {state === "success" && (
          <>
            <div
              className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-green-50 mb-4"
              aria-hidden="true"
            >
              <svg
                width="28"
                height="28"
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
            <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
              {t("successTitle")}
            </h1>
            <p className="text-gray-500 text-sm mb-6">{t("successBody")}</p>
            <Link
              href="/login"
              className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
            >
              {t("signIn")}
            </Link>
          </>
        )}

        {state === "expired" && (
          <>
            <div
              className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-orange-50 mb-4"
              aria-hidden="true"
            >
              <svg
                width="28"
                height="28"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="text-orange-500"
              >
                <circle cx="12" cy="12" r="10" />
                <polyline points="12 6 12 12 16 14" />
              </svg>
            </div>
            <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
              {t("expiredTitle")}
            </h1>
            <p className="text-gray-500 text-sm mb-6">{t("expiredBody")}</p>

            {resendDone ? (
              <p className="text-green-600 text-sm font-medium">
                {t("resendLinkSent")}
              </p>
            ) : (
              <form onSubmit={handleResend} noValidate className="text-left space-y-3">
                <div>
                  <label
                    className="block text-sm text-gray-600 mb-1.5"
                    htmlFor="resend-email"
                  >
                    {t("resendEmailLabel")}
                  </label>
                  <input
                    id="resend-email"
                    type="email"
                    value={resendEmail}
                    onChange={(e) => {
                      setResendEmail(e.target.value);
                      if (resendEmailError) setResendEmailError("");
                    }}
                    required
                    autoComplete="email"
                    aria-invalid={!!resendEmailError || undefined}
                    aria-describedby={
                      resendEmailError ? "resend-email-error" : undefined
                    }
                    className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                      resendEmailError ? "border-red-400" : "border-gray-200"
                    }`}
                    placeholder="you@example.com"
                  />
                  {resendEmailError && (
                    <p
                      id="resend-email-error"
                      className="mt-1 text-xs text-red-500"
                      role="alert"
                    >
                      {resendEmailError}
                    </p>
                  )}
                </div>
                <button
                  type="submit"
                  disabled={resendLoading || cooldown > 0}
                  className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
                >
                  {resendLoading
                    ? t("resendingLink")
                    : cooldown > 0
                      ? t("resendCooldown", { seconds: cooldown })
                      : t("resendLink")}
                </button>
                {resendError && (
                  <p className="text-sm text-red-500" role="alert">
                    {resendError}
                  </p>
                )}
              </form>
            )}

            <p className="mt-4 text-sm text-gray-500">
              <Link
                href="/login"
                className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
              >
                {t("backToLogin")}
              </Link>
            </p>
          </>
        )}

        {state === "used" && (
          <>
            <div
              className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-blue-50 mb-4"
              aria-hidden="true"
            >
              <svg
                width="28"
                height="28"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="text-blue-600"
              >
                <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" />
                <polyline points="22 4 12 14.01 9 11.01" />
              </svg>
            </div>
            <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
              {t("usedTitle")}
            </h1>
            <p className="text-gray-500 text-sm mb-6">{t("usedBody")}</p>
            <Link
              href="/login"
              className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
            >
              {t("signIn")}
            </Link>
          </>
        )}

        {state === "invalid" && (
          <>
            <div
              className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-red-50 mb-4"
              aria-hidden="true"
            >
              <svg
                width="28"
                height="28"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="text-red-500"
              >
                <circle cx="12" cy="12" r="10" />
                <line x1="15" y1="9" x2="9" y2="15" />
                <line x1="9" y1="9" x2="15" y2="15" />
              </svg>
            </div>
            <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
              {t("invalidTitle")}
            </h1>
            <p className="text-gray-500 text-sm mb-6">{t("invalidBody")}</p>
            <Link
              href="/signup"
              className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
            >
              {t("signUp")}
            </Link>
            <p className="mt-3 text-sm text-gray-500">
              <Link
                href="/login"
                className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
              >
                {t("backToLogin")}
              </Link>
            </p>
          </>
        )}
      </div>
    </AuthShell>
  );
}

function VerifyingFallback() {
  return (
    <AuthShell align="center">
      <div className="w-full text-center">
        <div className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4" />
      </div>
    </AuthShell>
  );
}

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={<VerifyingFallback />}>
      <VerifyEmailInner />
    </Suspense>
  );
}
