"use client";

import { useState, useEffect, FormEvent } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuth, homePathForUser } from "@/app/context/AuthContext";
import { useTranslations } from "next-intl";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";
import AuthBrandPanel from "@/components/AuthBrandPanel";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";
const GOOGLE_ENABLED = process.env.NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED === "true";

export default function LoginPage() {
  const { login, currentUser, initializing } = useAuth();
  const router = useRouter();
  const t = useTranslations("auth");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [showResend, setShowResend] = useState(false);
  const [resendLoading, setResendLoading] = useState(false);
  const [resendDone, setResendDone] = useState(false);
  const [resendError, setResendError] = useState("");
  // NUM-1349: set to the user's home path when login succeeds but their email
  // is unverified. Its presence flips the resend panel into an auto-opened
  // nudge with a non-blocking "continue anyway" link (allow-in-with-nudge).
  const [unverifiedHome, setUnverifiedHome] = useState<string | null>(null);

  // NUM-1477: /login must honor an existing session. AuthContext's mount-time
  // silent refresh populates `currentUser` in the background (this is how the
  // desktop Google flow signs in — it writes the refresh token and reloads),
  // but the login form never checked it, so a signed-in user was shown the form
  // and every successful sign-in looked like a failure. Once initialization is
  // done and a session exists, bounce to the user's home path.
  //
  // Exception: the NUM-1349 unverified-email nudge deliberately KEEPS a
  // just-logged-in user on this page (login() sets currentUser but skips its
  // redirect). `unverifiedHome` is set only in that case, so we suppress the
  // guard while it holds — the user drives their own "continue anyway" link.
  const sessionRedirectPending =
    !initializing && !!currentUser && !unverifiedHome;

  useEffect(() => {
    if (sessionRedirectPending && currentUser) {
      router.replace(homePathForUser(currentUser));
    }
  }, [sessionRedirectPending, currentUser, router]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const outcome = await login(email, password);
      // Login succeeded and stored a session; the email just isn't verified.
      // Don't drop into the app — auto-open the resend nudge instead. login()
      // already skipped its redirect for this case (NUM-1349).
      if (outcome.status === "unverified") {
        setUnverifiedHome(outcome.homePath);
        setShowResend(true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("invalidCredentials"));
    } finally {
      setLoading(false);
    }
  }

  async function handleGoogleSignIn() {
    setError("");
    // A failure starting the Google flow is never "wrong password" — it is a
    // transport/config problem, so it gets its own copy (NUM-1330 A3).
    try {
      const res = await fetch(`${API}/auth/google/start`, { method: "GET" });
      if (!res.ok) throw new Error(t("googleError"));
      const data = (await res.json()) as { auth_url?: string };
      if (!data.auth_url) throw new Error(t("googleError"));
      window.location.href = data.auth_url;
    } catch {
      setError(t("googleError"));
    }
  }

  // NUM-1330 A4: the verification-resend UI was only reachable from an
  // expired-link screen, so a user who never received (or lost) their link
  // had no way in. Offer an inline resend here, keyed off the email already
  // typed into the sign-in form. The endpoint is always-204 anti-enumeration,
  // so a non-2xx / throw is a real transport failure, not "no such account".
  async function handleResendVerification() {
    setResendError("");
    if (!email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setResendError(t("resendVerificationNeedsEmail"));
      return;
    }
    setResendLoading(true);
    try {
      const res = await fetch(`${API}/auth/resend-verification`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      if (!res.ok) {
        setResendError(t("resendFailed"));
        return;
      }
      setResendDone(true);
    } catch {
      setResendError(t("resendFailed"));
    } finally {
      setResendLoading(false);
    }
  }

  // No form flash: while the silent refresh is still resolving, or once it has
  // resolved to a session we're about to redirect away from, render nothing
  // (same gate the (app)/(meet) layouts use). The logged-out path falls through
  // to the form as soon as `initializing` clears with no session.
  if (initializing || sessionRedirectPending) return null;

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
        className={`space-y-3.5 ${GOOGLE_ENABLED ? "" : "mt-5"}`}
      >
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
            onChange={(e) => setEmail(e.target.value)}
            required
            autoComplete="email"
            className="w-full rounded-md border border-[#e8e2d6] bg-white px-3 py-2 text-sm text-[#1b1814] placeholder:text-[#a09488] focus:border-[#b07540] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
            placeholder="you@example.com"
          />
        </div>

        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <label className="block text-sm text-[#6b6358]" htmlFor="password">
              {t("password")}
            </label>
            <Link
              href="/reset-password"
              className="text-xs font-medium text-[#b07540] transition-colors hover:text-[#8e5d31]"
            >
              {t("forgotPassword")}
            </Link>
          </div>
          <input
            id="password"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            autoComplete="current-password"
            className="w-full rounded-md border border-[#e8e2d6] bg-white px-3 py-2 text-sm text-[#1b1814] placeholder:text-[#a09488] focus:border-[#b07540] focus:outline-none focus:ring-1 focus:ring-[#b07540]"
          />
        </div>

        {error && <p className="text-sm text-red-500">{error}</p>}

        <button
          type="submit"
          disabled={loading}
          className="w-full rounded-md bg-[#1b1814] px-3 py-2.5 text-sm font-medium text-white transition-colors hover:bg-[#0f0d0a] disabled:opacity-50"
        >
          {loading ? t("signingIn") : t("signIn")}
        </button>
      </form>

      <div className="mt-4 text-sm">
        {unverifiedHome ? (
          // NUM-1349: login succeeded but the email is unverified. Auto-open
          // the resend nudge and always keep a "continue anyway" path so the
          // user is never locked out (allow-in-with-nudge policy).
          <div className="space-y-1.5">
            <p className="text-[#6b6358]">
              {resendDone
                ? t("resendVerificationSent")
                : t("unverifiedNudgePrompt")}
            </p>
            {!resendDone && (
              <button
                type="button"
                onClick={handleResendVerification}
                disabled={resendLoading}
                className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31] disabled:opacity-50"
              >
                {resendLoading
                  ? t("resendVerificationSending")
                  : t("resendVerificationCta")}
              </button>
            )}
            {resendError && (
              <p className="text-red-500" role="alert">
                {resendError}
              </p>
            )}
            <button
              type="button"
              onClick={() => router.push(unverifiedHome)}
              className="block font-medium text-[#6b6358] underline underline-offset-2 transition-colors hover:text-[#1b1814]"
            >
              {t("unverifiedNudgeContinue")}
            </button>
          </div>
        ) : resendDone ? (
          <p className="text-[#6b6358]">{t("resendVerificationSent")}</p>
        ) : showResend ? (
          <div className="space-y-1.5">
            <p className="text-[#6b6358]">{t("resendVerificationPrompt")}</p>
            <button
              type="button"
              onClick={handleResendVerification}
              disabled={resendLoading}
              className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31] disabled:opacity-50"
            >
              {resendLoading
                ? t("resendVerificationSending")
                : t("resendVerificationCta")}
            </button>
            {resendError && (
              <p className="text-red-500" role="alert">
                {resendError}
              </p>
            )}
          </div>
        ) : (
          <button
            type="button"
            onClick={() => setShowResend(true)}
            className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31]"
          >
            {t("resendVerificationLink")}
          </button>
        )}
      </div>

      <p className="mt-4 flex items-center justify-between text-sm text-[#6b6358]">
        <span>{t("noAccount")}</span>
        <Link
          href="/signup"
          className="font-medium text-[#b07540] transition-colors hover:text-[#8e5d31]"
        >
          {t("register")}
        </Link>
      </p>
    </AuthShell>
  );
}
