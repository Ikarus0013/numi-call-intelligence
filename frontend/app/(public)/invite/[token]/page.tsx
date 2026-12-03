"use client";

import { useEffect, useMemo, useRef, useState, FormEvent } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { useTranslations } from "next-intl";
import zxcvbn from "zxcvbn";
import { useAuth, homePathForUser } from "@/app/context/AuthContext";
import AuthShell from "@/components/AuthShell";
import { AuthLocaleToggle } from "@/components/AuthLocaleToggle";

const API = process.env.NEXT_PUBLIC_API_URL ?? "";
const GOOGLE_ENABLED = process.env.NEXT_PUBLIC_GOOGLE_OAUTH_ENABLED === "true";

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

type LoadState = "loading" | "loaded" | "invalid" | "expired" | "network-error";

type InviteDetails = {
  workspace_name: string;
  inviter_name: string;
  email: string;
};

type FieldErrors = { name?: string; password?: string };

export default function InviteAcceptPage() {
  const t = useTranslations("invite");
  const router = useRouter();
  const { token } = useParams<{ token: string }>();
  const { bootstrapSession } = useAuth();

  const [loadState, setLoadState] = useState<LoadState>("loading");
  const [invite, setInvite] = useState<InviteDetails | null>(null);

  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [error, setError] = useState("");
  const [emailExists, setEmailExists] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);

  const didFetch = useRef(false);

  const pwScore = useMemo(() => {
    if (!password) return 0;
    const inputs = [name, invite?.email].filter(Boolean) as string[];
    return zxcvbn(password, inputs).score;
  }, [password, name, invite?.email]);

  useEffect(() => {
    if (didFetch.current) return;
    didFetch.current = true;

    (async () => {
      try {
        const res = await fetch(
          `${API}/api/invites/${encodeURIComponent(token)}`,
        );
        if (res.ok) {
          const data: InviteDetails = await res.json();
          setInvite(data);
          setLoadState("loaded");
          return;
        }
        const data = await res.json().catch(() => ({}));
        const detail: string = (data as { detail?: string }).detail ?? "";
        setLoadState(detail.toLowerCase().includes("expir") ? "expired" : "invalid");
      } catch {
        setLoadState("network-error");
      }
    })();
  }, [token]);

  async function handleGoogleSignIn() {
    if (googleLoading || submitting) return;
    setError("");
    setEmailExists(false);
    setGoogleLoading(true);
    try {
      const res = await fetch(`${API}/auth/google/start`);
      if (!res.ok) throw new Error("start_failed");
      const { auth_url }: { auth_url: string } = await res.json();
      window.location.href = auth_url;
    } catch {
      setError(t("errorGeneric"));
      setGoogleLoading(false);
    }
  }

  function validate(): FieldErrors {
    const errs: FieldErrors = {};
    if (!name.trim()) errs.name = t("nameRequired");
    if (!password) {
      errs.password = t("passwordRequired");
    } else if (pwScore < 3) {
      errs.password = t("passwordStrengthRequired");
    }
    return errs;
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setEmailExists(false);

    const errs = validate();
    if (Object.keys(errs).length > 0) {
      setFieldErrors(errs);
      return;
    }
    setFieldErrors({});
    setSubmitting(true);

    try {
      const res = await fetch(
        `${API}/api/invites/${encodeURIComponent(token)}/accept`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password, name: name.trim() }),
        },
      );

      if (res.ok) {
        const data = await res.json();
        let user;
        try {
          user = await bootstrapSession(data.access_token, data.refresh_token);
        } catch {
          setError(t("errorGeneric"));
          return;
        }
        // NUM-1166: route by productMode so someone invited into a meeting
        // workspace lands in the (meet) shell, not the sales dashboard/calls.
        router.push(homePathForUser(user));
        return;
      }

      const data = await res.json().catch(() => ({}));
      const detail: string = (data as { detail?: string }).detail ?? "";

      if (res.status === 422) {
        setFieldErrors({ password: detail || t("passwordStrengthRequired") });
      } else if (res.status === 409) {
        setEmailExists(true);
        setError(t("errorEmailExists"));
      } else if (res.status === 404) {
        setLoadState("invalid");
      } else {
        setError(detail || t("errorGeneric"));
      }
    } catch {
      setError(t("errorGeneric"));
    } finally {
      setSubmitting(false);
    }
  }

  if (loadState === "loading") {
    return (
      <AuthShell align="center">
        <div className="w-full text-center">
          <div
            className="inline-block w-8 h-8 rounded-full border-2 border-blue-600 border-t-transparent animate-spin mb-4"
            role="status"
            aria-label={t("loadingTitle")}
          />
          <p className="text-gray-600 text-sm">{t("loadingTitle")}</p>
        </div>
      </AuthShell>
    );
  }

  if (loadState !== "loaded") {
    const isExpired = loadState === "expired";

    return (
      <AuthShell align="center" topSlot={<AuthLocaleToggle />}>
        <div className="w-full text-center">
          <div
            className={`inline-flex items-center justify-center w-14 h-14 rounded-full mb-4 ${
              isExpired ? "bg-orange-50" : "bg-red-50"
            }`}
            aria-hidden="true"
          >
            {isExpired ? (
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
            ) : (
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
            )}
          </div>
          <h1 className="text-gray-900 text-xl font-semibold tracking-tight mb-2">
            {loadState === "expired"
              ? t("expiredTitle")
              : loadState === "network-error"
                ? t("networkErrorTitle")
                : t("invalidTitle")}
          </h1>
          <p className="text-gray-500 text-sm mb-6">
            {loadState === "expired"
              ? t("expiredBody")
              : loadState === "network-error"
                ? t("networkErrorBody")
                : t("invalidBody")}
          </p>
          <Link
            href="/login"
            className="inline-block bg-blue-600 hover:bg-blue-500 text-white rounded-md px-4 py-2 text-sm font-medium transition-colors"
          >
            {t("signIn")}
          </Link>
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
  const strengthColor = pwFilled ? STRENGTH_COLORS[pwScore] : "bg-gray-200";
  const strengthTextColor = pwFilled ? STRENGTH_TEXT_COLORS[pwScore] : "";

  return (
    <AuthShell topSlot={<AuthLocaleToggle />}>
        <div className="mb-8">
          <h1 className="text-gray-900 text-2xl font-semibold tracking-tight">
            {t("welcomeTitle")}
          </h1>
          <p className="text-gray-500 text-sm mt-1">
            {t("welcomeSubtitle", {
              inviterName: invite!.inviter_name,
              workspaceName: invite!.workspace_name,
            })}
          </p>
        </div>

        {GOOGLE_ENABLED && (
          <>
            <button
              type="button"
              onClick={handleGoogleSignIn}
              disabled={googleLoading || submitting}
              className="flex items-center justify-center gap-2 w-full border border-gray-200 bg-white hover:bg-gray-50 disabled:opacity-50 disabled:cursor-not-allowed text-gray-700 rounded-md px-3 py-2 text-sm font-medium transition-colors mb-4"
            >
              <svg
                width="18"
                height="18"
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
              {googleLoading ? "…" : t("continueWithGoogle")}
            </button>
            <div className="relative mb-4" aria-hidden="true">
              <div className="absolute inset-0 flex items-center">
                <div className="w-full border-t border-gray-200" />
              </div>
              <div className="relative flex justify-center text-xs">
                <span className="bg-gray-50 px-2 text-gray-400">
                  {t("orSeparator")}
                </span>
              </div>
            </div>
          </>
        )}

        <form onSubmit={handleSubmit} noValidate className="space-y-4">
          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="name"
            >
              {t("nameLabel")}
            </label>
            <input
              id="name"
              type="text"
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                if (fieldErrors.name)
                  setFieldErrors((p) => ({ ...p, name: undefined }));
              }}
              required
              autoComplete="name"
              aria-invalid={!!fieldErrors.name || undefined}
              aria-describedby={fieldErrors.name ? "name-error" : undefined}
              className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                fieldErrors.name ? "border-red-400" : "border-gray-200"
              }`}
              placeholder={t("namePlaceholder")}
            />
            {fieldErrors.name && (
              <p
                id="name-error"
                className="mt-1 text-xs text-red-500"
                role="alert"
              >
                {fieldErrors.name}
              </p>
            )}
          </div>

          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="email"
            >
              {t("emailLabel")}
            </label>
            <input
              id="email"
              type="email"
              value={invite!.email}
              readOnly
              disabled
              className="w-full bg-gray-100 border border-gray-200 text-gray-500 rounded-md px-3 py-2 text-sm cursor-not-allowed"
            />
          </div>

          <div>
            <label
              className="block text-sm text-gray-600 mb-1.5"
              htmlFor="password"
            >
              {t("passwordLabel")}
            </label>
            <input
              id="password"
              type="password"
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
                if (fieldErrors.password)
                  setFieldErrors((p) => ({ ...p, password: undefined }));
              }}
              required
              autoComplete="new-password"
              aria-invalid={!!fieldErrors.password || undefined}
              aria-describedby={
                [
                  pwFilled ? "pw-strength" : "",
                  fieldErrors.password ? "password-error" : "",
                ]
                  .filter(Boolean)
                  .join(" ") || undefined
              }
              className={`w-full bg-white border text-gray-900 rounded-md px-3 py-2 text-sm placeholder:text-gray-400 focus:outline-none focus:ring-1 focus:ring-blue-500 ${
                fieldErrors.password ? "border-red-400" : "border-gray-200"
              }`}
              placeholder={t("passwordPlaceholder")}
            />
            {pwFilled && (
              <div className="mt-2" id="pw-strength">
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
                        i < pwScore ? strengthColor : "bg-gray-200"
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
            <div role="alert">
              <p className="text-red-500 text-sm">{error}</p>
              {emailExists && (
                <p className="mt-1 text-sm text-gray-500">
                  <Link
                    href="/login"
                    className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
                  >
                    {t("signIn")}
                  </Link>
                </p>
              )}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting || googleLoading}
            className="w-full bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-md px-3 py-2 text-sm font-medium transition-colors"
          >
            {submitting ? t("accepting") : t("acceptInvite")}
          </button>
        </form>

        <p className="mt-4 text-center text-sm text-gray-500">
          {t("alreadyHaveAccount")}{" "}
          <Link
            href="/login"
            className="text-blue-600 hover:text-blue-500 font-medium transition-colors"
          >
            {t("signIn")}
          </Link>
        </p>
    </AuthShell>
  );
}
