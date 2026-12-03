"use client";

import { useState, FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";

type RequestStep = "form" | "sent";
type ConfirmStep = "form" | "done" | "error";

// ---------------------------------------------------------------------------
// Request-reset view (no ?token)
// ---------------------------------------------------------------------------
function RequestResetView() {
  const t = useTranslations("resetPassword");
  const [email, setEmail] = useState("");
  const [step, setStep] = useState<RequestStep>("form");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    try {
      // Always 204 — no enumeration, so we always show "check your email"
      await fetch(`${API}/auth/password/reset/request`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      setStep("sent");
    } finally {
      setLoading(false);
    }
  }

  if (step === "sent") {
    return (
      <div className="text-center">
        <div className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-blue-50 mb-4">
          <svg
            width="28"
            height="28"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            className="text-blue-600"
          >
            <path d="M3 8l7.89 5.26a2 2 0 0 0 2.22 0L21 8M5 19h14a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2z" />
          </svg>
        </div>
        <h2 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
          {t("checkEmailTitle")}
        </h2>
        <p className="text-gray-500 text-sm mb-6">{t("checkEmailBody")}</p>
        <Link
          href="/login"
          className="text-sm text-blue-600 hover:text-blue-500 font-medium transition-colors"
        >
          {t("backToLogin")}
        </Link>
      </div>
    );
  }

  return (
    <>
      <div className="mb-8">
        <h1 className="text-gray-900 text-2xl font-semibold tracking-tight">
          {t("requestTitle")}
        </h1>
        <p className="text-gray-500 text-sm mt-1">{t("requestSubtitle")}</p>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-gray-600 mb-1.5" htmlFor="email">
            {t("email")}
          </label>
          <input
            id="email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoComplete="email"
            className="w-full bg-white border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500"
            placeholder="you@example.com"
          />
        </div>

        <button
          type="submit"
          disabled={loading}
          className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
        >
          {loading ? t("sending") : t("sendResetLink")}
        </button>
      </form>

      <p className="mt-4 text-center text-sm text-gray-500">
        <Link
          href="/login"
          className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
        >
          {t("backToLogin")}
        </Link>
      </p>
    </>
  );
}

// ---------------------------------------------------------------------------
// Confirm-reset view (?token present)
// ---------------------------------------------------------------------------
function ConfirmResetView({ token }: { token: string }) {
  const t = useTranslations("resetPassword");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [step, setStep] = useState<ConfirmStep>("form");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (password !== confirm) {
      setError(t("passwordMismatch"));
      return;
    }
    setError("");
    setLoading(true);
    try {
      const res = await fetch(`${API}/auth/password/reset/confirm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, new_password: password }),
      });
      if (res.ok) {
        setStep("done");
      } else {
        const data = await res.json().catch(() => ({}));
        setError((data as { detail?: string }).detail ?? t("errorGeneric"));
        setStep("error");
      }
    } catch {
      setError(t("errorGeneric"));
      setStep("error");
    } finally {
      setLoading(false);
    }
  }

  if (step === "done") {
    return (
      <div className="text-center">
        <div className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-green-50 mb-4">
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
        <h2 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
          {t("successTitle")}
        </h2>
        <p className="text-gray-500 text-sm mb-6">{t("successBody")}</p>
        <Link
          href="/login"
          className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
        >
          {t("signIn")}
        </Link>
      </div>
    );
  }

  if (step === "error") {
    return (
      <div className="text-center">
        <p className="text-red-500 text-sm mb-4">{error}</p>
        <Link
          href="/reset-password"
          className="text-sm text-blue-600 hover:text-blue-500 font-medium transition-colors"
        >
          {t("tryAgain")}
        </Link>
      </div>
    );
  }

  return (
    <>
      <div className="mb-8">
        <h1 className="text-gray-900 text-2xl font-semibold tracking-tight">
          {t("confirmTitle")}
        </h1>
        <p className="text-gray-500 text-sm mt-1">{t("confirmSubtitle")}</p>
      </div>

      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="block text-sm text-gray-600 mb-1.5" htmlFor="password">
            {t("newPassword")}
          </label>
          <input
            id="password"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={12}
            autoComplete="new-password"
            className="w-full bg-white border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500"
          />
        </div>

        <div>
          <label className="block text-sm text-gray-600 mb-1.5" htmlFor="confirm">
            {t("confirmPassword")}
          </label>
          <input
            id="confirm"
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            required
            minLength={12}
            autoComplete="new-password"
            className="w-full bg-white border border-gray-200 text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500"
          />
        </div>

        {error && <p className="text-red-500 text-sm">{error}</p>}

        <button
          type="submit"
          disabled={loading}
          className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
        >
          {loading ? t("saving") : t("setPassword")}
        </button>
      </form>
    </>
  );
}

// ---------------------------------------------------------------------------
// Page entry — dispatches based on ?token param
// ---------------------------------------------------------------------------
export default function ResetPasswordPage() {
  const searchParams = useSearchParams();
  const token = searchParams.get("token");

  return (
    <AuthShell topSlot={<AuthLocaleToggle />}>
      {token ? <ConfirmResetView token={token} /> : <RequestResetView />}
    </AuthShell>
  );
}
